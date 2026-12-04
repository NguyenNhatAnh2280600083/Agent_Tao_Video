"""Kiểm thử nút "Tạo lại cảnh lệch giọng": điều kiện, xác nhận credit, giới hạn, giữ bản cũ và (trên Flow giả lập)
chạy trọn: tạo lại đúng cảnh lệch, so giọng lại, dựng lại. Không dùng Flow thật, không tốn credit thật."""
from __future__ import annotations

from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app import attempts, db, jobs, production
from app.flow import runner
from app.flow.browser import first_page, flow_context
from app.web import create_app

from .conftest import make_clip, make_config, needs_ffmpeg
from .test_flow_mock import mock_server, needs_chrome, quiet  # noqa: F401 (fixture dùng chung)
from .test_production import FakeModel, file_job, hooks
from .test_web import TOKEN, post


def vclip(sid, file, status, score):
    return {"scene_id": sid, "file": str(file), "status": status, "score": score}


def review_job(cfg, conn, tmp_path, flagged=("S02",), credits=4, verdict="mixed"):
    """Công việc ở bước chờ duyệt: 3 cảnh đều có clip đạt (mỗi cảnh 1 lần tạo, 4 credit), kết quả so giọng gắn
    `flagged` là 'Giọng khác', video cuối đã có."""
    job_id = file_job(conn, cfg, tmp_path)
    production.run(cfg, conn, job_id, log=quiet, hooks=hooks(FakeModel()))      # tới bước tạo cảnh rồi dừng (không có Chrome)
    production.grant(conn, job_id, credit_budget=12, retries=0)
    state = production.load_state(jobs.get_job(conn, job_id))
    folder = runner.job_dir(cfg, job_id)
    clips = []
    for sid in state["scene_ids"]:
        path = make_clip(tmp_path / f"{sid}.mp4", seconds=4)
        att = attempts.prepare(conn, job_id, sid, "p", {}, credits=credits, credit_source="read_from_page")
        conn.execute("UPDATE generation_attempts SET status='VERIFIED', output_file=? WHERE generation_attempt_id=?",
                     (str(path), att))
        clips.append(vclip(sid, path, "different" if sid in flagged else "same", 0.31 if sid in flagged else 0.8))
    state["voice_check"] = {"verdict": verdict, "message": "Lệch giọng.", "clips": clips,
                            "different": list(flagged)}
    production.save_state(conn, job_id, state)
    (folder / "final").mkdir(parents=True, exist_ok=True)
    (folder / "final" / "final.mp4").write_bytes(b"final-cu")
    conn.execute("UPDATE jobs SET status='REVIEW', final_video_path=? WHERE job_id=?",
                 (str(folder / "final" / "final.mp4"), job_id))
    return job_id, folder


@needs_ffmpeg
def test_plan_lists_flagged_scenes_with_credit_estimate(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id, _ = review_job(cfg, conn, tmp_path)
    plan = production.voice_redo_plan(conn, job_id)
    assert plan["available"] and [r["scene_id"] for r in plan["scenes"]] == ["S02"]
    assert plan["estimated_credits"] == 4 and plan["credits_used"] == 12 and plan["budget"] == 12
    assert plan["new_budget"] == 16 and plan["scenes"][0]["index"] == 2
    view = production.view(cfg, conn, jobs.get_job(conn, job_id), lambda j, p: p)
    assert view["voice_redo"]["available"] and view["voice_redo_last"] is None


@needs_ffmpeg
@pytest.mark.parametrize("case", ["consistent", "stale", "not_review", "unknown_scene", "no_voice"])
def test_plan_refuses_when_conditions_are_not_met(tmp_path, conn, case):
    cfg = make_config(tmp_path / "data")
    job_id, _ = review_job(cfg, conn, tmp_path, flagged=() if case == "consistent" else ("S02",),
                           verdict="consistent" if case == "consistent" else "mixed")
    only = None
    if case == "stale":
        conn.execute("UPDATE generation_attempts SET output_file=output_file||'.moved' WHERE scene_id='S02'")
    elif case == "not_review":
        conn.execute("UPDATE jobs SET status='RUNNING' WHERE job_id=?", (job_id,))
    elif case == "unknown_scene":
        only = ["S01"]                                     # S01 khớp giọng: không được tạo lại
    elif case == "no_voice":
        state = production.load_state(jobs.get_job(conn, job_id))
        state.pop("voice_check")
        production.save_state(conn, job_id, state)
    plan = production.voice_redo_plan(conn, job_id, only)
    assert not plan["available"] and plan["reason"]
    with pytest.raises(jobs.JobError):
        production.voice_redo(cfg, conn, job_id, only=only, confirm_credits=999)
    assert attempts.attempts_used(conn, job_id) == 3                       # không đụng tới lần tạo nào
    assert not any(a["status"] == "REJECTED" for a in conn.execute("SELECT status FROM generation_attempts"))


@needs_ffmpeg
def test_redo_needs_confirmation_of_at_least_the_estimate(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id, folder = review_job(cfg, conn, tmp_path)
    for bad in (None, 0, 3):
        with pytest.raises(jobs.JobError, match="xác nhận"):
            production.voice_redo(cfg, conn, job_id, confirm_credits=bad)
    job = jobs.get_job(conn, job_id)
    assert job["status"] == "REVIEW" and job["credit_budget"] == 12
    assert attempts.verified_attempt(conn, job_id, "S02") is not None
    assert not (folder / "final" / "previous").exists()


@needs_ffmpeg
def test_redo_rejects_only_flagged_clip_raises_limits_and_keeps_old_files(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id, folder = review_job(cfg, conn, tmp_path)
    old_file = tmp_path / "S02.mp4"
    out = production.voice_redo(cfg, conn, job_id, only=["S02"], confirm_credits=5)
    assert out["scenes"] == ["S02"] and out["budget"] == 12 + 5
    job = jobs.get_job(conn, job_id)
    assert job["status"] == "READY" and job["credit_budget"] == 17 and not job["pause_requested"]
    assert job["max_attempts_per_scene"] == 2 and job["max_attempts_per_job"] >= 4        # 3 đã dùng + 1 lần tạo lại
    assert attempts.verified_attempt(conn, job_id, "S02") is None
    assert attempts.verified_attempt(conn, job_id, "S01") and attempts.verified_attempt(conn, job_id, "S03")
    assert old_file.is_file()                                                   # clip cũ không bị xóa
    assert [p.read_bytes() for p in (folder / "final" / "previous").glob("*.mp4")] == [b"final-cu"]
    assert (folder / "final" / "final.mp4").is_file()
    state = production.load_state(job)
    assert state["budget_granted"] and state["voice_redo"]["scenes"] == ["S02"]
    assert state["voice_redo"]["confirmed_credits"] == 5 and state["voice_redo"]["estimated_credits"] == 4
    assert conn.execute("SELECT COUNT(*) FROM events WHERE job_id=? AND kind='voice_redo'", (job_id,)).fetchone()[0] == 1
    # Cảnh S02 được phép tạo thêm đúng 1 lần (trong ngân sách), các cảnh khác không bị mở thêm credit ngoài trần.
    again = attempts.prepare(conn, job_id, "S02", "p", {}, credits=4, credit_source="read_from_page")
    assert attempts.get_attempt(conn, again)["status"] == "PREPARED"
    conn.execute("UPDATE generation_attempts SET status='QC_FAILED' WHERE generation_attempt_id=?", (again,))
    with pytest.raises(attempts.AttemptError) as err:                           # chỉ thêm đúng 1 lần tạo cho cảnh
        attempts.prepare(conn, job_id, "S02", "p", {}, credits=4, credit_source="read_from_page")
    assert err.value.code == "SCENE_ATTEMPT_LIMIT"


@needs_ffmpeg
def test_redo_refuses_when_scene_hit_retry_ceiling(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id, _ = review_job(cfg, conn, tmp_path)
    for n in range(5):                                         # S02 đã tạo 6 lần: hết giới hạn thử lại tối đa
        conn.execute("INSERT INTO generation_attempts(generation_attempt_id, job_id, scene_id, prompt_hash, prompt_text, "
                     "settings_json, status, estimated_credits, credit_source, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (f"old{n}", job_id, "S02", "h", "p", "{}", "REJECTED", 4, "read_from_page", "2020", "2020"))
    with pytest.raises(jobs.JobError, match="giới hạn"):
        production.voice_redo(cfg, conn, job_id, confirm_credits=50)
    assert jobs.get_job(conn, job_id)["status"] == "REVIEW"


@needs_ffmpeg
def test_web_endpoint_requires_confirmation_then_queues_run(tmp_path):
    cfg = make_config(tmp_path / "data")
    app = create_app(cfg, start_worker=False, token=TOKEN, allowed_hosts={"testserver"},
                     local_settings_path=tmp_path / "local_settings.json")
    with TestClient(app) as c:
        dbc = db.connect(cfg.db_path)
        job_id, _ = review_job(cfg, dbc, tmp_path)
        dbc.commit()
        detail = c.get(f"/api/jobs/{job_id}").json()["production"]
        assert detail["voice_redo"]["available"] and detail["voice_redo"]["estimated_credits"] == 4
        assert post(c, f"/api/jobs/{job_id}/voice-redo", {}).status_code == 422                 # thiếu xác nhận
        low = post(c, f"/api/jobs/{job_id}/voice-redo", {"confirm_credits": 2})
        assert low.status_code == 400 and "xác nhận" in low.text
        assert c.get(f"/api/jobs/{job_id}").json()["job"]["status"] == "REVIEW"
        ok = post(c, f"/api/jobs/{job_id}/voice-redo", {"confirm_credits": 4, "scenes": ["S02"]})
        assert ok.status_code == 200, ok.text
        assert ok.json()["scenes"] == ["S02"] and ok.json()["task_id"]
        assert c.get(f"/api/jobs/{job_id}").json()["job"]["status"] == "READY"
        queued = db.connect(cfg.db_path).execute(
            "SELECT COUNT(*) FROM tasks WHERE job_id=? AND kind='production_run' AND status='QUEUED'", (job_id,)).fetchone()[0]
        assert queued == 1
        again = post(c, f"/api/jobs/{job_id}/voice-redo", {"confirm_credits": 4})
        assert again.status_code == 400                                                         # không còn ở bước chờ duyệt


@needs_chrome
@needs_ffmpeg
def test_end_to_end_on_mock_flow_regenerates_only_flagged_scene_then_rechecks(tmp_path, conn, mock_server, monkeypatch):  # noqa: F811
    @contextmanager
    def headless():
        with flow_context(tmp_path / "profile", "chrome", headless=True) as context:
            yield first_page(context)

    cfg = make_config(tmp_path / "data", url=f"{mock_server}?mode=normal")
    job_id = file_job(conn, cfg, tmp_path)
    model = FakeModel()
    assert production.run(cfg, conn, job_id, log=quiet, browser=headless, hooks=hooks(model))["code"] == "NEED_CREDIT_BUDGET"
    production.grant(conn, job_id, credit_budget=12, retries=0)
    jobs.set_status(conn, job_id, "READY")
    assert production.run(cfg, conn, job_id, log=quiet, browser=headless, hooks=hooks(model))["status"] == "REVIEW"
    first = {sid: attempts.verified_attempt(conn, job_id, sid)["generation_attempt_id"] for sid in ("S01", "S02", "S03")}

    # Giả lập kết quả so giọng: lần 1 S02 lệch; sau khi tạo lại thì khớp.
    calls = []

    def fake_stage(cfg_, conn_, job, state, folder, log, embedder=None):
        files = production.voice_files(conn_, job["job_id"], state["scene_ids"])
        different = ["S02"] if not calls else []
        calls.append(different)
        state["voice_check"] = {"verdict": "mixed" if different else "consistent", "message": "x", "different": different,
                                "clips": [vclip(s, f, "different" if s in different else "same", 0.3) for s, f in files.items()]}
        production.save_state(conn_, job["job_id"], state)
        return state["voice_check"]

    monkeypatch.setattr(production, "_voice_stage", fake_stage)
    production.reassemble(cfg, conn, job_id, log=quiet)                  # ghi kết quả "lệch giọng" vào trạng thái
    plan = production.voice_redo_plan(conn, job_id)
    assert plan["available"] and plan["estimated_credits"] == 4
    production.voice_redo(cfg, conn, job_id, confirm_credits=plan["estimated_credits"])
    out = production.run(cfg, conn, job_id, log=quiet, browser=headless, hooks=hooks(model))
    assert out["status"] == "REVIEW", out
    now_ids = {sid: attempts.verified_attempt(conn, job_id, sid)["generation_attempt_id"] for sid in first}
    assert now_ids["S01"] == first["S01"] and now_ids["S03"] == first["S03"] and now_ids["S02"] != first["S02"]
    assert attempts.attempts_used(conn, job_id) == 4 and attempts.credits_committed(conn, job_id) == 16
    state = production.load_state(jobs.get_job(conn, job_id))
    assert state["voice_check"]["verdict"] == "consistent" and calls == [["S02"], []]
    assert not production.voice_redo_plan(conn, job_id)["available"]
    assert list((runner.job_dir(cfg, job_id) / "final" / "previous").glob("*.mp4"))
