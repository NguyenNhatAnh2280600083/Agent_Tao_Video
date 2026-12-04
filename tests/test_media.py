"""Kiểm tra file video bằng ffprobe/FFmpeg trên clip tổng hợp (không phải clip Flow)."""
from __future__ import annotations

from app import media

from .conftest import make_clip, needs_ffmpeg

pytestmark = needs_ffmpeg


def test_good_clip_passes(sample_clip):
    report = media.qc_video(sample_clip, expect_audio=True, expected_duration=4, aspect_ratio="9:16")
    assert report["passed_automatic_checks"], report["errors"]
    assert report["info"]["width"] == 360 and report["info"]["has_audio"]
    assert report["manual_review_required"]          # luôn nhắc phần cần người duyệt


def test_wrong_aspect_and_duration(sample_clip):
    report = media.qc_video(sample_clip, expected_duration=8, aspect_ratio="16:9")
    codes = {e.split(":")[0] for e in report["errors"]}
    assert codes == {"DURATION_MISMATCH", "ASPECT_MISMATCH"}


def test_missing_audio_when_expected(tmp_path):
    clip = make_clip(tmp_path / "silent.mp4", audio=False)
    report = media.qc_video(clip, expect_audio=True)
    assert any(e.startswith("NO_AUDIO") for e in report["errors"])


def test_missing_empty_and_truncated_files(tmp_path, sample_clip):
    assert media.qc_video(tmp_path / "none.mp4")["errors"][0].startswith("MISSING_FILE")
    (tmp_path / "empty.mp4").write_bytes(b"")
    assert media.qc_video(tmp_path / "empty.mp4")["errors"][0].startswith("EMPTY_FILE")
    data = sample_clip.read_bytes()
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(data[: len(data) // 2])
    report = media.qc_video(broken)
    assert not report["passed_automatic_checks"]


def test_not_a_video(tmp_path):
    fake = tmp_path / "fake.mp4"
    fake.write_text("<html>not a video</html>", encoding="utf-8")
    assert not media.qc_video(fake)["passed_automatic_checks"]
