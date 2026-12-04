"""Mô tả khung hình bằng mô hình đọc ảnh (video không lời). Mô hình đọc ảnh trong các test này là GIẢ LẬP:
không gọi Ollama thật (conftest chặn), trừ khi truyền bộ mô tả giả hoặc transport giả lập."""
from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest

from app import jobs, production, source_fetch, vision
from app.source_fetch import gather_evidence
from app.vision import describe_frames as real_describe   # lấy trước khi conftest chặn bản thật

from .conftest import make_clip, make_config, needs_ffmpeg
from .test_flow_mock import quiet
from .test_production import FakeModel, file_job, hooks

STEPS = ["Hands cut a watermelon into chunks on a wooden board.",
         "Hands drop watermelon chunks into a juicer.",
         "Pineapple pieces and ginger in the juicer chamber.",
         "A glass of pink juice with a lemon slice and a straw."]


def music_only(path, out_json):
    """Video chỉ có nhạc: phiên âm không ra lời."""
    return {"text": "", "segments": [], "model": "fake", "dropped_no_speech": [{"start": 0, "end": 4}]}


def fake_describer(calls):
    def run(frames, log=print):
        calls.append([Path(p) for _, p in frames])
        return {"model": "qwen2.5vl:3b", "frames": [{"t": t, "path": str(p), "text": STEPS[i % len(STEPS)]}
                                                    for i, (t, p) in enumerate(frames)]}
    return run


def _job(clip):
    return {"job_id": "j1", "source_kind": "file", "source_stt": None, "source_video_url": None,
            "source_file": str(clip), "recipe_name": None, "category": None, "transformation_request": None}


@needs_ffmpeg
def test_music_only_video_gets_content_from_frame_descriptions(conn, tmp_path):
    clip = make_clip(tmp_path / "goc.mp4", seconds=8)
    calls = []
    ev = gather_evidence(make_config(tmp_path), conn, _job(clip), tmp_path / "job", log=quiet,
                         transcribe=music_only, describe_frames=fake_describer(calls))
    assert ev["has_content"] is True and ev["missing"] == []
    assert len(calls) == 1 and len(calls[0]) == source_fetch.VISION_FRAMES
    assert all(p.parent == tmp_path / "job" / "source" / "frames" and p.stat().st_size > 0 for p in calls[0])
    assert len(ev["keyframes"]) == source_fetch.MAX_KEYFRAMES          # khung chọn ảnh tham chiếu không đổi
    item = next(i for i in ev["items"] if i["kind"] == "frame_description")
    assert "qwen2.5vl:3b" in item["label"] and "có thể nhầm" in item["label"]
    lines = item["text"].splitlines()
    assert len(lines) == source_fetch.VISION_FRAMES and lines[0].endswith(STEPS[0])
    times = [float(line.split("s:", 1)[0]) for line in lines]
    assert times == sorted(times)
    assert ev["visual"]["status"] == "done"
    # lần sau dùng lại, không mô tả lại
    again = gather_evidence(make_config(tmp_path), conn, _job(clip), tmp_path / "job", log=quiet,
                            transcribe=music_only, describe_frames=fake_describer(calls))
    assert again == ev and len(calls) == 1


@needs_ffmpeg
def test_vision_unavailable_is_a_note_and_still_missing(conn, tmp_path):
    clip = make_clip(tmp_path / "goc.mp4", seconds=4)
    ev = gather_evidence(make_config(tmp_path), conn, _job(clip), tmp_path / "job", log=quiet,
                         transcribe=music_only)      # conftest: mô hình đọc ảnh thật bị tắt
    assert ev["has_content"] is False and source_fetch.MISSING_SPEECH_FILE in ev["missing"]
    assert ev["visual"]["status"] == "unavailable"
    assert any(n.startswith("Chưa mô tả khung hình") for n in ev["notes"])
    assert not any(i["kind"] == "frame_description" for i in ev["items"])


@needs_ffmpeg
def test_old_evidence_without_descriptions_is_completed(conn, tmp_path):
    clip = make_clip(tmp_path / "goc.mp4", seconds=4)
    transcribed = []

    def counting(path, out_json):
        transcribed.append(path)
        return music_only(path, out_json)
    first = gather_evidence(make_config(tmp_path), conn, _job(clip), tmp_path / "job", log=quiet,
                            transcribe=counting)
    assert first["has_content"] is False
    calls = []
    ev = gather_evidence(make_config(tmp_path), conn, _job(clip), tmp_path / "job", log=quiet,
                         transcribe=counting, describe_frames=fake_describer(calls))
    assert len(transcribed) == 1 and len(calls) == 1          # không phiên âm lại, chỉ bổ sung mô tả
    assert ev["has_content"] is True and ev["missing"] == []
    assert not any(n.startswith("Chưa mô tả khung hình") for n in ev["notes"])
    ids = [i["id"] for i in ev["items"]]
    assert len(ids) == len(set(ids))
    saved = json.loads((tmp_path / "job" / "source" / "evidence.json").read_text(encoding="utf-8"))
    assert saved["has_content"] is True


@needs_ffmpeg
def test_too_few_descriptions_do_not_count(conn, tmp_path):
    clip = make_clip(tmp_path / "goc.mp4", seconds=4)

    def mostly_blank(frames, log=print):
        return {"model": "m", "frames": [{"t": t, "path": str(p), "text": "A hand." if i < 2 else ""}
                                         for i, (t, p) in enumerate(frames)]}
    ev = gather_evidence(make_config(tmp_path), conn, _job(clip), tmp_path / "job", log=quiet,
                         transcribe=music_only, describe_frames=mostly_blank)
    assert ev["has_content"] is False
    assert any("bỏ trống" in n for n in ev["notes"])


@needs_ffmpeg
def test_production_analysis_reads_frame_descriptions(conn, tmp_path):
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path)

    class Recording(FakeModel):
        def __init__(self):
            super().__init__()
            self.prompts = []

        def complete_json(self, system, user, *, timeout=600):
            self.prompts.append(user)
            return super().complete_json(system, user, timeout=timeout)
    model = Recording()
    calls = []
    h = hooks(model) | {"transcribe": music_only, "describe_frames": fake_describer(calls)}
    out = production.run(cfg, conn, job_id, log=quiet, hooks=h)
    assert out["code"] == "GENERATE_BLOCKED"                  # qua phân tích + kịch bản, dừng ở chỗ cần Flow
    assert production.ANALYZE_SYSTEM in model.calls
    analysis_prompt = model.prompts[model.calls.index(production.ANALYZE_SYSTEM)]
    assert "frame_description" in analysis_prompt and STEPS[1] in analysis_prompt
    state = production.load_state(jobs.get_job(conn, job_id))
    assert "mô tả" in state["stages"]["source"]["detail"]


# ---------- vision.describe_frames (Ollama giả lập bằng httpx.MockTransport) ----------
def _frames(tmp_path, n=2):
    out = []
    for i in range(n):
        p = tmp_path / f"f{i}.jpg"
        p.write_bytes(b"\xff\xd8jpeg" + bytes([i]))
        out.append((i * 1.5, p))
    return out


def test_describe_frames_sends_images_to_local_ollama(tmp_path):
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append((str(request.url), body))
        return httpx.Response(200, json={"message": {"content": "  Hands slice\n a watermelon. "}})
    frames = _frames(tmp_path)
    out = real_describe(frames, log=quiet, base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handler))
    assert out["model"] == vision.DEFAULT_MODEL
    assert [f["text"] for f in out["frames"]] == ["Hands slice a watermelon."] * 2
    url, body = seen[0]
    assert url == "http://127.0.0.1:11434/api/chat" and body["model"] == vision.DEFAULT_MODEL
    assert base64.b64decode(body["messages"][0]["images"][0]) == frames[0][1].read_bytes()
    assert body["stream"] is False


def test_describe_frames_missing_model_or_ollama_down(tmp_path):
    missing = httpx.MockTransport(lambda r: httpx.Response(404, json={"error": "model not found"}))
    with pytest.raises(vision.VisionUnavailable, match="ollama pull"):
        real_describe(_frames(tmp_path), log=quiet, transport=missing)

    def down(request):
        raise httpx.ConnectError("refused", request=request)
    with pytest.raises(vision.VisionUnavailable, match="Không kết nối được Ollama"):
        real_describe(_frames(tmp_path), log=quiet, transport=httpx.MockTransport(down))


def test_describe_frames_one_bad_frame_is_kept_blank(tmp_path):
    answers = iter([httpx.Response(500, text="boom"), httpx.Response(200, json={"message": {"content": "A glass."}})])
    out = real_describe(_frames(tmp_path), log=quiet, transport=httpx.MockTransport(lambda r: next(answers)))
    assert out["frames"][0]["text"] == "" and "HTTP 500" in out["frames"][0]["error"]
    assert out["frames"][1]["text"] == "A glass."


def test_vision_model_env_override(monkeypatch):
    monkeypatch.setenv("AGENT_VISION_MODEL", "llava:7b")
    assert vision.vision_model() == "llava:7b"
    monkeypatch.delenv("AGENT_VISION_MODEL")
    assert vision.vision_model() == vision.DEFAULT_MODEL
