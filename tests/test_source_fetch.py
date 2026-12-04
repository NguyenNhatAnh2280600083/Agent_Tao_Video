"""Kiểm thử thu thập bằng chứng nguồn. oEmbed/phiên âm được giả lập; clip tạo bằng FFmpeg (dữ liệu test)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app import source_fetch
from app.source_fetch import gather_evidence

from .conftest import make_clip, make_config, needs_ffmpeg

TIKTOK = "https://www.tiktok.com/@kenh/video/7400000000000000001"


def _seed_sheet(conn):
    conn.execute(
        "INSERT INTO source_videos(row_number, stt, category, recipe_name, channel, views_raw, views_snapshot, "
        "views_label, posted_date, video_url, platform_video_id, reference_url, duplicate_of_row, synced_at) "
        "VALUES (2,'1','Đồ uống','Sinh tố xoài','@kenh','412.500',412500,'Lượt xem (01/11/2026)','2026-10-01',?,"
        "'7400000000000000001',NULL,NULL,'2026-11-01T00:00:00+00:00')", (TIKTOK,))


def _job(**kw):
    base = {"job_id": "j1", "source_kind": None, "source_stt": None, "source_video_url": None,
            "source_file": None, "recipe_name": "Sinh tố xoài", "category": "Đồ uống",
            "transformation_request": None}
    base.update(kw)
    return base


def _no_transcribe(*a, **k):
    raise AssertionError("không được gọi phiên âm")


def test_sheet_job_without_caption_has_no_content(conn, tmp_path):
    _seed_sheet(conn)
    calls = []

    def fake_oembed(url):
        calls.append(url)
        return {"title": "", "author_name": "kenh", "thumbnail_url": "https://p16.example/x.jpg"}
    ev = gather_evidence(make_config(tmp_path), conn, _job(source_stt="1", transformation_request="Làm bản 30s"),
                         tmp_path / "job", log=lambda *_: None, fetch_oembed=fake_oembed,
                         transcribe=_no_transcribe)
    assert calls == [TIKTOK]
    assert ev["has_content"] is False
    assert source_fetch.MISSING_SPEECH in ev["missing"] and source_fetch.MISSING_FRAMES in ev["missing"]
    kinds = [i["kind"] for i in ev["items"]]
    assert kinds == ["sheet_metadata", "oembed", "user_request"]
    assert [i["id"] for i in ev["items"]] == ["E1", "E2", "E3"]
    sheet = ev["items"][0]["text"]
    assert "412.500" in sheet and "LƯU TRONG SHEET" in sheet and "KHÔNG phải lượt xem hiện tại" in sheet
    assert "Lượt xem (01/11/2026)" in sheet
    assert ev["oembed"] == {"author_name": "kenh", "thumbnail_url": "https://p16.example/x.jpg"}
    # Không tự viết phân tích từ tên công thức.
    assert all("Sinh tố xoài" not in i["text"] for i in ev["items"] if i["kind"] != "sheet_metadata")
    saved = json.loads((tmp_path / "job" / "source" / "evidence.json").read_text(encoding="utf-8"))
    assert saved["items"] == ev["items"]


def test_link_with_caption_has_content(conn, tmp_path):
    ev = gather_evidence(make_config(tmp_path), conn, _job(source_kind="link", source_video_url=TIKTOK),
                         tmp_path / "job", log=lambda *_: None,
                         fetch_oembed=lambda url: {"title": "Sinh tố xoài 2 phút #xoai"},
                         transcribe=_no_transcribe)
    assert ev["has_content"] is True and ev["oembed"]["title"] == "Sinh tố xoài 2 phút #xoai"
    assert source_fetch.MISSING_SPEECH not in ev["missing"]
    assert source_fetch.MISSING_FRAMES in ev["missing"]


def test_oembed_failure_is_a_note_not_an_item(conn, tmp_path):
    def boom(url):
        raise RuntimeError("mạng lỗi")
    ev = gather_evidence(make_config(tmp_path), conn, _job(source_video_url=TIKTOK), tmp_path / "job",
                         log=lambda *_: None, fetch_oembed=boom, transcribe=_no_transcribe)
    assert ev["items"] == [] and ev["oembed"] is None
    assert any("oEmbed" in n for n in ev["notes"]) and ev["has_content"] is False


def test_non_tiktok_link_not_fetched(conn, tmp_path):
    ev = gather_evidence(make_config(tmp_path), conn, _job(source_video_url="https://youtube.com/watch?v=x"),
                         tmp_path / "job", log=lambda *_: None,
                         fetch_oembed=lambda url: pytest.fail("không được gọi oEmbed"),
                         transcribe=_no_transcribe)
    assert ev["oembed"] is None and any("tiktok.com" in n for n in ev["notes"])
    assert not source_fetch.is_tiktok_url("https://tiktok.com.evil.example/x")
    assert source_fetch.is_tiktok_url("https://vt.tiktok.com/abc")


@needs_ffmpeg
def test_uploaded_file_keyframes_transcript_and_cache(conn, tmp_path):
    clip = make_clip(tmp_path / "goc.mp4", seconds=4)
    calls = []

    def fake_transcribe(path, out_json):
        calls.append(Path(path))
        data = {"model": "small", "language": "vi", "text": "Hôm nay mình làm sinh tố xoài thật đơn giản nhé",
                "segments": [{"start": 0.0, "end": 2.5, "text": "Hôm nay mình làm sinh tố xoài thật đơn giản nhé"}]}
        Path(out_json).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data
    job = _job(source_kind="file", source_file=str(clip))
    job_dir = tmp_path / "job"
    ev = gather_evidence(make_config(tmp_path), conn, job, job_dir, log=lambda *_: None,
                         transcribe=fake_transcribe, fetch_oembed=lambda u: pytest.fail("không gọi oEmbed"))
    assert len(ev["keyframes"]) == 6
    assert [Path(k).name for k in ev["keyframes"]] == [f"ref_{i:02d}.jpg" for i in range(1, 7)]
    assert all(Path(k).stat().st_size > 0 for k in ev["keyframes"])
    assert ev["probe"]["has_audio"] and ev["probe"]["width"] == 360 and ev["probe"]["height"] == 640
    assert ev["has_content"] is True and ev["missing"] == []
    assert ev["transcript"]["path"] == str(job_dir / "source" / "transcript.json")
    assert {i["kind"] for i in ev["items"]} == {"probe", "keyframe", "transcript"}
    assert ev["source_file_sig"]

    again = gather_evidence(make_config(tmp_path), conn, job, job_dir, log=lambda *_: None,
                            transcribe=fake_transcribe)
    assert again == ev and len(calls) == 1
    gather_evidence(make_config(tmp_path), conn, job, job_dir, log=lambda *_: None, force=True,
                    transcribe=fake_transcribe)
    assert len(calls) == 2
    # Đổi file → thu thập lại.
    make_clip(clip, seconds=2)
    changed = gather_evidence(make_config(tmp_path), conn, job, job_dir, log=lambda *_: None,
                              transcribe=fake_transcribe)
    assert len(calls) == 3 and changed["probe"]["duration_seconds"] < 3


@needs_ffmpeg
def test_file_with_short_transcript_or_failure(conn, tmp_path):
    clip = make_clip(tmp_path / "goc.mp4", seconds=2)
    ev = gather_evidence(make_config(tmp_path), conn, _job(source_kind="file", source_file=str(clip)),
                         tmp_path / "job", log=lambda *_: None,
                         transcribe=lambda p, o: {"text": "ờ", "segments": [], "model": "small"})
    assert ev["has_content"] is False and source_fetch.MISSING_SPEECH_FILE in ev["missing"]

    def broken(p, o):
        raise RuntimeError("whisper hỏng")
    ev2 = gather_evidence(make_config(tmp_path), conn, _job(source_kind="file", source_file=str(clip)),
                          tmp_path / "job2", log=lambda *_: None, transcribe=broken)
    assert ev2["transcript"] is None and any("Phiên âm thất bại" in n for n in ev2["notes"])
    assert ev2["keyframes"]


@needs_ffmpeg
def test_file_without_audio_skips_transcribe(conn, tmp_path):
    clip = make_clip(tmp_path / "cam.mp4", seconds=2, audio=False)
    ev = gather_evidence(make_config(tmp_path), conn, _job(source_kind="file", source_file=str(clip)),
                         tmp_path / "job", log=lambda *_: None, transcribe=_no_transcribe)
    assert any("không có luồng âm thanh" in n for n in ev["notes"]) and ev["has_content"] is False


def test_default_transcribe_without_python(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_WHISPER_PYTHON", str(tmp_path / "khong_co.exe"))
    with pytest.raises(source_fetch.TranscribeUnavailable):
        source_fetch.default_transcribe(tmp_path / "a.mp4", tmp_path / "t.json")


# ---------- faster-whisper thật (chỉ khi có Python + faster-whisper) ----------
def _whisper_python_ready() -> str | None:
    py = source_fetch.whisper_python()
    if not py:
        return None
    try:
        r = subprocess.run([py, "-I", "-c", "import faster_whisper"], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return py if r.returncode == 0 else None


@needs_ffmpeg
@pytest.mark.skipif(not _whisper_python_ready(), reason="cần Python có faster-whisper")
def test_real_whisper_on_silent_clip(tmp_path):
    clip = tmp_path / "im_lang.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=160x284:r=10:d=3",
                    "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "3", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(clip)], check=True, capture_output=True)
    out = tmp_path / "t.json"
    data = source_fetch.default_transcribe(clip, out)
    assert out.is_file() and data["model"] == "small"
    assert isinstance(data["segments"], list) and len(data["text"]) < 40


@needs_ffmpeg
def test_hallucinated_transcript_is_dropped(conn, tmp_path):
    """Video chỉ có nhạc: Whisper (ép tiếng Việt) hay bịa câu 'subscribe cho kênh...' → không coi là lời nói."""
    clip = make_clip(tmp_path / "goc.mp4", seconds=2)
    fake = "Hãy subscribe cho kênh Ghiền Mì Gõ Để không bỏ lỡ những video hấp dẫn"
    ev = gather_evidence(make_config(tmp_path), conn, _job(source_kind="file", source_file=str(clip)),
                         tmp_path / "job", log=lambda *_: None,
                         transcribe=lambda p, o: {"text": fake, "model": "small", "language": "vi",
                                                  "segments": [{"start": 0.2, "end": 2.1, "text": fake}]})
    assert ev["has_content"] is False and not any(i["kind"] == "transcript" for i in ev["items"])
    assert any("nghi bịa" in n for n in ev["notes"])
    # lời thật vẫn giữ, kèm ngôn ngữ nhận ra
    real = "Today we blend mango with yogurt and a little honey, then pour it over ice."
    ev2 = gather_evidence(make_config(tmp_path), conn, _job(source_kind="file", source_file=str(clip)),
                          tmp_path / "job2", log=lambda *_: None,
                          transcribe=lambda p, o: {"text": real, "model": "small", "language": "en",
                                                   "segments": [{"start": 0, "end": 4, "text": real}]})
    assert ev2["has_content"] and any("ngôn ngữ en" in i["label"] for i in ev2["items"] if i["kind"] == "transcript")


def test_whisper_script_defaults_to_auto_language():
    assert 'language: str = "auto"' in Path(source_fetch.__file__).read_text(encoding="utf-8")
    script = source_fetch.WHISPER_SCRIPT.read_text(encoding="utf-8")
    assert "no_speech_prob" in script and "condition_on_previous_text=False" in script
