"""Phát hiện tình huống phải dừng và nhờ người dùng."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from .errors import FlowPause

SIGN_IN_HOST = "accounts.google.com"

LOGIN_REFUSED = re.compile(r"this browser or app may not be secure|couldn.t sign you in"
                           r"|trình duyệt hoặc ứng dụng này có thể không an toàn|không thể đăng nhập cho bạn", re.I)

# Mẫu tiếng Việt là bản dịch phỏng đoán (giao diện Flow trên máy này có thể là tiếng Việt), chưa kiểm chứng.
TEXT_BLOCKERS = [
    ("BLOCKED", re.compile(r"unusual activity|hoạt động bất thường", re.I)),
    ("NO_CREDITS", re.compile(r"(not enough|insufficient|out of|run out of)\s+(ai\s+)?credits"
                              r"|(không đủ|hết)\s+(tín dụng|credit)", re.I)),
    ("QUOTA", re.compile(r"too many requests|rate limit(ed)?\b|(reached|exceeded)\s+(your|the)\s+"
                         r"([\w-]+\s+){0,3}(limit|quota)|quá nhiều yêu cầu|đã đạt (đến )?giới hạn", re.I)),
]


def page_text(page) -> str:
    try:
        return page.locator("body").inner_text(timeout=2000)
    except Exception:  # trang đang chuyển hướng
        return ""


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def detect(page, ignore_text: str = "") -> str | None:
    """Trả về mã chặn hoặc None. ignore_text: prompt của mình, loại khỏi văn bản trang."""
    if host_of(page.url) == SIGN_IN_HOST:
        return "LOGIN_BLOCKED_BY_GOOGLE" if LOGIN_REFUSED.search(page_text(page)) else "LOGIN_REQUIRED"
    challenge = page.locator("iframe[src*='recaptcha'][src*='bframe']")
    if any(frame.is_visible() for frame in challenge.all()):
        return "CAPTCHA"
    text = page_text(page)
    if ignore_text:
        text = text.replace(ignore_text, "")
    for code, pattern in TEXT_BLOCKERS:
        if pattern.search(text):
            return code
    return None


def check(page, step: str, ignore_text: str = ""):
    code = detect(page, ignore_text)
    if code:
        error = FlowPause(code, step=step)
        raise error
