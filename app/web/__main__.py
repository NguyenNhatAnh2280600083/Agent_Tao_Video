"""Chạy ứng dụng web: python -m app.web [--port 8765] [--no-browser]

Chỉ nghe trên 127.0.0.1. Không mở ra mạng LAN hay Internet.
"""
from __future__ import annotations

import argparse
import ipaddress
import sys
import threading
import time
import webbrowser

from ..config import load_config
from ..lock import LockBusy, app_instance_lock


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    cfg = load_config()
    parser = argparse.ArgumentParser(prog="python -m app.web", description="Giao diện web Agent Tạo Video")
    parser.add_argument("--host", default=cfg.web["host"])
    parser.add_argument("--port", type=int, default=cfg.web["port"])
    parser.add_argument("--no-browser", action="store_true", help="Không tự mở trình duyệt")
    args = parser.parse_args(argv)
    if not _is_loopback(args.host):
        print(f"Từ chối chạy trên {args.host}: phiên bản này chỉ chạy trên máy của bạn (127.0.0.1).")
        return 2
    host = "127.0.0.1" if args.host == "localhost" else args.host
    cfg.raw["web"] = {**cfg.raw.get("web", {}), "host": host, "port": args.port}
    url = f"http://{host}:{args.port}/"

    import uvicorn
    from . import create_app

    try:
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        with app_instance_lock(cfg.data_dir):
            app = create_app(cfg)
            server = uvicorn.Server(uvicorn.Config(app, host=host, port=args.port, access_log=False,
                                                   log_level="warning"))
            app.state.server = server
            print(f"Agent Tạo Video đang chạy: {url}")
            print(f"Thư mục dữ liệu: {cfg.data_dir}")
            print("Đóng cửa sổ này hoặc bấm 'Tắt ứng dụng an toàn' trên giao diện để dừng.")
            if not args.no_browser:
                threading.Thread(target=lambda: (time.sleep(1.5), webbrowser.open(url)), daemon=True).start()
            server.run()
            print("Đã tắt ứng dụng.")
            return 0
    except LockBusy:
        print(f"Ứng dụng đã chạy với thư mục dữ liệu này. Mở {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return 0


if __name__ == "__main__":
    sys.exit(main())
