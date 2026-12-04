"""Dữ liệu dùng chung cho kiểm thử. Mọi thứ ở đây là GIẢ LẬP, không chạm Flow hay Sheet thật."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app import db
from app.config import ROOT, Config

LIMITS = {"max_attempts_per_scene": 2, "max_attempts_per_job": 5, "credit_budget_per_job": 20}

TEST_SCENE = {
    "scene_id": "scene_01", "model": "Omni 1.2 Flash", "resolution": "360p", "duration_seconds": 4,
    "aspect_ratio": "9:16", "outputs": 1, "expect_audio": True,
    "prompt": "Test prompt: hands place strawberries on a wooden board.",
}


@pytest.fixture(autouse=True)
def _no_real_link_download(monkeypatch):
    """Kiểm thử không bao giờ tải video thật từ TikTok."""
    from app import link_download

    def blocked(url, dest_dir, **_):
        raise link_download.LinkDownloadError("tải thật bị tắt trong kiểm thử")
    monkeypatch.setattr(link_download, "download", blocked)


@pytest.fixture(autouse=True)
def _no_real_vision(monkeypatch):
    """Kiểm thử không gọi mô hình đọc ảnh thật (Ollama); test nào cần thì truyền bộ mô tả giả lập."""
    from app import vision

    def blocked(frames, **_):
        raise vision.VisionUnavailable("mô hình đọc ảnh thật bị tắt trong kiểm thử")
    monkeypatch.setattr(vision, "describe_frames", blocked)


@pytest.fixture
def conn(tmp_path):
    connection = db.connect(tmp_path / "test.db")
    yield connection
    connection.close()


def make_config(data_dir: Path, url: str = "http://127.0.0.1:1/index.html", **flow) -> Config:
    return Config({
        "sheet": {"spreadsheet_id": "x", "gid": "0"},
        "paths": {"data_dir": str(data_dir)},
        "flow": {"url": url, "browser_channel": "chrome", "step_timeout_seconds": 4,
                 "submit_confirm_timeout_seconds": 4, "generation_timeout_seconds": 15,
                 "selectors_file": str(ROOT / "config" / "flow_selectors.json"), **flow},
        "limits": dict(LIMITS),
        "test_scene": dict(TEST_SCENE),
    })


def make_clip(target: Path, *, size="360x640", seconds=4, audio=True) -> Path:
    """Tạo clip tổng hợp bằng FFmpeg (hình test + tiếng sine). Chỉ dùng cho kiểm thử."""
    args = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=24:duration={seconds}"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "aac", "-shortest"]
    args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(target)]
    subprocess.run(args, check=True, capture_output=True)
    return target


needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="cần ffmpeg/ffprobe trong PATH")


@pytest.fixture(scope="session")
def sample_clip(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("cần ffmpeg")
    return make_clip(tmp_path_factory.mktemp("clips") / "good.mp4")
