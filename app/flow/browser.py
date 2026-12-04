"""Trình duyệt với profile riêng của ứng dụng.

- Không đụng tới profile Chrome cá nhân.
- Không đọc/xuất cookie, không ghi HAR/trace/HTML.
- Không dùng tham số che giấu tự động hóa.
"""
from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import blockers, window
from .selectors import Selectors

CAPTURE_HOSTS = {"labs.google", "flow.google.com", "flow.google"}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")

ELEMENTS_JS = """
() => Array.from(document.querySelectorAll(
    'button, a, input, textarea, select, video, [role], [contenteditable=true], [data-tile-id]'))
  .filter(el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
  .slice(0, 600)
  .map(el => ({
    tag: el.tagName.toLowerCase(),
    role: el.getAttribute('role'),
    aria_label: el.getAttribute('aria-label'),
    placeholder: el.getAttribute('placeholder') || el.getAttribute('data-placeholder'),
    testid: el.getAttribute('data-testid'),
    data_attrs: Array.from(el.attributes).map(a => a.name).filter(n => n.startsWith('data-')),
    text: (el.innerText || '').trim().slice(0, 80)
  }))
"""


@contextmanager
def flow_context(profile_dir: Path, channel: str, *, headless: bool = False, downloads_path: Path | None = None,
                 hidden: bool = False):
    """hidden=True: Chrome có giao diện nhưng cửa sổ nằm ngoài màn hình (chạy ngầm), xem flow/window.py."""
    from playwright.sync_api import sync_playwright

    profile_dir.mkdir(parents=True, exist_ok=True)
    extra = {}
    if downloads_path is not None:   # để file tải tạm nằm trên ổ dữ liệu, không phải thư mục tạm ổ C
        downloads_path.mkdir(parents=True, exist_ok=True)
        extra["downloads_path"] = str(downloads_path)
    hidden = hidden and not headless
    if hidden:
        extra["args"] = window.launch_args(True)
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            str(profile_dir), channel=channel, headless=headless,
            accept_downloads=True, no_viewport=not headless, **extra,
        )
        if not headless:
            window.opened(hidden)
        try:
            yield context
        finally:
            if not headless:
                window.closed()
            try:
                context.close()
            except Exception:
                pass


def first_page(context):
    return context.pages[0] if context.pages else context.new_page()


ACCOUNT_LABEL = re.compile(r"((?:Tài khoản Google|Google Account)\s*:\s*)[^\"\n,(]+", re.I)


def redact(text: str) -> str:
    return ACCOUNT_LABEL.sub(r"\1[tên tài khoản]", EMAIL.sub("[email]", text))


def login_state(page, selectors: Selectors) -> str:
    code = blockers.detect(page)
    if code == "LOGIN_REQUIRED":
        return "NEEDS_LOGIN"
    if code:
        return code
    if blockers.host_of(page.url) in CAPTURE_HOSTS:
        if selectors.all_visible(page, "logged_in_marker"):
            return "LOGGED_IN"
        if selectors.all_visible(page, "signed_out_marker"):
            return "NEEDS_LOGIN"
    return "UNKNOWN"


def capture_page(page, out_dir: Path) -> bool:
    """Chụp trang để chỉnh selector. CHỈ chụp trang Flow, không bao giờ chụp trang đăng nhập."""
    if blockers.host_of(page.url) not in CAPTURE_HOSTS:
        return False
    out_dir.mkdir(parents=True, exist_ok=True)
    parts = urlsplit(page.url)
    page.screenshot(path=str(out_dir / "screen.png"), mask=[page.get_by_text(EMAIL)])
    (out_dir / "aria.yaml").write_text(redact(page.locator("body").aria_snapshot()), encoding="utf-8")
    elements = json.dumps(page.evaluate(ELEMENTS_JS), ensure_ascii=False, indent=1)
    (out_dir / "elements.json").write_text(redact(elements), encoding="utf-8")
    (out_dir / "url.txt").write_text(f"{parts.scheme}://{parts.netloc}{parts.path}\n", encoding="utf-8")
    return True


def chrome_executable(cfg) -> Path | None:
    """Đường dẫn chrome.exe đã cài (hoặc flow.chrome_path trong cấu hình)."""
    import os
    configured = cfg.flow.get("chrome_path")
    candidates = [Path(configured)] if configured else []
    for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
        if base:
            candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    return next((c for c in candidates if c.is_file()), None)


def profile_in_use(profile_dir: Path) -> bool:
    """Chrome giữ file 'lockfile' trong thư mục profile khi đang mở (Windows)."""
    lock = profile_dir / "lockfile"
    if not lock.exists():
        return False
    try:
        lock.unlink()          # xóa được = không còn tiến trình Chrome nào giữ
        return False
    except OSError:
        return True


def _write_status(cfg, state: str):
    inspect_dir = cfg.data_dir / "flow_inspect"
    inspect_dir.mkdir(parents=True, exist_ok=True)
    (inspect_dir / "session_status.json").write_text(
        json.dumps({"state": state, "at": datetime.now().isoformat(timespec="seconds")}), encoding="utf-8")


def verify_login(cfg, selectors: Selectors, *, log=print, wait_seconds: int = 20, capture: bool = False) -> str:
    """Mở profile của ứng dụng (có Playwright), vào Flow, đọc trạng thái đăng nhập rồi đóng. Không bấm gì."""
    with flow_context(cfg.profile_dir, cfg.flow["browser_channel"], downloads_path=cfg.downloads_tmp,
                      hidden=window.mode_for(cfg) == "hidden") as context:
        page = first_page(context)
        try:
            page.goto(cfg.flow["url"], wait_until="domcontentloaded", timeout=60_000)
        except Exception as exc:
            log(f"Chưa tải được trang Flow: {str(exc).splitlines()[0][:150]}")
        state = "UNKNOWN"
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            try:
                state = login_state(page, selectors)
            except Exception:
                state = "UNKNOWN"
            if state != "UNKNOWN":
                break
            time.sleep(2)
        host = blockers.host_of(page.url)
        log(f"Trang đang mở: {host or '(trống)'}")
        if state == "UNKNOWN" or capture:
            # Không nhận ra trạng thái (hoặc được yêu cầu): chụp trang Flow (không chụp trang Google) để đối chiếu nhãn.
            time.sleep(3)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            out = cfg.data_dir / "flow_inspect" / f"verify-{stamp}"
            try:
                if capture_page(page, out):
                    log(f"Đã chụp trang Flow vào {out} để đối chiếu nhãn.")
                else:
                    log("Trang không phải Flow nên không chụp.")
            except Exception as exc:
                log(f"Không chụp được trang: {str(exc).splitlines()[0][:150]}")
    return state


def run_verify_only(cfg, selectors: Selectors, *, log=print, capture: bool = False) -> str:
    """Chỉ mở lại profile và đọc trạng thái đăng nhập (dùng khi bạn đã đăng nhập bằng Chrome thường)."""
    if profile_in_use(cfg.profile_dir):
        log("Profile Flow của ứng dụng đang được một cửa sổ Chrome khác dùng. Hãy đóng cửa sổ đó rồi thử lại.")
        _write_status(cfg, "PROFILE_IN_USE")
        return "PROFILE_IN_USE"
    log("Mở profile của ứng dụng để đọc trạng thái đăng nhập trên Flow (không bấm gì)…")
    state = verify_login(cfg, selectors, log=log, capture=capture)
    log(f"Trạng thái: {state}")
    _write_status(cfg, state)
    return state


def run_plain_login(cfg, selectors: Selectors, *, timeout_minutes: int = 30, log=print, stop=None,
                    launcher=None, verifier=None) -> str:
    """Mở Chrome THƯỜNG (không Playwright, không cổng điều khiển) với profile riêng của ứng dụng.

    Người dùng tự đăng nhập rồi đóng cửa sổ. Sau đó ứng dụng mới mở profile bằng Playwright để
    đọc trạng thái đăng nhập. Không đọc/xuất cookie, không đổi dấu hiệu tự động hóa.
    """
    import subprocess

    profile = cfg.profile_dir
    profile.mkdir(parents=True, exist_ok=True)
    if profile_in_use(profile):
        log("Profile Flow của ứng dụng đang được một cửa sổ Chrome khác dùng. Hãy đóng cửa sổ đó rồi thử lại.")
        _write_status(cfg, "PROFILE_IN_USE")
        return "PROFILE_IN_USE"
    exe = chrome_executable(cfg)
    if launcher is None:
        if exe is None:
            log("Không tìm thấy chrome.exe. Cài Google Chrome hoặc đặt flow.chrome_path trong config.toml.")
            _write_status(cfg, "CHROME_NOT_FOUND")
            return "CHROME_NOT_FOUND"
        args = [str(exe), f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
                "--new-window", cfg.flow["url"]]
        launcher = lambda: subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: E731
    proc = launcher()
    _write_status(cfg, "PLAIN_WINDOW_OPEN")
    log("Đã mở cửa sổ Chrome THƯỜNG (không có công cụ tự động) với profile riêng của ứng dụng.")
    log("Hãy TỰ đăng nhập Google, mở Flow, rồi ĐÓNG cửa sổ Chrome đó để ứng dụng kiểm tra.")
    deadline = time.monotonic() + timeout_minutes * 60
    while proc.poll() is None:
        if (stop is not None and stop()) or time.monotonic() >= deadline:
            log("Hết thời gian chờ hoặc ứng dụng yêu cầu dừng: đóng cửa sổ Chrome đăng nhập.")
            proc.terminate()
            try:
                proc.wait(15)
            except Exception:
                pass
            _write_status(cfg, "CLOSED (chưa kiểm tra)")
            return "NEEDS_LOGIN"
        time.sleep(1)
    # Chrome có thể còn ghi profile vài giây sau khi cửa sổ đóng.
    for _ in range(15):
        if not profile_in_use(profile):
            break
        time.sleep(1)
    log("Cửa sổ đã đóng. Đang mở lại profile để đọc trạng thái đăng nhập trên Flow (không bấm gì)…")
    state = (verifier or verify_login)(cfg, selectors, log=log)
    log(f"Trạng thái: {state}")
    _write_status(cfg, state)
    return state


def run_session(cfg, selectors: Selectors, *, timeout_minutes: int = 30, log=print, stop=None):
    """Mở cửa sổ để người dùng tự đăng nhập. Đóng cửa sổ (hoặc stop() trả True) để kết thúc."""
    inspect_dir = cfg.data_dir / "flow_inspect"
    inspect_dir.mkdir(parents=True, exist_ok=True)
    trigger = inspect_dir / "capture.request"
    status_file = inspect_dir / "session_status.json"
    trigger.unlink(missing_ok=True)

    def write_status(state: str):
        status_file.write_text(json.dumps({"state": state, "at": datetime.now().isoformat(timespec="seconds")}),
                               encoding="utf-8")

    write_status("STARTING")
    with flow_context(cfg.profile_dir, cfg.flow["browser_channel"], downloads_path=cfg.downloads_tmp) as context:
        page = first_page(context)
        try:
            page.goto(cfg.flow["url"], wait_until="domcontentloaded", timeout=60_000)
        except Exception as exc:
            log(f"Chưa tải được trang Flow: {exc}")
        log("Đã mở cửa sổ Chrome riêng của ứng dụng. Hãy TỰ đăng nhập trong cửa sổ đó.")
        deadline = time.monotonic() + timeout_minutes * 60
        last = None
        rank = ["LOGIN_BLOCKED_BY_GOOGLE", "CAPTCHA", "BLOCKED", "NO_CREDITS", "QUOTA",
                "LOGGED_IN", "NEEDS_LOGIN", "UNKNOWN"]
        while time.monotonic() < deadline:
            if stop is not None and stop():
                log("Ứng dụng yêu cầu đóng cửa sổ đăng nhập.")
                break
            pages = [p for p in context.pages if not p.is_closed()]
            if not pages:
                break
            try:
                states = [login_state(p, selectors) for p in pages]
                state = min(states, key=rank.index)
                if state != last:
                    log(f"Trạng thái: {state}")
                    write_status(state)
                    last = state
                if trigger.exists():
                    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                    saved = [str(inspect_dir / f"{stamp}-{i}") for i, p in enumerate(pages)
                             if capture_page(p, inspect_dir / f"{stamp}-{i}")]
                    trigger.unlink(missing_ok=True)
                    log(f"Đã chụp: {saved}" if saved else "Không có trang Flow nào để chụp.")
                pages[-1].wait_for_timeout(2000)
            except Exception as exc:  # cửa sổ vừa đóng hoặc trang đang chuyển hướng
                if not [p for p in context.pages if not p.is_closed()]:
                    break
                log(f"(bỏ qua lỗi tạm thời: {str(exc).splitlines()[0][:150]})")
                time.sleep(2)
        write_status(f"CLOSED (trạng thái cuối: {last})")
        log("Phiên đã đóng. Đăng nhập được lưu trong thư mục flow_profile của ứng dụng.")
    return last
