"""Mô hình viết kịch bản chạy local qua Ollama (HTTP). Văn bản không rời khỏi máy này.

Lưu ý: lệnh `ollama list` bị treo trên máy này, nên chỉ dùng HTTP API.
"""
from __future__ import annotations

import json
import os
import threading
import time

import httpx

from .. import gpu_lock
from .base import RETRY_JSON_MESSAGE, ConnectorError, ConnectorNotConfigured, parse_json_text

DEFAULT_HOST = "http://127.0.0.1:11434"

# Kiểm tra trạng thái Ollama được gọi ở mọi trang (trạng thái chung, chi tiết công việc, form sản xuất). Khi Ollama
# tắt, Windows mất ~2 s mới báo "từ chối kết nối" → nhớ kết quả vài giây và giới hạn thời gian chờ kết nối local.
STATUS_TTL = 15.0
LOCAL_CONNECT_TIMEOUT = 0.5
_status_cache: dict[tuple[str, str], tuple[float, dict]] = {}
_status_lock = threading.Lock()


def clear_status_cache() -> None:
    with _status_lock:
        _status_cache.clear()


def _is_local(url: str) -> bool:
    host = url.split("://", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0].strip("[]").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def ollama_base_url() -> str:
    host = (os.environ.get("OLLAMA_HOST") or "").strip() or DEFAULT_HOST
    if not host.startswith(("http://", "https://")):
        host = "http://" + host
    host = host.rstrip("/")
    # OLLAMA_HOST=0.0.0.0 là địa chỉ lắng nghe, không gọi được → dùng 127.0.0.1.
    return host.replace("://0.0.0.0", "://127.0.0.1")


# Cỡ ngữ cảnh (token) chọn theo độ dài lời nhắc: Ollama cắt bớt âm thầm phần vượt quá, nên phải nới trước khi gửi.
# Lời nhắc ngắn giữ cỡ nhỏ cho nhanh; cỡ lớn tốn thêm RAM và chạy chậm hơn. qwen3:8b nhận tối đa 40960.
NUM_CTX_STEPS = (16384, 24576, 32768, 40960)
CHARS_PER_TOKEN = 2.8   # ước lượng thận trọng cho tiếng Việt (đo trên qwen3:8b: khoảng 3,2 ký tự/token)
REPLY_ROOM = 6000       # chừa chỗ cho phần suy nghĩ và câu trả lời của mô hình
# Câu trả lời được nhận dần (stream): giờ chờ của mỗi lần gọi là khoảng IM LẶNG tối đa, còn đây là trần cho cả câu.
MAX_REPLY_SECONDS = 1800
UNLOAD_WAIT = 15.0      # đợi Ollama nhả mô hình khỏi card
SLOW_HINT = "Thường do card đồ họa đang bị việc khác dùng (dựng giọng, dựng video, game…); đợi xong rồi chạy lại."


def context_size(messages: list[dict]) -> int:
    need = int(sum(len(m.get("content") or "") for m in messages) / CHARS_PER_TOKEN) + REPLY_ROOM
    return next((n for n in NUM_CTX_STEPS if n >= need), NUM_CTX_STEPS[-1])


def unload_models(*, base_url: str | None = None, transport: httpx.BaseTransport | None = None,
                  wait: float = UNLOAD_WAIT) -> list[str]:
    """Bảo Ollama trên máy này nhả mọi mô hình đang nạp (mặc định nó giữ thêm 5 phút: qwen3:8b chiếm khoảng 4,2 GB
    trong 6 GB của card), rồi đợi tối đa `wait` giây cho tới khi nhả xong. Trả về tên các mô hình đã yêu cầu nhả.
    Lần gọi sau Ollama tự nạp lại. Lỗi thì bỏ qua: đây chỉ là dọn chỗ, không được làm hỏng việc đang định chạy."""
    base = (base_url or ollama_base_url()).rstrip("/")
    if not _is_local(base):   # Ollama ở máy khác không chiếm card của máy này
        return []
    asked: list[str] = []

    def loaded(client):
        return [m.get("name") or m.get("model") for m in client.get("/api/ps").raise_for_status().json()["models"]]
    try:
        with httpx.Client(base_url=base, timeout=httpx.Timeout(10, connect=LOCAL_CONNECT_TIMEOUT),
                          transport=transport, trust_env=False) as client:
            for name in loaded(client):
                client.post("/api/generate", json={"model": name, "keep_alive": 0}).raise_for_status()
                asked.append(name)
            deadline = time.monotonic() + wait
            while asked and set(asked) & set(loaded(client)) and time.monotonic() < deadline:
                time.sleep(0.3)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return asked


class OllamaModel:
    provider = "ollama"

    def __init__(self, model: str, *, base_url: str | None = None, transport: httpx.BaseTransport | None = None,
                 think: bool | None = None):
        self.model = model
        # Mô hình có chế độ "suy nghĩ" (vd. qwen3:8b): None = để Ollama tự quyết; chỉ gửi khi được đặt, vì mô hình
        # không hỗ trợ (vd. qwen3:4b-instruct) sẽ báo lỗi nếu nhận tham số này.
        self.think = think
        self.base_url = (base_url or ollama_base_url()).rstrip("/")
        self.name = f"Ollama · {model}"
        self.sends_to = (f"Văn bản (thông tin video nguồn, yêu cầu, kịch bản) chỉ gửi tới Ollama chạy trên chính "
                         f"máy này ({self.base_url}), mô hình {model}. Không gửi lên Internet.")
        self._transport = transport

    def _client(self, timeout: float | httpx.Timeout) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, timeout=timeout, transport=self._transport, trust_env=False)

    def status(self) -> dict:
        """Trạng thái Ollama; với kết nối thật (không phải transport kiểm thử) nhớ kết quả STATUS_TTL giây."""
        if self._transport is not None:
            return self._probe()
        key = (self.base_url, self.model)
        now = time.monotonic()
        with _status_lock:
            hit = _status_cache.get(key)
        if hit and now - hit[0] < STATUS_TTL:
            out = dict(hit[1])
        else:
            out = self._probe()
            with _status_lock:
                _status_cache[key] = (time.monotonic(), dict(out))
        if "models" in out:
            out["models"] = list(out["models"])
        # Tên hiển thị / thông báo gửi đi thuộc về chính đối tượng này (think không đổi kết quả kiểm tra).
        out.update(name=self.name, sends_to=self.sends_to)
        return out

    def _probe(self) -> dict:
        out = {"configured": False, "provider": self.provider, "name": self.name, "model": self.model,
               "sends_to": self.sends_to}
        connect = LOCAL_CONNECT_TIMEOUT if _is_local(self.base_url) else 3
        try:
            with self._client(httpx.Timeout(3, connect=connect)) as client:
                res = client.get("/api/tags")
                res.raise_for_status()
                names = [m.get("name") or m.get("model") for m in res.json().get("models", [])]
        except (httpx.HTTPError, ValueError) as exc:
            out["message"] = f"Ollama chưa chạy hoặc không kết nối được tại {self.base_url} ({type(exc).__name__})."
            return out
        if self.model in names or f"{self.model}:latest" in names:
            out.update(configured=True, message=f"Ollama đang chạy, có mô hình {self.model}.")
        else:
            have = ", ".join(n for n in names if n) or "không có mô hình nào"
            out["message"] = f"Ollama đang chạy nhưng chưa có mô hình {self.model} (hiện có: {have})."
        out["models"] = [n for n in names if n]
        return out

    def _chat(self, client: httpx.Client, messages: list[dict]) -> str:
        body = {"model": self.model, "messages": messages, "stream": True, "format": "json",
                "options": {"temperature": 0.4, "num_ctx": context_size(messages)}}
        if self.think is not None:
            body["think"] = self.think
        parts, pieces, done, started = [], 0, False, time.monotonic()
        try:
            with client.stream("POST", "/api/chat", json=body) as res:
                if res.status_code >= 400:
                    res.read()
                    if res.status_code == 404:
                        raise ConnectorNotConfigured(f"Ollama chưa có mô hình {self.model}: {res.text[:200]}")
                    raise ConnectorError(f"Ollama báo lỗi HTTP {res.status_code}: {res.text[:300]}")
                for line in res.iter_lines():
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    if chunk.get("error"):
                        raise ConnectorError(f"Ollama báo lỗi: {str(chunk['error'])[:300]}")
                    parts.append((chunk.get("message") or {}).get("content") or "")
                    pieces += 1
                    if chunk.get("done"):
                        done = True
                        break
                    if time.monotonic() - started > MAX_REPLY_SECONDS:
                        raise ConnectorError(f"Ollama viết quá chậm: quá {MAX_REPLY_SECONDS // 60} phút mà chưa xong "
                                             f"(mới được khoảng {pieces} từ máy). {SLOW_HINT}")
        except httpx.ConnectError as exc:
            raise ConnectorNotConfigured(f"Ollama chưa chạy hoặc không kết nối được tại {self.base_url}. "
                                         f"Hãy mở Ollama rồi thử lại.") from exc
        except httpx.TimeoutException as exc:
            raise ConnectorError(f"Ollama trả lời quá lâu (quá thời gian chờ): {type(exc).__name__}. "
                                 f"{SLOW_HINT}") from exc
        except httpx.HTTPError as exc:
            raise ConnectorError(f"Lỗi khi gọi Ollama: {type(exc).__name__}: {exc}") from exc
        except (ValueError, AttributeError) as exc:
            raise ConnectorError("Ollama trả về dữ liệu không đọc được") from exc
        if not done:
            raise ConnectorError("Câu trả lời của Ollama bị ngắt giữa chừng. Hãy chạy lại.")
        return "".join(parts)

    def complete_json(self, system: str, user: str, *, timeout: float = 600) -> dict:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        with gpu_lock.heavy_gpu("mô hình viết (Ollama)"), self._client(timeout) as client:
            text = self._chat(client, messages)
            try:
                return parse_json_text(text)
            except ValueError:
                pass
            messages += [{"role": "assistant", "content": text}, {"role": "user", "content": RETRY_JSON_MESSAGE}]
            text = self._chat(client, messages)
            try:
                return parse_json_text(text)
            except ValueError as exc:
                raise ConnectorError(f"Mô hình {self.model} không trả về JSON hợp lệ sau khi thử lại: {exc}") from exc
