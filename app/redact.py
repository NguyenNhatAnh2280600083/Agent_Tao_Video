"""Che thông tin nhạy cảm trước khi ghi log hoặc hiển thị."""
from __future__ import annotations

import re

_PATTERNS = [
    (re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+"), "[email]"),
    (re.compile(r"(?i)\b(bearer|authorization)\s*[:=]?\s*[\w\-.~+/]+=*"), r"\1 [đã che]"),
    (re.compile(r"(?i)\b(cookie|set-cookie)\s*[:=].*"), r"\1: [đã che]"),
    (re.compile(r"\bya29\.[\w\-]+"), "[token đã che]"),
    (re.compile(r"\bAIza[\w\-]{30,}"), "[khóa API đã che]"),
    (re.compile(r"\bsk-[\w\-]{16,}"), "[khóa API đã che]"),
    (re.compile(r"(?i)([?&](?:key|token|access_token|auth|sig|signature|code|state)=)[^&\s]+"), r"\1[đã che]"),
    (re.compile(r"(?i)\b(password|passwd|mật khẩu|secret|api[_-]?key)\s*[:=]\s*\S+"), r"\1=[đã che]"),
]


def redact(text) -> str:
    text = "" if text is None else str(text)
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text
