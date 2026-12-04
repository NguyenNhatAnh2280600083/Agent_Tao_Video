"""Tải video gốc từ link TikTok trong Sheet về máy bằng yt-dlp (anh đã cho phép ngày 30/11/2026).

- Chỉ dùng làm TƯ LIỆU PHÂN TÍCH trên máy (nghe lời nói, trích khung hình, đo thời lượng); không đăng lại.
- yt-dlp đọc trang TikTok công khai, KHÔNG phải API chính thức: TikTok có thể chặn bất cứ lúc nào.
- Không dùng cookie, không đăng nhập, không giả dạng trình duyệt (impersonate), không vượt CAPTCHA.
  Bị chặn / video riêng tư / cần đăng nhập → dừng, báo rõ, anh tải file lên thay thế.
- Đã tải rồi thì dùng lại, không tải lại.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from .source_fetch import UPLOAD_SUFFIXES, is_tiktok_url

TIMEOUT = 600
MAX_FILESIZE = "300M"
BASENAME = "original"


class LinkDownloadError(Exception):
    pass


def available() -> bool:
    try:
        import yt_dlp  # noqa: F401
        return True
    except ImportError:
        return False


def existing(dest_dir: Path) -> Path | None:
    for p in sorted(Path(dest_dir).glob(f"{BASENAME}.*")):
        if p.suffix.lower() in UPLOAD_SUFFIXES and p.is_file() and p.stat().st_size > 0:
            return p
    return None


def _explain(text: str) -> str:
    low = text.lower()
    if "captcha" in low or "verify" in low:
        return "TikTok yêu cầu xác minh (CAPTCHA) — ứng dụng không vượt qua"
    if "private" in low:
        return "Video riêng tư"
    if "log in" in low or "login" in low or "cookies" in low:
        return "TikTok yêu cầu đăng nhập để xem video này — ứng dụng không dùng cookie"
    if "not available" in low or "unavailable" in low or "removed" in low or "404" in low:
        return "Video không còn hoặc không xem được ở khu vực này"
    if "max-filesize" in low or "larger than max" in low:
        return f"Video lớn hơn {MAX_FILESIZE}"
    if "timed out" in low or "timeout" in low or "connection" in low:
        return "Lỗi mạng khi tải"
    return "yt-dlp không tải được"


def download(url: str, dest_dir: Path, *, log=print, timeout: int = TIMEOUT) -> Path:
    """Tải video về dest_dir/original.<đuôi>. Trả đường dẫn file. Lỗi → LinkDownloadError (đã giải thích)."""
    if not is_tiktok_url(url):
        raise LinkDownloadError("Chỉ tự tải video từ link tiktok.com.")
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    found = existing(dest_dir)
    if found:
        log(f"Dùng lại video gốc đã tải: {found.name}")
        return found
    if not available():
        raise LinkDownloadError("Chưa cài yt-dlp (chạy lại setup.ps1 hoặc pip install yt-dlp trong .venv).")
    args = [sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-progress", "--no-mtime", "--no-cache-dir",
            "--ignore-config", "--socket-timeout", "30", "--extractor-retries", "2", "--max-filesize", MAX_FILESIZE,
            "-f", "b[ext=mp4]/b", "-S", "vcodec:h264",
            "-o", str(dest_dir / f"{BASENAME}.%(ext)s"), "--print", "after_move:filepath", url]
    log("Đang tải video gốc từ TikTok bằng yt-dlp (chỉ làm tư liệu phân tích trên máy)...")
    try:
        res = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=timeout, shell=False)
    except subprocess.TimeoutExpired as exc:
        raise LinkDownloadError(f"Tải quá {timeout // 60} phút, đã dừng.") from exc
    out = (res.stdout or "").strip().splitlines()
    path = Path(out[-1].strip()) if out else None
    if res.returncode != 0 or not path or not path.is_file():
        lines = [ln.strip() for ln in (res.stderr or res.stdout or "").splitlines() if ln.strip()]
        errors = [ln for ln in lines if ln.startswith("ERROR")] or lines[-1:]   # bỏ dòng WARNING
        tail = " | ".join(errors)[:300]
        for p in dest_dir.glob(f"{BASENAME}.*"):   # file dở dang
            if p.suffix.lower() in (".part", ".ytdl") or p.name.endswith(".part"):
                p.unlink(missing_ok=True)
        raise LinkDownloadError(f"{_explain(tail)} ({tail or f'mã thoát {res.returncode}'})")
    if path.suffix.lower() not in UPLOAD_SUFFIXES:
        raise LinkDownloadError(f"yt-dlp trả về định dạng {path.suffix} không hỗ trợ.")
    log(f"Đã tải video gốc: {path.name} ({path.stat().st_size / 1e6:.1f} MB)")
    return path
