"""Kiểm thử "Sửa cảnh này": AI chỉnh prompt một cảnh (xem trước), rồi chỉ cảnh đó được tạo lại trên Flow sau khi xác nhận
credit; các cảnh khác giữ nguyên clip. Không dùng Flow thật, không tốn credit thật."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import attempts, db, jobs, production, scene_revise, scenes
from app.web import create_app

from .conftest import make_config, needs_ffmpeg
from .test_voice_redo import review_job
from .test_web import TOKEN, post


class Reviser:
    def __init__(self, result):
        self.result, self.calls = result, []

    def status(self):
        return {"configured": True, "provider": "fake", "name": "Mô hình giả", "model": "fake-1",
                "sends_to": "không đâu", "message": ""}

    def complete_json(self, system, user, *, timeout=600):
        self.calls.append((system, user))
        return self.result


# ---------- scene_revise (không cần ffmpeg) ----------

def test_revise_returns_prompt_and_changes():
    model = Reviser({"prompt": "Close-up of hands rinsing grapes, warm light.", "changes": ["Cận cảnh", " ", "Ánh sáng ấm"]})
    out = scene_revise.revise(model, "Hands rinse grapes.", "cận cảnh hơn, ánh sáng ấm")
    assert out["prompt"].startswith("Close-up") and out["changes"] == ["Cận cảnh", "Ánh sáng ấm"] and out["changed"]
    assert "Hands rinse grapes." in model.calls[0][1] and "cận cảnh hơn" in model.calls[0][1]


@pytest.mark.parametrize("instruction,prompt,result", [
    ("", "p", {"prompt": "x"}), ("   ", "p", {"prompt": "x"}), ("x" * 1001, "p", {"prompt": "x"}),
    ("sửa", "", {"prompt": "x"}), ("sửa", "p", {}), ("sửa", "p", {"prompt": "  "}),
    ("sửa", "p", {"prompt": "y" * (scene_revise.MAX_PROMPT + 1)})])
def test_revise_refuses_bad_input_or_output(instruction, prompt, result):
    with pytest.raises(scene_revise.ReviseError):
        scene_revise.revise(Reviser(result), prompt, instruction)


def test_revise_flags_when_nothing_changed():
    out = scene_revise.revise(Reviser({"prompt": "same"}), "same", "đổi gì đó")
    assert out["changed"] is False and out["changes"] == []


# ---------- kế hoạch và tạo lại ----------

@needs_ffmpeg
def test_plan_available_for_each_scene_in_review_with_cost(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id, _ = review_job(cfg, conn, tmp_path, flagged=())
    plan = production.scene_redo_plan(conn, job_id, "S02")
    assert plan["available"] and plan["credits"] == 4 and plan["index"] == 2 and plan["new_budget"] == 16
    assert plan["prompt"] == scenes.get_scene(conn, job_id, "S02")["prompt"]
    view = production.view(cfg, conn, jobs.get_job(conn, job_id), lambda j, p: p)
    assert [s["redo"]["available"] for s in view["scene_states"]] == [True, True, True]
    assert view["scene_redo_last"] is None


@needs_ffmpeg
@pytest.mark.parametrize("case", ["not_review", "unknown_scene", "no_clip", "open_attempt", "manual_job"])
def test_plan_refuses_when_conditions_are_not_met(tmp_path, conn, case):
    cfg = make_config(tmp_path / "data")
    job_id, _ = review_job(cfg, conn, tmp_path, flagged=())
    sid = "S02"
    if case == "not_review":
        conn.execute("UPDATE jobs SET status='RUNNING' WHERE job_id=?", (job_id,))
    elif case == "unknown_scene":
        sid = "S99"
    elif case == "no_clip":
        conn.execute("UPDATE generation_attempts SET status='REJECTED' WHERE scene_id='S02'")
    elif case == "open_attempt":
        conn.execute("INSERT INTO generation_attempts(generation_attempt_id, job_id, scene_id, prompt_hash, prompt_text, "
                     "settings_json, status, estimated_credits, credit_source, created_at, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     ("open1", job_id, "S02", "h", "p", "{}", "SUBMITTED", 4, "read_from_page", "2030", "2030"))
    elif case == "manual_job":
        conn.execute("UPDATE jobs SET auto=0 WHERE job_id=?", (job_id,))
    plan = production.scene_redo_plan(conn, job_id, sid)
    assert not plan["available"] and plan["reason"]
    with pytest.raises(jobs.JobError):
        production.scene_redo(cfg, conn, job_id, sid, prompt="new", confirm_credits=99)


@needs_ffmpeg
def test_redo_needs_prompt_and_credit_confirmation_and_changes_nothing_on_refusal(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id, folder = review_job(cfg, conn, tmp_path, flagged=())
    before = scenes.get_scene(conn, job_id, "S02")["prompt"]
    for kwargs, match in (({"prompt": "  ", "confirm_credits": 9}, "trống"),
                          ({"prompt": "y" * (scene_revise.MAX_PROMPT + 1), "confirm_credits": 9}, "quá dài"),
                          ({"prompt": "new", "confirm_credits": None}, "xác nhận"),
                          ({"prompt": "new", "confirm_credits": 3}, "xác nhận")):
        with pytest.raises(jobs.JobError, match=match):
            production.scene_redo(cfg, conn, job_id, "S02", **kwargs)
    job = jobs.get_job(conn, job_id)
    assert job["status"] == "REVIEW" and job["credit_budget"] == 12
    assert scenes.get_scene(conn, job_id, "S02")["prompt"] == before
    assert attempts.verified_attempt(conn, job_id, "S02") is not None
    assert not (folder / "final" / "previous").exists()


@needs_ffmpeg
def test_redo_changes_only_that_scene_and_keeps_old_files(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id, folder = review_job(cfg, conn, tmp_path, flagged=())
    other = scenes.get_scene(conn, job_id, "S01")["prompt"]
    out = production.scene_redo(cfg, conn, job_id, "S02", prompt="  Close-up shot.  ", instruction="cận cảnh",
                                confirm_credits=5)
    assert out["scene_id"] == "S02" and out["budget"] == 12 + 5 and out["estimated_credits"] == 4
    job = jobs.get_job(conn, job_id)
    assert job["status"] == "READY" and job["credit_budget"] == 17 and not job["pause_requested"]
    assert scenes.get_scene(conn, job_id, "S02")["prompt"] == "Close-up shot."
    assert scenes.get_scene(conn, job_id, "S01")["prompt"] == other
    assert (folder / "prompts" / "S02.txt").read_text(encoding="utf-8") == "Close-up shot."
    assert attempts.verified_attempt(conn, job_id, "S02") is None            # chỉ cảnh này bị bỏ clip
    assert attempts.verified_attempt(conn, job_id, "S01") and attempts.verified_attempt(conn, job_id, "S03")
    assert (tmp_path / "S02.mp4").is_file()                                   # clip cũ không bị xóa
    assert [p.read_bytes() for p in (folder / "final" / "previous").glob("*.mp4")] == [b"final-cu"]
    state = production.load_state(job)
    last = state["scene_redo"]
    assert last["scene_id"] == "S02" and last["new_prompt"] == "Close-up shot." and last["instruction"] == "cận cảnh"
    assert last["old_prompt"] and last["confirmed_credits"] == 5 and state["scene_redo_history"] == [last]
    assert conn.execute("SELECT COUNT(*) FROM events WHERE job_id=? AND kind='scene_redo'", (job_id,)).fetchone()[0] == 1
    again = attempts.prepare(conn, job_id, "S02", "p", {}, credits=4, credit_source="read_from_page")   # thêm đúng 1 lần tạo
    assert attempts.get_attempt(conn, again)["status"] == "PREPARED"


@needs_ffmpeg
def test_revise_scene_previews_without_saving(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id, _ = review_job(cfg, conn, tmp_path, flagged=())
    before = scenes.get_scene(conn, job_id, "S02")["prompt"]
    model = Reviser({"prompt": "Wide shot of a kitchen.", "changes": ["Góc rộng"]})
    out = production.revise_scene(cfg, conn, job_id, "S02", "quay góc rộng", model)
    assert out["prompt"] == "Wide shot of a kitchen." and before in model.calls[0][1]
    assert scenes.get_scene(conn, job_id, "S02")["prompt"] == before
    assert jobs.get_job(conn, job_id)["status"] == "REVIEW"
    with pytest.raises(jobs.JobError, match="ghi rõ"):
        production.revise_scene(cfg, conn, job_id, "S02", " ", model)
    conn.execute("UPDATE jobs SET status='RUNNING' WHERE job_id=?", (job_id,))
    with pytest.raises(jobs.JobError):
        production.revise_scene(cfg, conn, job_id, "S02", "quay góc rộng", model)


# ---------- API ----------

@needs_ffmpeg
def test_web_endpoints_revise_then_redo_queues_one_run(tmp_path, monkeypatch):
    import app.web as web
    cfg = make_config(tmp_path / "data")
    app = create_app(cfg, start_worker=False, token=TOKEN, allowed_hosts={"testserver"},
                     local_settings_path=tmp_path / "local_settings.json")
    model = Reviser({"prompt": "Close-up.", "changes": ["Cận cảnh"]})
    monkeypatch.setattr(web, "get_script_model", lambda cfg_, conn_: model)
    with TestClient(app) as c:
        dbc = db.connect(cfg.db_path)
        job_id, _ = review_job(cfg, dbc, tmp_path, flagged=())
        dbc.commit()
        detail = c.get(f"/api/jobs/{job_id}").json()["production"]
        assert all(s["redo"]["available"] for s in detail["scene_states"])
        base = f"/api/jobs/{job_id}/scenes/S02"
        assert post(c, f"{base}/revise", {}).status_code == 422
        rev = post(c, f"{base}/revise", {"instruction": "cận cảnh"})
        assert rev.status_code == 200 and rev.json()["prompt"] == "Close-up." and rev.json()["changed"]
        assert post(c, f"{base}/redo", {"prompt": "Close-up."}).status_code == 422             # thiếu xác nhận
        assert post(c, f"{base}/redo", {"prompt": "Close-up.", "confirm_credits": "4"}).status_code == 422
        low = post(c, f"{base}/redo", {"prompt": "Close-up.", "confirm_credits": 2})
        assert low.status_code == 400 and "xác nhận" in low.text
        assert c.get(f"/api/jobs/{job_id}").json()["job"]["status"] == "REVIEW"
        ok = post(c, f"{base}/redo", {"prompt": "Close-up.", "instruction": "cận cảnh", "confirm_credits": 4})
        assert ok.status_code == 200, ok.text
        assert ok.json()["scene_id"] == "S02" and ok.json()["task_id"]
        assert c.get(f"/api/jobs/{job_id}").json()["job"]["status"] == "READY"
        queued = db.connect(cfg.db_path).execute(
            "SELECT COUNT(*) FROM tasks WHERE job_id=? AND kind='production_run' AND status='QUEUED'", (job_id,)).fetchone()[0]
        assert queued == 1
        assert post(c, f"{base}/redo", {"prompt": "x", "confirm_credits": 4}).status_code == 400   # không còn chờ duyệt
        assert post(c, f"{base}/revise", {"instruction": "x"}).status_code == 400
