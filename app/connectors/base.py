"""Giao diện chung cho mô hình viết kịch bản / chia cảnh / viết prompt.

Mỗi nhà cung cấp là một lớp theo ScriptModel, đăng ký trong get_script_model:
- "ollama": mô hình chạy trên máy này (mặc định).
- "anthropic": Claude qua API (tùy chọn; khóa đọc từ biến môi trường ANTHROPIC_API_KEY).
Khóa API không bao giờ ghi vào mã nguồn hay nhật ký.
"""
from __future__ import annotations

import json
import re
from typing import Protocol

STATE_KEY = "script_model"
DEFAULT_PROVIDER = "ollama"
DEFAULT_MODELS = {"ollama": "qwen3:4b-instruct", "anthropic": "claude-opus-5-5"}
PROVIDERS = tuple(DEFAULT_MODELS)

RETRY_JSON_MESSAGE = ("Câu trả lời trước không phải JSON hợp lệ. Chỉ trả về MỘT đối tượng JSON hợp lệ, "
                      "không kèm giải thích, không bọc trong ```.")


class ConnectorNotConfigured(Exception):
    """Chưa cấu hình hoặc không kết nối được tới mô hình."""


class ConnectorError(Exception):
    """Kết nối được nhưng lần gọi thất bại hoặc trả về JSON không hợp lệ (sau một lần thử lại)."""


class ScriptModel(Protocol):
    name: str
    sends_to: str   # mô tả nội dung nào được gửi đi đâu, hiển thị trên giao diện

    def status(self) -> dict: ...

    def complete_json(self, system: str, user: str, *, timeout: float = 600) -> dict: ...


class NotConfigured:
    name = "chưa kết nối"
    provider = "none"
    model = None
    sends_to = "Không gửi gì: chưa kết nối mô hình viết kịch bản."

    def __init__(self, message: str | None = None):
        self.message = message or "Chưa chọn mô hình viết kịch bản."

    def status(self) -> dict:
        return {"configured": False, "provider": self.provider, "name": self.name, "model": None,
                "sends_to": self.sends_to, "message": self.message}

    def complete_json(self, system: str, user: str, *, timeout: float = 600) -> dict:
        raise ConnectorNotConfigured(self.message)


_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?```$", re.DOTALL)


def parse_json_text(text: str) -> dict:
    """Bỏ <think>…</think> và khung ``` rồi đọc JSON. Lỗi → ValueError."""
    cleaned = _THINK.sub("", text or "").strip()
    fenced = _FENCE.match(cleaned)
    if fenced:
        cleaned = fenced.group(1).strip()
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("không có đối tượng JSON trong câu trả lời")
        try:
            value = json.loads(cleaned[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON không hợp lệ: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("câu trả lời là JSON nhưng không phải đối tượng {…}")
    return value


def read_choice(cfg, conn=None) -> dict:
    """Lựa chọn đã lưu trong app_state; thiếu/hỏng → mặc định Ollama."""
    from ..db import connect, get_state
    raw = None
    if conn is not None:
        raw = get_state(conn, STATE_KEY)
    else:
        own = connect(cfg.db_path)
        try:
            raw = get_state(own, STATE_KEY)
        finally:
            own.close()
    try:
        choice = json.loads(raw) if raw else {}
    except ValueError:
        choice = {}
    provider = choice.get("provider") if choice.get("provider") in PROVIDERS else DEFAULT_PROVIDER
    model = (choice.get("model") or "").strip() or DEFAULT_MODELS[provider]
    out = {"provider": provider, "model": model}
    # Tùy chọn chỉ cho Ollama: "think" (bật/tắt chế độ suy nghĩ của mô hình viết) và "analyze_model" (mô hình riêng
    # cho bước phân tích). Chỉ thêm khóa khi có, để lựa chọn cũ vẫn y như trước.
    if provider == "ollama":
        if isinstance(choice.get("think"), bool):
            out["think"] = choice["think"]
        if isinstance(choice.get("analyze_model"), str) and choice["analyze_model"].strip():
            out["analyze_model"] = choice["analyze_model"].strip()
    return out


def get_script_model(cfg, conn=None, purpose: str = "script") -> ScriptModel:
    """purpose="analyze" dùng analyze_model nếu đã đặt (mô hình nhanh, bám bằng chứng); còn lại dùng mô hình viết."""
    choice = read_choice(cfg, conn)
    if choice["provider"] == "anthropic":
        from .anthropic_model import AnthropicModel
        return AnthropicModel(choice["model"])
    from .ollama import OllamaModel
    if purpose == "analyze" and choice.get("analyze_model"):
        return OllamaModel(choice["analyze_model"])
    return OllamaModel(choice["model"], think=choice.get("think"))


def set_script_model(conn, provider: str, model: str | None = None, *, think: bool | None = None,
                     analyze_model: str | None = None) -> None:
    """Lưu lựa chọn. Chọn lại đúng mô hình đang dùng thì giữ tùy chọn think/analyze_model cũ; đổi mô hình thì bỏ,
    vì think gửi cho mô hình không hỗ trợ sẽ bị Ollama báo lỗi."""
    from ..db import get_state, set_state
    if provider not in PROVIDERS:
        raise ValueError(f"Nhà cung cấp không hợp lệ: {provider} (chỉ có {', '.join(PROVIDERS)})")
    model = (model or "").strip() or DEFAULT_MODELS[provider]
    value = {"provider": provider, "model": model}
    if provider == "ollama":
        try:
            old = json.loads(get_state(conn, STATE_KEY) or "{}")
        except ValueError:
            old = {}
        if isinstance(old, dict) and old.get("provider") == provider and old.get("model") == model:
            value.update({k: old[k] for k in ("think", "analyze_model") if k in old})
        if think is not None:
            value["think"] = think
        if analyze_model:
            value["analyze_model"] = analyze_model.strip()
    set_state(conn, STATE_KEY, json.dumps(value, ensure_ascii=False))
