"""Khóa file (không chặn chờ).

- controller_lock: mỗi lúc chỉ một tiến trình được điều khiển profile Flow (web app hoặc dòng lệnh).
- app_instance_lock: chỉ một bản web app chạy trên cùng thư mục dữ liệu.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path


class LockBusy(Exception):
    pass


@contextmanager
def _file_lock(path: Path, busy_message: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    try:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise LockBusy(busy_message) from exc
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        handle.close()


def controller_lock(data_dir: Path):
    return _file_lock(Path(data_dir) / "flow_controller.lock",
                      "Một tiến trình khác đang điều khiển Flow (ví dụ cửa sổ flow-session hoặc ứng dụng web). "
                      "Hãy đóng nó rồi chạy lại.")


def app_instance_lock(data_dir: Path):
    return _file_lock(Path(data_dir) / "web_app.lock",
                      "Ứng dụng web đã chạy với thư mục dữ liệu này. Mở http://127.0.0.1:<cổng> thay vì chạy thêm bản nữa.")
