"""Mô tả khung hình video gốc bằng mô hình đọc ảnh chạy local qua Ollama (mặc định qwen2.5vl:3b).

Dùng cho video không lời/không chú thích: ứng dụng "xem" khung hình để biết các bước làm, rồi mô hình viết kịch bản
dựa vào mô tả đó. Ảnh chỉ gửi tới Ollama trên chính máy này (127.0.0.1), không lên Internet.

Mô hình nhỏ có thể nhận nhầm chi tiết (loại quả, dụng cụ): mô tả luôn được ghi là TỰ ĐỘNG, có thể sai.
Ollama tắt / chưa tải mô hình → VisionUnavailable (bước nguồn ghi chú, không dừng ứng dụng).
"""
from __future__ import annotations

import base64
import os
from pathlib import Path

import httpx

from .connectors.ollama import ollama_base_url

DEFAULT_MODEL = "qwen2.5vl:3b"
FRAME_TIMEOUT = 180          # lần đầu phải nạp mô hình vào GPU (~40 giây trên máy này)
PROMPT = ("This is one frame from a short cooking / food video. Describe ONLY what is clearly visible, in 1-2 short "
          "sentences: what the hands or person are doing, which food, ingredients and tools are visible, and the "
          "setting. Name a fruit or ingredient only if you can clearly recognise it; otherwise say 'unclear'. "
          "Do not guess anything that is not visible. No intro phrases.")


class VisionUnavailable(Exception):
    """Không gọi được mô hình đọc ảnh (Ollama tắt, chưa tải mô hình, lỗi mạng local)."""


def vision_model() -> str:
    return (os.environ.get("AGENT_VISION_MODEL") or "").strip() or DEFAULT_MODEL


def describe_frames(frames: list[tuple[float, Path]], *, log=print, model: str | None = None,
                    base_url: str | None = None, transport: httpx.BaseTransport | None = None) -> dict:
    """frames = [(giây, đường dẫn ảnh)]. Trả {"model", "frames": [{"t", "path", "text"}]}.

    Một khung lỗi riêng lẻ → text rỗng kèm "error"; Ollama/mô hình không dùng được → VisionUnavailable.
    """
    model = model or vision_model()
    base = (base_url or ollama_base_url()).rstrip("/")
    out = []
    with httpx.Client(base_url=base, timeout=FRAME_TIMEOUT, transport=transport, trust_env=False) as client:
        for i, (t, path) in enumerate(frames, start=1):
            body = {"model": model, "stream": False, "keep_alive": "30s",
                    "messages": [{"role": "user", "content": PROMPT,
                                  "images": [base64.b64encode(Path(path).read_bytes()).decode("ascii")]}],
                    "options": {"temperature": 0.1, "num_predict": 160, "num_ctx": 4096}}
            try:
                res = client.post("/api/chat", json=body)
            except httpx.TimeoutException:
                out.append({"t": t, "path": str(path), "text": "", "error": "quá thời gian"})
                continue
            except httpx.HTTPError as exc:
                raise VisionUnavailable(f"Không kết nối được Ollama ở {base} ({type(exc).__name__}).") from exc
            if res.status_code == 404:
                raise VisionUnavailable(f"Ollama chưa có mô hình đọc ảnh {model} (cài bằng: ollama pull {model}).")
            if res.status_code >= 400:
                detail = res.text[:200]
                if "vision" in detail.lower() or "image" in detail.lower():
                    raise VisionUnavailable(f"Mô hình {model} không đọc được ảnh: {detail}")
                out.append({"t": t, "path": str(path), "text": "", "error": f"HTTP {res.status_code}: {detail}"})
                continue
            try:
                text = ((res.json().get("message") or {}).get("content") or "").strip()
            except ValueError:
                text = ""
            out.append({"t": t, "path": str(path), "text": " ".join(text.split())[:400]})
            log(f"Đã mô tả khung hình {i}/{len(frames)} ({t:.1f}s).")
    return {"model": model, "frames": out}
