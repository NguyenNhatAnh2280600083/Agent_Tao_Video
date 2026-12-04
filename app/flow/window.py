"""Chạy ngầm cửa sổ Chrome điều khiển Flow.

"Chạy ngầm" = Chrome có giao diện bình thường (không headless) nhưng cửa sổ nằm ngoài vùng màn hình.
Không đổi dấu hiệu trình duyệt, không giả user-agent, không né cơ chế phát hiện của Google:
trang Flow thấy một cửa sổ Chrome thường, chỉ là bạn không thấy nó trên màn hình.

Ba cờ --disable-*backgrounding* giữ cho trang không bị Chrome coi là "bị che" và giảm tốc
(cửa sổ ngoài màn hình có thể bị coi như bị che khuất). Đây là cờ chính thức của Chrome.

Cửa sổ chỉ được di chuyển (hiện/ẩn) từ luồng đang điều khiển trình duyệt: giao diện web chỉ ghi
yêu cầu, driver áp dụng ở lần kiểm tra kế tiếp (vài trăm mili giây).
"""
from __future__ import annotations

import threading

MODES = ("hidden", "visible")
DEFAULT_MODE = "hidden"
STATE_KEY = "flow_window_mode"
OFFSCREEN = -32000
SIZE = (1500, 950)

HIDDEN_ARGS = [f"--window-position={OFFSCREEN},{OFFSCREEN}", f"--window-size={SIZE[0]},{SIZE[1]}",
               "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
               "--disable-background-timer-throttling"]

_lock = threading.Lock()
_live = {"active": False, "visible": None, "pending": None, "error": None}


def get_mode(conn) -> str:
    from ..db import get_state
    mode = get_state(conn, STATE_KEY, DEFAULT_MODE)
    return mode if mode in MODES else DEFAULT_MODE


def set_mode(conn, mode: str):
    from ..db import log_event, set_state, transaction
    if mode not in MODES:
        raise ValueError(f"Chế độ cửa sổ không hợp lệ: {mode}")
    with transaction(conn):
        set_state(conn, STATE_KEY, mode)
        log_event(conn, "flow_window_mode", detail=mode)


def mode_for(cfg) -> str:
    from .. import db
    conn = db.connect(cfg.db_path)
    try:
        return get_mode(conn)
    finally:
        conn.close()


def launch_args(hidden: bool) -> list[str]:
    return list(HIDDEN_ARGS) if hidden else []


# ---------- cửa sổ đang chạy ----------
def status() -> dict:
    with _lock:
        return dict(_live)


def request(action: str) -> dict:
    """Giao diện web gọi: 'show' hoặc 'hide'. Chỉ ghi yêu cầu; luồng điều khiển sẽ áp dụng."""
    if action not in ("show", "hide"):
        raise ValueError(action)
    with _lock:
        if not _live["active"]:
            return {"ok": False, "message": "Hiện không có cửa sổ Flow nào đang chạy."}
        _live["pending"] = action
    return {"ok": True}


def opened(hidden: bool):
    with _lock:
        _live.update(active=True, visible=not hidden, pending=None, error=None)


def closed():
    with _lock:
        _live.update(active=False, visible=None, pending=None)


def _move(page, show: bool):
    cdp = page.context.new_cdp_session(page)
    try:
        win = cdp.send("Browser.getWindowForTarget")
        if win["bounds"].get("windowState") != "normal":
            cdp.send("Browser.setWindowBounds", {"windowId": win["windowId"], "bounds": {"windowState": "normal"}})
        if show:   # vừa với vùng làm việc của màn hình chính để Windows không tự kéo lệch
            avail_w, avail_h = page.evaluate("() => [screen.availWidth, screen.availHeight]")
            width, height = min(SIZE[0], avail_w - 80), min(SIZE[1], avail_h - 60)
            bounds = {"left": 40, "top": 20, "width": max(width, 800), "height": max(height, 600)}
        else:
            bounds = {"left": OFFSCREEN, "top": OFFSCREEN, "width": SIZE[0], "height": SIZE[1]}
        cdp.send("Browser.setWindowBounds", {"windowId": win["windowId"], "bounds": bounds})
    finally:
        try:
            cdp.detach()
        except Exception:
            pass


def apply_pending(page):
    """Gọi từ luồng điều khiển trình duyệt (driver gọi trong mỗi vòng chờ). Không bao giờ ném lỗi."""
    with _lock:
        action = _live["pending"]
        _live["pending"] = None
    if action is None or page is None:
        return
    try:
        _move(page, action == "show")
        with _lock:
            _live.update(visible=action == "show", error=None)
    except Exception as exc:   # không để việc hiện/ẩn cửa sổ làm hỏng tác vụ đang chạy
        with _lock:
            _live["error"] = str(exc).splitlines()[0][:200]
