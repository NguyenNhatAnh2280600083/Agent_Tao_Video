"""Kiểm thử chuỗi sản xuất tự động. Mô hình viết kịch bản, phiên âm và Flow đều là GIẢ LẬP (mock)."""
from __future__ import annotations

from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app import attempts, db, jobs, production, taskqueue
from app.flow.browser import first_page, flow_context
from app.web import create_app

from .conftest import LIMITS, make_clip, make_config, needs_ffmpeg
from .test_flow_mock import mock_server, needs_chrome, quiet  # noqa: F401 (fixture dùng chung)
from .test_web import TOKEN, post

SPEECH = ("Hôm nay mình làm nước ép nho tươi. Rửa sạch nho, bỏ cuống, cho vào máy ép cùng một chút nước lạnh, "
          "lọc bỏ bã rồi rót ra ly có đá. Uống ngay để giữ vị tươi.")


class FakeModel:
    """Mô hình giả: trả JSON cố định, ghi lại lời gọi. Chỉ dùng trong kiểm thử."""

    def __init__(self):
        self.calls = []

    def status(self):
        return {"configured": True, "provider": "fake", "name": "Mô hình giả", "model": "fake-1",
                "sends_to": "không đâu", "message": ""}

    def complete_json(self, system, user, *, timeout=600):
        self.calls.append(system)
        if system == production.ANALYZE_SYSTEM:
            return {"audience": {"text": "Người bận rộn muốn đồ uống tươi", "evidence": ["E1"]},
                    "benefit": {"text": "Làm nước nho trong 5 phút", "evidence": ["E1"]},
                    "claims": [{"text": "Rửa nho, bỏ cuống", "evidence": ["E1"]},
                               {"text": "Ý bịa không có dẫn chứng", "evidence": ["E99"]}],
                    "key_steps": ["Rửa nho", "Ép", "Lọc", "Rót"]}
        return {"title": "Nước ép nho tươi", "hook": "5 phút", "audience": "Người bận rộn", "benefit": "Nhanh, tươi",
                "continuity_bible": "white marble counter, soft daylight",
                "scenes": [{"scene_id": "x", "narration_vi": "Rửa sạch nho", "prompt_en": "Hands rinse grapes."},
                           {"scene_id": "y", "narration_vi": "Ép và rót ra ly", "prompt_en": "Hands pour juice."},
                           {"scene_id": "z", "narration_vi": "thừa", "prompt_en": "Extra scene."}]}


def fake_transcribe(path, out_json):
    return {"text": SPEECH, "segments": [{"start": 0, "end": 4, "text": SPEECH}], "model": "fake"}


def hooks(model=None):
    return {"model": model or FakeModel(), "transcribe": fake_transcribe, "fetch_oembed": lambda url: None}


def file_job(conn, cfg, tmp_path, budget=None, profile_id="hands_30s", seconds=10):
    clip = make_clip(tmp_path / "goc.mp4", seconds=seconds)
    snapshot = dict(cfg.test_scene) | {"provider": "google_flow", "compose": None, "fallback_model": None,
                                       "credit_limit": None, "retries": 0}
    snapshot.pop("scene_id", None)
    snapshot.pop("prompt", None)
    return jobs.create_production_job(conn, LIMITS, source={"kind": "file", "path": str(clip), "name": "Nước ép nho"},
                                      request="Làm lại chỉ thấy tay", profile=production.profile(profile_id),
                                      gen_config=snapshot, custom=False, credit_budget=budget, retries=0)


# ---------- không cần Chrome ----------
def test_link_without_content_stops_and_asks_for_file(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id = jobs.create_production_job(conn, LIMITS, source={"kind": "link", "url": "https://www.tiktok.com/@a/video/1"},
                                        request="", profile=production.profile("hands_15s"), gen_config={},
                                        custom=False, credit_budget=None, retries=1)
    model = FakeModel()
    out = production.run(cfg, conn, job_id, log=quiet, hooks=hooks(model))
    assert out["status"] == "NEEDS_USER" and out["code"] == "NEED_SOURCE_VIDEO"
    assert model.calls == []                       # không phân tích chỉ từ tên công thức
    view = production.view(cfg, conn, jobs.get_job(conn, job_id), lambda j, p: p)
    assert {s["id"]: s["status"] for s in view["stages"]}["source"] == "blocked"
    ready = production.readiness(cfg, conn, jobs.get_job(conn, job_id), model.status(), None)
    assert any(m["action"] == "upload" and m["blocking"] for m in ready["missing"])


@needs_ffmpeg
def test_pause_before_start_and_resume_flag(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path)
    jobs.set_status(conn, job_id, "READY")
    assert production.request_pause(conn, job_id) == "PAUSED"
    out = production.run(cfg, conn, job_id, log=quiet, hooks=hooks())
    assert out["status"] == "PAUSED"
    production.clear_pause(conn, job_id)
    assert not jobs.get_job(conn, job_id)["pause_requested"]


@needs_ffmpeg
def test_no_budget_stops_before_any_generation_without_browser(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path)
    model = FakeModel()
    out = production.run(cfg, conn, job_id, log=quiet, hooks=hooks(model))   # không có trình duyệt
    assert out["status"] == "NEEDS_USER" and out["code"] == "GENERATE_BLOCKED"
    job = jobs.get_job(conn, job_id)
    state = production.load_state(job)
    plan = state["duration_plan"]
    assert plan["reference"]["source"] == "ffprobe" and abs(plan["reference"]["seconds"] - 10) < 0.2
    assert [s["gen_seconds"] for s in plan["scenes"]] == [4, 4, 4]     # gốc 10 giây, clip 4 giây → 3 cảnh
    assert abs(sum(s["use_seconds"] for s in plan["scenes"]) - plan["target_seconds"]) < 0.02
    assert state["scene_ids"] == ["S01", "S02", "S03"]
    assert state["plan_history"][0]["to"] == 3
    assert state["analysis"]["dropped_unsupported_claims"] == 1    # ý không dẫn chứng bị loại
    assert attempts.attempts_used(conn, job_id) == 0
    # chạy lại không gọi lại mô hình cho các bước đã xong
    production.run(cfg, conn, job_id, log=quiet, hooks=hooks(model))
    assert len(model.calls) == 2


# ---------- đầu cuối trên Flow giả lập ----------
@needs_chrome
@needs_ffmpeg
def test_full_run_on_mock_flow_stops_for_budget_then_reaches_review(tmp_path, conn, mock_server):  # noqa: F811
    @contextmanager
    def headless():
        with flow_context(tmp_path / "profile", "chrome", headless=True) as context:
            yield first_page(context)

    cfg = make_config(tmp_path / "data", url=f"{mock_server}?mode=normal")
    job_id = file_job(conn, cfg, tmp_path)
    model = FakeModel()

    out = production.run(cfg, conn, job_id, log=quiet, browser=headless, hooks=hooks(model))
    assert out["status"] == "NEEDS_USER" and out["code"] == "NEED_CREDIT_BUDGET", out
    assert "12 credit" in out["message"]                      # 4 credit × 3 cảnh, đọc từ trang
    assert attempts.attempts_used(conn, job_id) == 0          # chưa cấp ngân sách: không bấm tạo

    item = production.list_item(cfg, conn, jobs.get_job(conn, job_id), lambda j, p: p)
    assert item["bucket"] == "intervention" and item["scenes_downloaded"] == 0 and item["scenes_total"] == 3

    production.grant(conn, job_id, credit_budget=12, retries=0)
    jobs.set_status(conn, job_id, "READY")
    out = production.run(cfg, conn, job_id, log=quiet, browser=headless, hooks=hooks(model))
    assert out["status"] == "REVIEW", out
    job = jobs.get_job(conn, job_id)
    assert job["status"] == "REVIEW" and job["review_status"] == "PENDING"
    assert attempts.credits_committed(conn, job_id) == 12
    state = production.load_state(job)
    gate = state["final"]["gate"]
    assert gate["blocking"] == [] and gate["scenes"] == "3/3"
    assert abs(state["final"]["actual_seconds"] - state["duration_plan"]["target_seconds"]) <= 1.0
    view = production.view(cfg, conn, job, lambda j, p: p)
    assert [x["status"] for x in view["scene_states"]] == ["downloaded"] * 3
    assert view["duration"]["actual_seconds"] and view["duration"]["reference"]["source"] == "ffprobe"
    item = production.list_item(cfg, conn, job, lambda j, p: p)
    assert item["bucket"] == "review" and item["scenes_downloaded"] == 3 and "download" in item["actions"]
    final = production.final_view(cfg, job, lambda j, p: p)
    assert final["mp4_url"].endswith("/final.mp4") and final["qc"]["passed_automatic_checks"]
    assert final["summary"]["audience"] == "Người bận rộn"
    assert (tmp_path / "data").exists()

    # duyệt "yêu cầu sửa" tạo bản mới, bản cũ giữ nguyên file
    res = production.review(cfg, conn, job_id, "change", "Thêm cảnh rót đá")
    child = jobs.get_job(conn, res["new_job_id"])
    assert child["parent_job_id"] == job_id and child["status"] == "DRAFT"
    assert "Thêm cảnh rót đá" in child["transformation_request"]
    assert not production.load_state(child)["budget_granted"]       # bản sửa phải được cấp ngân sách lại
    assert production.list_item(cfg, conn, child, lambda j, p: p)["is_revision"]
    assert jobs.get_job(conn, job_id)["review_status"] == "CHANGES_REQUESTED"
    with pytest.raises(jobs.JobError):
        production.review(cfg, conn, job_id, "approve")


# ---------- web ----------
@needs_ffmpeg
def test_web_form_upload_start_and_pause(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    app = create_app(cfg, start_worker=False, token=TOKEN, allowed_hosts={"testserver"},
                     local_settings_path=tmp_path / "local_settings.json")
    clip = make_clip(tmp_path / "goc.mp4", seconds=2)
    with TestClient(app) as c:
        form = c.get("/api/production/form").json()
        assert form["defaults"]["credit_budget"] is None and any(p["id"] == "hands_30s" for p in form["profiles"])
        bad = c.post("/api/uploads", files={"file": ("x.txt", b"abc")}, headers={"X-App-Token": TOKEN})
        assert bad.status_code == 400
        with open(clip, "rb") as fh:
            up = c.post("/api/uploads", files={"file": ("goc.mp4", fh, "video/mp4")}, headers={"X-App-Token": TOKEN})
        assert up.status_code == 200, up.text
        body = {"source": {"kind": "file", "file_id": up.json()["file_id"]}, "request": "Bản ngắn",
                "profile_id": "hands_15s", "retries": 2, "target_seconds": 12, "tolerance_seconds": 0.5}
        started = post(c, "/api/production/start", body)
        assert started.status_code == 200, started.text
        job_id = started.json()["job_id"]
        assert post(c, "/api/production/start", body).status_code == 200      # job khác, không trùng khóa
        detail = c.get(f"/api/jobs/{job_id}").json()
        assert detail["job"]["status"] == "READY" and detail["production"]["budget_granted"] is False
        assert detail["production"]["retries"] == 2 and detail["source"]["kind"] == "file"
        assert [s["id"] for s in detail["production"]["stages"]][:3] == ["source", "analyze", "plan"]
        assert detail["production"]["duration"]["target_seconds"] == 12
        assert detail["production"]["duration"]["tolerance_seconds"] == 0.5
        items = c.get("/api/production/items").json()
        assert items["counts"]["all"] == 2 and {i["job_id"] for i in items["items"]} >= {job_id}
        assert c.get("/api/production/items?bucket=approved").json()["items"] == []
        assert c.get("/api/production/form").json()["last"]["profile_id"] == "hands_15s"   # nhớ lựa chọn
        paused = post(c, f"/api/jobs/{job_id}/pause").json()
        assert paused["state"] == "PAUSED"
        assert db.connect(cfg.db_path).execute(
            "SELECT COUNT(*) FROM tasks WHERE job_id=? AND status='QUEUED'", (job_id,)).fetchone()[0] == 0
        resumed = post(c, f"/api/jobs/{job_id}/resume")
        assert resumed.status_code == 200 and c.get(f"/api/jobs/{job_id}").json()["job"]["status"] == "READY"
        assert post(c, f"/api/jobs/{job_id}/review", {"decision": "approve"}).status_code == 400
        bad_src = post(c, "/api/production/start", {"source": {"kind": "file", "file_id": "../../x"}})
        assert bad_src.status_code == 400


def test_items_table_many_states_and_broken_row_does_not_hide_others(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    app = create_app(cfg, start_worker=False, token=TOKEN, allowed_hosts={"testserver"},
                     local_settings_path=tmp_path / "local_settings.json")
    with TestClient(app) as c:
        dbc = db.connect(cfg.db_path)
        ids = {}
        for key in ("ready", "review", "needs", "approved", "broken"):
            ids[key] = jobs.create_production_job(dbc, LIMITS, source={"kind": "link", "url": f"https://x.test/{key}"},
                                                  request="", profile=production.profile("hands_30s"), gen_config={},
                                                  custom=False, credit_budget=None, retries=1)
        dbc.execute("UPDATE jobs SET status='REVIEW' WHERE job_id=?", (ids["review"],))
        dbc.execute("UPDATE jobs SET status='NEEDS_USER', error_code='NEED_REFERENCE_DURATION' WHERE job_id=?",
                    (ids["needs"],))
        dbc.execute("UPDATE jobs SET status='APPROVED' WHERE job_id=?", (ids["approved"],))
        dbc.execute("UPDATE jobs SET production_json='{hỏng' WHERE job_id=?", (ids["broken"],))
        dbc.commit()
        data = c.get("/api/production/items").json()
        assert data["counts"]["all"] == 5 and {i["job_id"] for i in data["items"]} == set(ids.values())
        assert data["counts"]["review"] == 1 and data["counts"]["approved"] == 1
        assert data["counts"]["intervention"] >= 1
        by_id = {i["job_id"]: i for i in data["items"]}
        assert by_id[ids["ready"]]["bucket"] == "processing" and by_id[ids["ready"]]["reference_seconds"] is None
        assert by_id[ids["needs"]]["bucket"] == "intervention"
        assert "review" in by_id[ids["review"]]["actions"] or by_id[ids["review"]]["bucket"] == "review"
        for it in data["items"]:                                  # không có % hay giờ ước tính giả
            assert not any(k in it for k in ("percent", "eta", "progress_percent"))
        review_only = c.get("/api/production/items?bucket=review").json()["items"]
        assert [i["job_id"] for i in review_only] == [ids["review"]]


def test_unknown_reference_duration_halts_without_default_scenes(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id = jobs.create_production_job(conn, LIMITS, source={"kind": "link", "url": "https://x.test/v"},
                                        request="", profile=production.profile("hands_30s"), gen_config={},
                                        custom=False, credit_budget=None, retries=1)
    job = jobs.get_job(conn, job_id)
    state = production.load_state(job)
    with pytest.raises(production.Halt) as err:
        production._stage_plan(conn, job, state, tmp_path, {"probe": None}, quiet)
    assert err.value.code == "NEED_REFERENCE_DURATION"
    assert "duration_plan" not in production.load_state(jobs.get_job(conn, job_id))


def test_legacy_profile_id_still_resolves():
    assert production.profile("hands_15s")["id"] == "hands_30s"
    assert all("target_seconds" not in p["values"] for p in production.PROFILES)


def test_production_task_conflicts(tmp_path, conn):
    job_id = jobs.create_production_job(conn, LIMITS, source={"kind": "link", "url": "https://x.test/v"},
                                        request="", profile=production.profile("hands_15s"), gen_config={},
                                        custom=False, credit_budget=None, retries=1)
    taskqueue.enqueue(conn, "production_run", job_id=job_id)
    with pytest.raises(taskqueue.QueueError):
        taskqueue.enqueue(conn, "production_run", job_id=job_id)
    with pytest.raises(taskqueue.QueueError):
        taskqueue.enqueue(conn, "flow_check", job_id=job_id, scene_id="S01")


# ---------- hồ sơ có thêm góc mặt người tham chiếu ----------
def test_face_positions_and_prompts():
    assert production.face_positions(0) == set()
    assert production.face_positions(1) == {1}
    assert production.face_positions(4) == {1, 4}
    prof = production.profile("hands_face_ref")
    scene = {"prompt_en": "Hands rinse grapes.", "narration_vi": "Rửa nho"}
    face = production.build_prompt(scene, "white counter", prof, face=True)
    hands = production.build_prompt(scene, "white counter", prof, face=False)
    assert production.FACE_SHOT_RULE in face and "never show a face" not in face
    assert "never show a face" in hands and "reference image" not in hands
    for text in (face, hands):
        assert "no captions" in text and "no music" in text
    plain = production.build_prompt(scene, "white counter", production.profile("hands_30s"))
    assert "never show a face" in plain and "reference image" not in plain


@needs_ffmpeg
def test_face_profile_needs_consented_reference_then_attaches_only_face_scenes(tmp_path, conn):
    from app import scenes
    from app.flow import runner

    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path, profile_id="hands_face_ref")
    model = FakeModel()
    out = production.run(cfg, conn, job_id, log=quiet, hooks=hooks(model))
    assert out["status"] == "NEEDS_USER" and out["code"] == "REFERENCE_NEEDED", out
    state = production.load_state(jobs.get_job(conn, job_id))
    assert state["scene_ids"] == ["S01", "S02", "S03"] and state["face_scene_ids"] == ["S01", "S03"]
    assert production.FACE_SHOT_RULE in scenes.get_scene(conn, job_id, "S01")["prompt"]
    assert production.FACE_SHOT_RULE not in scenes.get_scene(conn, job_id, "S02")["prompt"]
    assert attempts.attempts_used(conn, job_id) == 0

    view = production.view(cfg, conn, jobs.get_job(conn, job_id), lambda j, p: p)
    ref = view["reference"]
    assert ref["required"] and ref["chosen"] is None and ref["frames"] and ref["face_scene_ids"] == ["S01", "S03"]
    assert [s["face"] for s in view["scene_states"]] == [True, False, True]

    with pytest.raises(jobs.JobError):
        production.choose_reference(cfg, conn, job_id, 0, consent=False)      # bắt buộc xác nhận quyền dùng ảnh
    with pytest.raises(jobs.JobError):
        production.choose_reference(cfg, conn, job_id, len(ref["frames"]), consent=True)
    source_frame = production.keyframes_of(runner.job_dir(cfg, job_id))[0]
    chosen = production.choose_reference(cfg, conn, job_id, 0, consent=True)
    assert chosen["file"] != source_frame and job_id in chosen["file"]
    assert (tmp_path / "data").exists() and __import__("pathlib").Path(chosen["file"]).is_file()
    assert __import__("pathlib").Path(source_frame).is_file()                  # khung gốc vẫn giữ

    no_ref = runner.config_hash(scenes.get_scene(conn, job_id, "S01"))
    jobs.set_status(conn, job_id, "READY")
    out = production.run(cfg, conn, job_id, log=quiet, hooks=hooks(model))   # không có trình duyệt
    assert out["status"] == "NEEDS_USER" and out["code"] == "GENERATE_BLOCKED", out
    s1, s2, s3 = (scenes.get_scene(conn, job_id, sid) for sid in ("S01", "S02", "S03"))
    assert s1["reference_image"] == chosen["file"] == s3["reference_image"] and s2["reference_image"] is None
    assert runner.config_hash(s1) != no_ref                                    # gắn ảnh là phải kiểm tra lại
    assert runner.config_hash(s2) == runner.config_hash({**s2, "reference_image": None})
    stages = {s["id"]: s["status"] for s in production.view(cfg, conn, jobs.get_job(conn, job_id),
                                                             lambda j, p: p)["stages"]}
    assert stages["references"] == "done"
    assert len(model.calls) == 2                                               # không gọi lại mô hình


@needs_ffmpeg
def test_reference_rejected_for_hands_only_profile(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path)
    production.run(cfg, conn, job_id, log=quiet, hooks=hooks())
    assert production.view(cfg, conn, jobs.get_job(conn, job_id), lambda j, p: p)["reference"] is None
    with pytest.raises(jobs.JobError):
        production.choose_reference(cfg, conn, job_id, 0, consent=True)


@needs_ffmpeg
def test_web_reference_endpoint_requires_consent(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    app = create_app(cfg, start_worker=False, token=TOKEN, allowed_hosts={"testserver"},
                     local_settings_path=tmp_path / "local_settings.json")
    with TestClient(app) as c:
        assert any(p["id"] == "hands_face_ref" for p in c.get("/api/production/form").json()["profiles"])
        job_id = file_job(db.connect(cfg.db_path), cfg, tmp_path, profile_id="hands_face_ref")
        production.run(cfg, db.connect(cfg.db_path), job_id, log=quiet, hooks=hooks())
        url = f"/api/jobs/{job_id}/reference"
        assert post(c, url, {"frame_index": 0, "consent": False}).status_code == 400
        assert post(c, url, {"frame_index": "0", "consent": True}).status_code == 422
        assert post(c, url, {"frame_index": 0, "consent": True}).status_code == 200
        ref = c.get(f"/api/jobs/{job_id}").json()["production"]["reference"]
        assert ref["chosen"]["frame_index"] == 0 and ref["chosen"]["url"]


# ---------- lời thoại do AI viết, Flow đọc ----------
def test_dialogue_prompts_hands_face_and_off():
    prof = production.profile("hands_face_ref")
    scene = {"prompt_en": "Hands rinse grapes.", "narration_vi": 'Rửa nho thật "sạch"\n nhé'}
    talk = {"mode": "ai", "voice": "female_south"}
    timing = {"use_seconds": 7.5, "gen_seconds": 8}
    hands = production.build_prompt(scene, "white counter", prof, timing, dialogue=talk)
    assert 'off-screen narrator, never shown on screen, says in Vietnamese' in hands
    assert '"Rửa nho thật sạch nhé"' in hands and "Southern Vietnamese" in hands
    assert "fully spoken before 7.5 seconds" in hands
    assert production.DIALOGUE_RULES in hands and "no speech" not in hands and "never show a face" in hands
    assert "no subtitles" in hands and "no music" in hands
    face = production.build_prompt(scene, "white counter", prof, face=True, dialogue=talk)
    assert production.FACE_BASE_RULE in face and "does not talk" not in face
    assert "The person looks at the camera and says in Vietnamese" in face and "before the clip ends" in face
    # tắt lời thoại / cảnh không có lời: đúng prompt cũ, không ai nói
    off = production.build_prompt(scene, "white counter", prof, face=True)
    assert off == production.build_prompt(scene, "white counter", prof, face=True, dialogue={"mode": "none"})
    assert production.FACE_SHOT_RULE in off and production.COMMON_RULES in off and "says" not in off
    silent = production.build_prompt(dict(scene, narration_vi="  "), "white counter", prof, dialogue=talk)
    assert production.COMMON_RULES in silent and "narrator" not in silent


def test_dialogue_request_and_script_instructions():
    assert production.dialogue_request({}) == {"mode": "none", "voice": production.DEFAULT_VOICE}   # job cũ
    assert production.dialogue_request({"dialogue_request": {"mode": "ai", "voice": "x"}})["voice"] == "female_north"
    ai = production._dialogue_block({"mode": "ai"}, production.profile("hands_30s"))
    assert "đọc thành tiếng" in ai and "ngoài khung hình" in ai and "không dấu ngoặc kép" in ai
    face = production._dialogue_block({"mode": "ai"}, production.profile("hands_face_ref"))
    assert "người trong ảnh tham chiếu nói" in face
    assert "chỉ lưu" in production._dialogue_block({"mode": "none"}, production.profile("hands_30s"))
    view = production.dialogue_view({"dialogue_request": {"mode": "ai", "voice": "male_north"}})
    assert view["voice_label"] == "Nam – giọng Bắc" and view["mode"] == "ai"
    assert production.dialogue_view({})["voice_label"] is None


@needs_ffmpeg
def test_web_dialogue_choice_is_stored_per_job(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    app = create_app(cfg, start_worker=False, token=TOKEN, allowed_hosts={"testserver"},
                     local_settings_path=tmp_path / "local_settings.json")
    clip = make_clip(tmp_path / "goc.mp4", seconds=2)
    with TestClient(app) as c:
        form = c.get("/api/production/form").json()
        assert [m["id"] for m in form["dialogue_modes"]] == ["ai", "none", "voiceover"]
        assert form["defaults"]["dialogue"] == "ai" and {v["id"] for v in form["voices"]} >= {"female_north"}
        with open(clip, "rb") as fh:
            up = c.post("/api/uploads", files={"file": ("goc.mp4", fh, "video/mp4")}, headers={"X-App-Token": TOKEN})
        src = {"kind": "file", "file_id": up.json()["file_id"]}
        bad = post(c, "/api/production/start", {"source": src, "voice": "robot"})
        assert bad.status_code == 422
        first = post(c, "/api/production/start", {"source": src, "voice": "male_south"}).json()["job_id"]
        second = post(c, "/api/production/start", {"source": src, "dialogue": "none"}).json()["job_id"]
        d1 = c.get(f"/api/jobs/{first}").json()["production"]["dialogue"]
        d2 = c.get(f"/api/jobs/{second}").json()["production"]["dialogue"]
        assert d1["mode"] == "ai" and d1["voice"] == "male_south" and d1["voice_label"] == "Nam – giọng Nam"
        assert d2["mode"] == "none" and d2["voice_label"] is None
        assert c.get("/api/production/form").json()["last"]["dialogue"] == "none"


@needs_ffmpeg
def test_ai_dialogue_goes_into_scene_prompts_face_and_hands(tmp_path, conn):
    from app import scenes

    class RecordingModel(FakeModel):
        def complete_json(self, system, user, *, timeout=600):
            self.users = getattr(self, "users", []) + [user]
            return super().complete_json(system, user, timeout=timeout)

    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path, profile_id="hands_face_ref")
    production.set_dialogue_request(conn, job_id, mode="ai", voice="female_north")
    with pytest.raises(ValueError):
        production.set_dialogue_request(conn, job_id, mode="ai", voice="robot")
    model = RecordingModel()
    out = production.run(cfg, conn, job_id, log=quiet, hooks=hooks(model))
    assert out["code"] == "REFERENCE_NEEDED", out
    assert "đọc thành tiếng" in model.users[-1]                                 # lời dặn viết kịch bản
    s1, s2, s3 = (scenes.get_scene(conn, job_id, sid)["prompt"] for sid in ("S01", "S02", "S03"))
    assert 'The person looks at the camera and says in Vietnamese' in s1 and '"Rửa sạch nho"' in s1
    assert "does not talk" not in s1 and production.DIALOGUE_RULES in s1
    assert 'off-screen narrator' in s2 and '"Ép và rót ra ly"' in s2 and "never show a face" in s2
    assert "no speech" not in s2 and "Northern Vietnamese" in s2
    view = production.view(cfg, conn, jobs.get_job(conn, job_id), lambda j, p: p)
    assert view["dialogue"]["mode"] == "ai" and view["dialogue"]["voice_label"] == "Nữ – giọng Bắc"
    assert attempts.attempts_used(conn, job_id) == 0
