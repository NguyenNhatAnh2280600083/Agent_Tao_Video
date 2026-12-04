"""Mỗi lúc chỉ một mô hình nặng dùng card đồ họa.

Card 6 GB không đủ cho Ollama (qwen3:8b) và VoxCPM2 cùng lúc: chạy song song thì cả hai chậm đi nhiều lần (đo được:
viết kịch bản từ ~6 token/giây còn 1–2, vượt giờ chờ). Ai tới sau thì đợi. Khóa chỉ có tác dụng trong một tiến trình
(web và hàng đợi công việc chạy chung); không ngăn được chương trình khác trên máy dùng card.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager

_LOCK = threading.Lock()
_holder: str | None = None


def holder() -> str | None:
    """Việc đang giữ card đồ họa, hoặc None."""
    return _holder


@contextmanager
def heavy_gpu(label: str):
    global _holder
    with _LOCK:
        _holder = label
        try:
            yield
        finally:
            _holder = None
