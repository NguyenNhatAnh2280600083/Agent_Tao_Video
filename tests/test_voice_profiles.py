"""Kiểm thử giọng nói cá nhân. Công cụ giọng ở đây là GIẢ (phát tiếng bíp), chỉ đăng ký trong kiểm thử:
các kiểm thử này không nói gì về chất giọng hay phát âm tiếng Việt."""
from __future__ import annotations

import json
import math
import subprocess
import wave
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import attempts, duration_plan, jobs, media, narration, production, source_fetch, vi_text
from app import voice_audio, voice_profiles
from app.connectors import voice_base
from app.flow.browser import first_page, flow_context
from app.web import create_app

from .conftest import make_clip, make_config, needs_ffmpeg
from .test_flow_mock import mock_server, needs_chrome, quiet  # noqa: F401 (fixture dùng chung)
from .test_production import FakeModel, file_job, hooks
from .test_web import TOKEN, post

NO_TOOLS = {"vad_model": None, "embedder": None}
TEXT = "Rửa sạch 200 g nho. Bạn thử chưa? Cho vào máy ép rồi rót ra ly."


class FakeVoice:
    """Công cụ giọng giả: mỗi đoạn là một tiếng bíp dài theo số âm tiết."""

    def __init__(self, kind="local"):
        self.kind = kind
        self.spoken: list[str] = []
        self.fail: voice_base.VoiceError | None = None
        self.seconds: float | None = None      # ép độ dài mỗi đoạn (giả giọng đọc quá chậm)
        self.max_chars = 256
        self.remote_delete = False
        self.delete_result = {"deleted": True, "message": "Đã xóa ở công cụ giả."}
        self.made = 0

    def info(self):
        return {"id": "fake", "name": "Giọng giả (kiểm thử)", "kind": self.kind, "configured": True, "message": None,
                "sends_to": "Gửi tới máy chủ giả để tạo giọng." if self.kind == "api" else None,
                "cost_note": "Phí giả: 0", "license_note": "", "requires_transcript": False,
                "max_chars": self.max_chars, "remote_delete": self.remote_delete, "verification_note": ""}

    def create_voice(self, *, sample, transcript, name, language, consent):
        if self.fail:
            raise self.fail
        self.made += 1
        return {"provider_voice_id": f"fake_{self.made}", "model": "fake-tts", "model_version": "1", "params": {}}

    def synthesize(self, *, voice, text, target):
        if self.fail:
            raise self.fail
        self.spoken.append(text)
        tone(Path(target), self.seconds or max(0.3, duration_plan.syllables(text) / 3.5))
        return {"model": "fake-tts", "cost_text": "Phí giả: 0"}

    def delete_voice(self, voice):
        return dict(self.delete_result)


def tone(target: Path, seconds: float, rate: int = 48000, frequency: int = 300):
    t = np.arange(int(rate * seconds)) / rate
    samples = (0.3 * np.sin(2 * math.pi * frequency * t) * 32767).astype("<i2")
    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(samples.tobytes())


@pytest.fixture
def fake():
    provider = FakeVoice()
    voice_base.register("fake", lambda cfg: provider)
    yield provider
    voice_base._REGISTRY.pop("fake", None)


@pytest.fixture
def cfg(tmp_path):
    return make_config(tmp_path / "data")


def sample_file(tmp_path, seconds=6, name="giong.wav") -> Path:
    target = tmp_path / name
    tone(target, seconds, frequency=220)
    return target


def new_profile(conn, cfg, tmp_path, name="Giọng thử", **extra) -> str:
    fields = {"relation": "own", "confirmed": True, "tools": NO_TOOLS, **extra}
    return voice_profiles.create(conn, cfg, name=name, sample=sample_file(tmp_path), original_name="bản thu.wav",
                                 **fields)["voice_profile_id"]


def approved_profile(conn, cfg, tmp_path, name="Giọng thử") -> str:
    profile_id = new_profile(conn, cfg, tmp_path, name)
    voice_profiles.build(conn, cfg, profile_id, provider_id="fake")
    made = voice_profiles.preview(conn, cfg, profile_id, TEXT, tools=NO_TOOLS, transcribe=None)
    voice_profiles.approve(conn, cfg, profile_id, made["syntheses"][0]["synthesis_id"])
    return profile_id


# ---------- văn bản ----------
def test_numbers_units_and_chunks_keep_every_word():
    assert vi_text.normalize("200 ml sữa, 15 g mật, 1/2 quả, 2-3 phút, 1,5 kg") == (
        "hai trăm mi li lít sữa, mười lăm gam mật, một phần hai quả, hai đến ba phút, một phẩy năm ki lô gam")
    text = "Câu một ngắn. Câu hai dài hơn một chút, có dấu phẩy ở giữa! Câu ba?\n\nĐoạn mới kết thúc ở đây."
    chunks = vi_text.split_chunks(text, 30)
    assert all(len(c) <= 30 for c in chunks)
    assert " ".join(chunks).split() == text.split()
    diff = vi_text.compare("cho đường vào ly", "cho vào ly ly")
    assert "đường" in diff["missing"] and diff["extra"] == ["ly"]


# ---------- bản thu và quyền ----------
@needs_ffmpeg
def test_consent_and_bad_samples_are_rejected_and_nothing_is_kept(tmp_path, conn, cfg):
    sample = sample_file(tmp_path)
    for fields in ({"confirmed": False, "relation": "own"}, {"confirmed": True, "relation": "permitted"}):
        with pytest.raises(voice_profiles.VoiceProfileError):
            voice_profiles.create(conn, cfg, name="A", sample=sample, original_name="a.wav", tools=NO_TOOLS, **fields)
    with pytest.raises(voice_profiles.VoiceProfileError, match="Thời lượng"):
        voice_profiles.create(conn, cfg, name="A", sample=sample_file(tmp_path, 1, "ngan.wav"), original_name="n.wav",
                              relation="own", confirmed=True, tools=NO_TOOLS)
    assert voice_profiles.list_profiles(conn, cfg) == []
    assert not list((cfg.data_dir / "voices").rglob("*.wav")) if (cfg.data_dir / "voices").exists() else True


@needs_ffmpeg
def test_original_is_untouched_and_checks_do_not_claim_clean(tmp_path, conn, cfg):
    sample = sample_file(tmp_path)
    before = sample.read_bytes()
    profile_id = new_profile(conn, cfg, tmp_path)
    original = voice_profiles.sample_file(conn, cfg, profile_id, "original")
    assert original.read_bytes() == before
    assert voice_profiles.sample_file(conn, cfg, profile_id, "processed").is_file()
    view = voice_profiles.view(conn, cfg, profile_id)
    checks = {c["id"]: c["status"] for c in view["sample"]["report"]["checks"]}
    assert checks["music"] == "unknown" and checks["speakers"] == "unknown"
    assert view["status"] == "draft" and view["consent"]["relation"] == "own"


@needs_ffmpeg
def test_without_a_connected_tool_nothing_pretends_to_succeed(tmp_path, conn, cfg):
    profile_id = new_profile(conn, cfg, tmp_path)
    for provider_id in (None, "khong-co", "vieneu", "voxcpm"):   # chưa cài trong thư mục dữ liệu tạm
        with pytest.raises(voice_profiles.VoiceProfileError):
            voice_profiles.build(conn, cfg, profile_id, provider_id=provider_id)
    with pytest.raises(voice_profiles.VoiceProfileError):
        voice_profiles.preview(conn, cfg, profile_id, TEXT, tools=NO_TOOLS, transcribe=None)
    view = voice_profiles.view(conn, cfg, profile_id)
    assert view["status"] == "draft" and view["syntheses"] == []


@needs_ffmpeg
def test_external_tool_needs_consent_before_sample_is_sent(tmp_path, conn, cfg, fake):
    fake.kind = "api"
    profile_id = new_profile(conn, cfg, tmp_path)
    with pytest.raises(voice_profiles.VoiceProfileError, match="máy chủ giả"):
        voice_profiles.build(conn, cfg, profile_id, provider_id="fake")
    assert fake.made == 0
    view = voice_profiles.build(conn, cfg, profile_id, provider_id="fake", confirm_send=True)
    assert view["status"] == "ready" and "sample_sent" in [h["action"] for h in view["history"]]
    # công cụ ngoài không hỗ trợ xóa: phải nói rõ là chưa xóa được phía nhà cung cấp
    assert "CHƯA được xóa" in voice_profiles.delete(conn, cfg, profile_id)


# ---------- vòng đời hồ sơ ----------
@needs_ffmpeg
def test_preview_approve_default_archive_delete(tmp_path, conn, cfg, fake):
    profile_id = new_profile(conn, cfg, tmp_path)
    voice_profiles.build(conn, cfg, profile_id, provider_id="fake")
    with pytest.raises(voice_profiles.VoiceProfileError):
        voice_profiles.set_default(conn, profile_id)                 # chưa nghe duyệt
    made = voice_profiles.preview(conn, cfg, profile_id, TEXT, tools=NO_TOOLS, transcribe=lambda p: TEXT)
    take = made["syntheses"][0]
    assert take["check"]["blocking"] == [] and take["check"]["match"] == 1.0 and take["cost_text"] == "Phí giả: 0"
    assert voice_profiles.synthesis_file(conn, cfg, profile_id, take["synthesis_id"]).is_file()
    assert "hai trăm gam" in " ".join(fake.spoken)

    voice_profiles.build(conn, cfg, profile_id, provider_id="fake")  # giọng mới: bản thử cũ không dùng để duyệt
    with pytest.raises(voice_profiles.VoiceProfileError):
        voice_profiles.approve(conn, cfg, profile_id, take["synthesis_id"])
    take = voice_profiles.preview(conn, cfg, profile_id, TEXT, tools=NO_TOOLS, transcribe=None)["syntheses"][0]
    voice_profiles.approve(conn, cfg, profile_id, take["synthesis_id"])
    voice_profiles.set_default(conn, profile_id)
    assert voice_profiles.default_id(conn) == profile_id

    voice_profiles.archive(conn, cfg, profile_id, True)
    assert voice_profiles.default_id(conn) is None and voice_profiles.choices(conn, cfg) == []
    voice_profiles.archive(conn, cfg, profile_id, False)
    assert [c["id"] for c in voice_profiles.choices(conn, cfg)] == [profile_id]

    fake.remote_delete, fake.delete_result = True, {"deleted": False, "message": "máy chủ bận"}
    with pytest.raises(voice_profiles.VoiceProfileError, match="máy chủ bận"):
        voice_profiles.delete(conn, cfg, profile_id)
    assert voice_profiles.folder(cfg, profile_id).is_dir()          # xóa lỗi thì giữ nguyên
    fake.delete_result = {"deleted": True, "message": "Đã xóa ở công cụ giả."}
    voice_profiles.delete(conn, cfg, profile_id)
    assert not voice_profiles.folder(cfg, profile_id).exists() and voice_profiles.list_profiles(conn, cfg) == []


@needs_ffmpeg
def test_job_snapshot_survives_default_change_and_refuses_substitutes(tmp_path, conn, cfg, fake):
    first = approved_profile(conn, cfg, tmp_path, "Một")
    second = approved_profile(conn, cfg, tmp_path, "Hai")
    voice_profiles.set_default(conn, first)
    snap = voice_profiles.snapshot(conn, cfg)
    assert snap["voice_profile_id"] == first and snap["source"] == "default"
    assert voice_profiles.snapshot(conn, cfg, second)["source"] == "job"
    voice_profiles.set_default(conn, second)
    assert voice_profiles.from_snapshot(conn, cfg, snap)["voice_profile_id"] == first
    voice_profiles.build(conn, cfg, first, provider_id="fake")
    with pytest.raises(voice_profiles.VoiceProfileError, match="tạo lại"):
        voice_profiles.from_snapshot(conn, cfg, snap)
    voice_profiles.delete(conn, cfg, first)
    with pytest.raises(voice_profiles.VoiceProfileError, match="đã bị xóa"):
        voice_profiles.from_snapshot(conn, cfg, snap)


# ---------- đọc lời và kiểm tra ----------
@needs_ffmpeg
def test_long_text_is_split_at_sentences_and_checks_flag_bad_reads(tmp_path, fake):
    fake.max_chars = 40
    target = tmp_path / "doc.wav"
    made = narration.synthesize(fake, {"voice_profile_id": "v"}, TEXT, target)
    assert len(made["chunks"]) > 1 and len(made["joins"]) == len(made["chunks"]) - 1
    assert " ".join(c["text"] for c in made["chunks"]).split() == vi_text.normalize(TEXT).split()
    assert not (tmp_path / "_doc_parts").exists()
    good = narration.check(target, TEXT, transcribe=lambda p: TEXT)
    assert good["blocking"] == [] and abs(good["seconds"] - made["seconds"]) < 0.05
    looped = narration.check(target, TEXT, transcribe=lambda p: f"{TEXT} {TEXT}")
    assert looped["blocking"]
    missing = narration.check(target, TEXT, transcribe=lambda p: "rửa sạch")
    assert missing["blocking"]
    unheard = narration.check(target, TEXT)
    assert {c["id"]: c["status"] for c in unheard["checks"]}["words"] == "unknown"

    silent = tmp_path / "im.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "2",
                    str(silent)], check=True, capture_output=True)
    assert narration.check(silent, TEXT)["blocking"]


@needs_ffmpeg
def test_assembly_mutes_clip_audio_and_never_cuts_speech(tmp_path):
    clips = [make_clip(tmp_path / f"c{i}.mp4", seconds=2) for i in (1, 2)]   # clip có tiếng sine
    voice = tmp_path / "loi.wav"
    tone(voice, 1.0)
    target = tmp_path / "out" / "final.mp4"
    media.assemble(clips, target, narration=[voice, None], narration_lead=0.15, work_dir=tmp_path / "work")
    audio = voice_audio._decode(target, rate=16000, mono=True)

    def level(start, end):
        part = audio[int(start * 16000):int(end * 16000)]
        return float(np.sqrt(np.mean(part ** 2)))

    assert level(0.3, 1.0) > 0.05                 # có lời đọc ở cảnh 1
    assert level(2.2, 3.8) < 0.005                # cảnh 2 không có lời: tiếng clip đã tắt
    long = tmp_path / "dai.wav"
    tone(long, 2.5)
    with pytest.raises(media.MediaToolError):
        media.assemble(clips, tmp_path / "out2" / "final.mp4", narration=[long, None], work_dir=tmp_path / "work2")


# ---------- trong chuỗi sản xuất ----------
def voice_job(conn, cfg, tmp_path, profile_id=None) -> str:
    job_id = file_job(conn, cfg, tmp_path)
    production.set_dialogue_request(conn, job_id, mode="voiceover", voice="female_north", voice_profile_id=profile_id)
    return job_id


def voice_hooks(model=None) -> dict:
    return {**hooks(model), "voice_tools": NO_TOOLS, "narration_transcribe": None}


@needs_ffmpeg
def test_pipeline_narrates_with_default_voice_and_keeps_it(tmp_path, conn, cfg, fake):
    first = approved_profile(conn, cfg, tmp_path, "Một")
    voice_profiles.set_default(conn, first)
    job_id = voice_job(conn, cfg, tmp_path)
    out = production.run(cfg, conn, job_id, log=quiet, hooks=voice_hooks())
    assert out["code"] == "GENERATE_BLOCKED", out                    # đã qua bước đọc lời, dừng trước khi tạo clip
    state = production.load_state(jobs.get_job(conn, job_id))
    assert state["stages"]["narration"]["status"] == "done"
    info = state["narration"]
    assert info["ok"] and info["voice_profile_id"] == first and info["cost"] == ["Phí giả: 0"]
    assert [Path(r["file"]).is_file() for r in info["scenes"]] == [True] * 3
    uses = [s["use_seconds"] for s in state["duration_plan"]["scenes"]]
    assert all(use + 0.01 >= row["seconds"] for use, row in zip(uses, info["scenes"]))
    assert attempts.attempts_used(conn, job_id) == 0

    second = approved_profile(conn, cfg, tmp_path, "Hai")
    voice_profiles.set_default(conn, second)
    state = production.load_state(jobs.get_job(conn, job_id))
    assert state["voice_snapshot"]["voice_profile_id"] == first      # đổi mặc định không đổi công việc cũ

    changed = production.change_job_voice(cfg, conn, job_id, second)  # người dùng chủ động đổi
    assert changed["voice_profile_id"] == second
    state = production.load_state(jobs.get_job(conn, job_id))
    assert "narration" not in state and "narration" not in state["stages"]


@needs_ffmpeg
def test_default_voice_replaces_flow_voice_and_ai_job_can_switch(tmp_path, conn, cfg, fake, monkeypatch):
    assert production.preferred_dialogue(conn, cfg, "ai") == "ai"            # chưa có giọng mặc định: giữ Flow đọc
    first = approved_profile(conn, cfg, tmp_path, "Một")
    voice_profiles.set_default(conn, first)
    assert production.preferred_dialogue(conn, cfg, None) == "voiceover"
    assert production.preferred_dialogue(conn, cfg, "ai") == "voiceover"
    assert production.preferred_dialogue(conn, cfg, "none") == "none"         # "không lời" vẫn là lựa chọn của anh

    job_id = file_job(conn, cfg, tmp_path)
    production.set_dialogue_request(conn, job_id, mode="ai", voice="female_north")
    out = production.run(cfg, conn, job_id, log=quiet, hooks=voice_hooks())
    assert out["code"] == "GENERATE_BLOCKED", out
    job = jobs.get_job(conn, job_id)
    view = production.view(cfg, conn, job, lambda j, f: f)
    step = next(s for s in view["stages"] if s["key"] == "narration")
    assert step["status"] == "skipped" and step["label"] == "Đọc lời bằng giọng cá nhân"
    assert view["narration"]["switch"]["available"] and view["narration"]["default_voice"] == "Một"

    monkeypatch.setattr(production, "_has_attempts", lambda c, j: True)      # đã gửi cảnh lên Flow: không chuyển
    with pytest.raises(jobs.JobError):
        production.change_job_voice(cfg, conn, job_id, None)
    monkeypatch.undo()

    changed = production.change_job_voice(cfg, conn, job_id, None)          # None = giọng mặc định
    assert changed["voice_profile_id"] == first
    state = production.load_state(jobs.get_job(conn, job_id))
    assert production.dialogue_request(state)["mode"] == "voiceover"
    assert "script" not in state and "script" not in state["stages"]        # kịch bản viết lại cho lời thuyết minh
    jobs.set_status(conn, job_id, "READY", step="")
    out = production.run(cfg, conn, job_id, log=quiet, hooks=voice_hooks())
    assert out["code"] == "GENERATE_BLOCKED", out
    state = production.load_state(jobs.get_job(conn, job_id))
    assert state["stages"]["narration"]["status"] == "done" and state["narration"]["voice_profile_id"] == first
    assert attempts.attempts_used(conn, job_id) == 0


@needs_ffmpeg
def test_pipeline_pauses_on_quota_or_missing_voice_without_substituting(tmp_path, conn, cfg, fake):
    missing = voice_job(conn, cfg, tmp_path)
    out = production.run(cfg, conn, missing, log=quiet, hooks=voice_hooks())
    assert out["code"] == "VOICE_PROFILE_MISSING", out

    chosen = approved_profile(conn, cfg, tmp_path, "Riêng")
    other = approved_profile(conn, cfg, tmp_path, "Mặc định")
    voice_profiles.set_default(conn, other)
    job_id = voice_job(conn, cfg, tmp_path, chosen)
    fake.fail = voice_base.VoiceError("Hết hạn mức đọc.", voice_base.QUOTA)
    out = production.run(cfg, conn, job_id, log=quiet, hooks=voice_hooks())
    assert out["status"] == "NEEDS_USER" and out["code"] == voice_base.QUOTA, out
    assert "Hết hạn mức" in out["message"]
    state = production.load_state(jobs.get_job(conn, job_id))
    assert state["voice_snapshot"]["voice_profile_id"] == chosen and not state.get("narration")

    voice_profiles.delete(conn, cfg, chosen)
    fake.fail = None
    jobs.set_status(conn, job_id, "READY")
    out = production.run(cfg, conn, job_id, log=quiet, hooks=voice_hooks())
    assert out["code"] == "VOICE_PROFILE_UNAVAILABLE", out


@needs_ffmpeg
def test_pipeline_rewrites_once_then_stops_when_speech_is_too_long(tmp_path, conn, cfg, fake):
    profile_id = approved_profile(conn, cfg, tmp_path)
    job_id = voice_job(conn, cfg, tmp_path, profile_id)
    fake.seconds = 4.5                                               # dài hơn clip 4 giây
    model = FakeModel()
    out = production.run(cfg, conn, job_id, log=quiet, hooks=voice_hooks(model))
    assert out["code"] == "VOICE_DURATION_INFEASIBLE", out
    assert "không tăng tốc" in out["message"]
    state = production.load_state(jobs.get_job(conn, job_id))
    assert "script" not in state["stages"] and not state["narration"]["ok"]
    assert attempts.attempts_used(conn, job_id) == 0


@needs_chrome
@needs_ffmpeg
def test_voiceover_video_reaches_review_on_mock_flow(tmp_path, conn, fake, mock_server):  # noqa: F811
    @contextmanager
    def headless():
        with flow_context(tmp_path / "profile", "chrome", headless=True) as context:
            yield first_page(context)

    cfg = make_config(tmp_path / "data", url=f"{mock_server}?mode=normal")
    voice_profiles.set_default(conn, approved_profile(conn, cfg, tmp_path))
    job_id = voice_job(conn, cfg, tmp_path)
    run = lambda: production.run(cfg, conn, job_id, log=quiet, browser=headless, hooks=voice_hooks())  # noqa: E731
    assert run()["code"] == "NEED_CREDIT_BUDGET"
    production.grant(conn, job_id, credit_budget=12, retries=0)
    jobs.set_status(conn, job_id, "READY")
    out = run()
    assert out["status"] == "REVIEW", out
    state = production.load_state(jobs.get_job(conn, job_id))
    report = json.loads((Path(out["final"]).parent.parent / "reports" / "final_qc.json").read_text("utf-8"))
    assert report["narration"]["clip_audio"] == "muted" and report["narration"]["scenes"] == 3
    assert state["voice_check"]["verdict"] == "skipped"
    assert Path(out["final"]).is_file()


# ---------- web ----------
@needs_ffmpeg
def test_api_flow_and_profile_survives_restart(tmp_path, conn, cfg, fake, monkeypatch):
    monkeypatch.setattr(source_fetch, "whisper_python", lambda: None)

    def app():
        return create_app(cfg, start_worker=False, token=TOKEN, allowed_hosts={"testserver"},
                          local_settings_path=tmp_path / "local_settings.json")

    auth = {"X-App-Token": TOKEN}
    with TestClient(app()) as c:
        page = c.get("/api/voices").json()
        assert page["profiles"] == [] and {p["id"] for p in page["providers"]} >= {"vieneu", "voxcpm", "fake"}
        assert c.post("/api/voices/uploads", files={"file": ("x.txt", b"abc")}, headers=auth).status_code == 400
        assert c.post("/api/voices/uploads", files={"file": ("a.wav", b"abc")}).status_code == 403   # thiếu mã phiên
        up = c.post("/api/voices/uploads", files={"file": ("giọng tôi.wav", sample_file(tmp_path).read_bytes())},
                    headers=auth)
        assert up.status_code == 200, up.text
        body = {"file_id": up.json()["file_id"], "name": "Của tôi", "relation": "own", "confirmed": False,
                "original_name": "giọng tôi.wav"}
        assert post(c, "/api/voices", body).status_code == 400                 # chưa xác nhận quyền
        made = post(c, "/api/voices", body | {"confirmed": True})
        assert made.status_code == 200, made.text
        profile_id = made.json()["voice_profile_id"]
        assert made.json()["sample"]["original_name"] == "giọng tôi.wav"
        base = f"/api/voices/{profile_id}"
        assert post(c, f"{base}/build", {"provider_id": "vieneu"}).status_code == 409
        assert post(c, f"{base}/build", {"provider_id": "fake"}).status_code == 200
        fake.fail = voice_base.VoiceError("Hết hạn mức đọc.", voice_base.QUOTA)
        bad = post(c, f"{base}/preview", {"text": TEXT})
        assert bad.status_code == 409 and bad.json()["code"] == voice_base.QUOTA
        fake.fail = None
        heard = post(c, f"{base}/preview", {"text": TEXT})
        assert heard.status_code == 200, heard.text
        take = heard.json()["syntheses"][0]
        download = c.get(take["url"] + "?download=true")
        assert download.status_code == 200 and download.content[:4] == b"RIFF"
        assert "attachment" in download.headers["content-disposition"]
        assert c.get(f"{base}/sample/original").status_code == 200
        assert post(c, f"{base}/approve", {"synthesis_id": take["synthesis_id"]}).status_code == 200
        assert post(c, "/api/voices/default", {"voice_profile_id": profile_id}).status_code == 200
        form = c.get("/api/production/form").json()
        assert [v["id"] for v in form["voice_profiles"]] == [profile_id]
        assert post(c, f"{base}/delete", {"confirm": False}).status_code == 400

    with TestClient(app()) as c:                                      # khởi động lại ứng dụng
        page = c.get("/api/voices").json()
        assert page["default_id"] == profile_id and page["profiles"][0]["status"] == "approved"
        assert c.get(page["profiles"][0]["last_preview"]["url"]).status_code == 200
        assert post(c, f"/api/voices/{profile_id}/delete", {"confirm": True}).status_code == 200
        assert c.get("/api/voices").json()["profiles"] == []
