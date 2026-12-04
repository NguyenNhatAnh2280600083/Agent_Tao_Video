"""Ghép clip cảnh thành video hoàn chỉnh (clip tổng hợp, không phải clip Flow)."""
from __future__ import annotations

import pytest

from app import media

from .conftest import make_clip, needs_ffmpeg

pytestmark = needs_ffmpeg


def _stamp(path):
    st = path.stat()
    return st.st_size, st.st_mtime_ns


def test_assemble_mixed_sizes_and_missing_audio(tmp_path):
    a = make_clip(tmp_path / "a.mp4", size="360x640", seconds=3, audio=True)
    b = make_clip(tmp_path / "b.mp4", size="640x360", seconds=2, audio=False)
    before = {p: _stamp(p) for p in (a, b)}
    target = tmp_path / "out" / "final.mp4"

    report = media.assemble([a, b], target, aspect_ratio="9:16")

    assert target.is_file()
    info = report["info"]
    assert info["has_audio"]
    assert (info["width"], info["height"]) == (360, 640)
    assert abs(info["duration_seconds"] - 5.0) <= 0.5
    assert info["video_codec"] == "h264" and info["audio_codec"] == "aac"
    assert report["passed_automatic_checks"], report["errors"]
    assert report["inputs"] == [str(a), str(b)]
    assert report["subtitles_file"] is None
    assert {p: _stamp(p) for p in (a, b)} == before          # không đụng vào clip gốc
    assert (tmp_path / "out" / "_assemble_work").is_dir()
    assert not list((tmp_path / "out").glob(".*assembling*"))  # không để lại file tạm


def test_assemble_with_vietnamese_subtitles(tmp_path):
    a = make_clip(tmp_path / "a.mp4", size="360x640", seconds=2)
    b = make_clip(tmp_path / "b.mp4", size="360x640", seconds=2)
    target = tmp_path / "thư mục có dấu" / "video hoàn chỉnh.mp4"
    subs = [{"start": 0.2, "end": 1.8, "text": "Nước ép nho tươi mát lạnh"},
            {"start": 2.0, "end": 3.8, "text": "Thêm đá {và} chanh\nrồi khuấy đều"}]

    report = media.assemble([a, b], target, subtitles=subs, fps=24)

    assert target.is_file() and report["info"]["has_audio"]
    assert abs(report["info"]["duration_seconds"] - 4.0) <= 0.5
    ass = report["subtitles_file"]
    assert ass and ass.endswith(".ass")
    text = open(ass, encoding="utf-8").read()
    assert "Nước ép nho tươi mát lạnh" in text and "\\N" in text and "{và}" not in text


def test_assemble_explicit_size_rounds_to_even(tmp_path):
    a = make_clip(tmp_path / "a.mp4", size="360x640", seconds=1)
    report = media.assemble([a], tmp_path / "o.mp4", size=(271, 481), work_dir=tmp_path / "w")
    assert (report["info"]["width"], report["info"]["height"]) == (270, 480)


def test_assemble_errors(tmp_path):
    with pytest.raises(media.MediaToolError, match="Không có clip"):
        media.assemble([], tmp_path / "x.mp4")
    with pytest.raises(media.MediaToolError, match="Không tìm thấy clip"):
        media.assemble([tmp_path / "none.mp4"], tmp_path / "x.mp4")
    fake = tmp_path / "fake.mp4"
    fake.write_text("không phải video", encoding="utf-8")
    with pytest.raises(media.MediaToolError):
        media.assemble([fake], tmp_path / "x.mp4")
    assert not (tmp_path / "x.mp4").exists()
