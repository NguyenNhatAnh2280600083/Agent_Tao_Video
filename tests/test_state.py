"""Trạng thái công việc, sổ lần tạo, giới hạn, khôi phục sau gián đoạn, khóa điều khiển."""
from __future__ import annotations

import json

import pytest

from app import attempts, jobs, sheets
from app.lock import LockBusy, controller_lock

from .conftest import LIMITS

SETTINGS = {"model": "Omni 1.2 Flash", "duration_seconds": 4}


def seed_source(conn, *rows):
    header = "STT,Nhóm,Tên công thức,Kênh TikTok,Link video TikTok\n"
    sheets.store(conn, sheets.parse_csv(header + "\n".join(rows) + "\n"))


def new_attempt(conn, job_id, scene="scene_01", credits=4):
    return attempts.prepare(conn, job_id, scene, "prompt", SETTINGS, credits=credits, credit_source="read_from_ui")


# ---------- công việc ----------
def test_one_source_can_have_many_jobs(conn):
    seed_source(conn, "34,Sinh tố,Sinh tố dâu chuối sữa,@leelee,https://www.tiktok.com/@l/video/77")
    a = jobs.create_job_from_source(conn, LIMITS, "34", "giữ công thức, đổi hook")
    b = jobs.create_job_from_source(conn, LIMITS, "34", "đổi chủ đề")
    assert a != b
    job = jobs.get_job(conn, a)
    assert (job["status"], job["source_platform_video_id"], job["recipe_name"]) == ("DRAFT", "77", "Sinh tố dâu chuối sữa")


def test_job_creation_errors(conn):
    seed_source(conn, "1,A,X,@a,https://x/video/1", "1,A,Y,@a,https://x/video/2", "2,A,Z,@a,")
    with pytest.raises(jobs.JobError, match="lặp"):
        jobs.create_job_from_source(conn, LIMITS, "1")
    with pytest.raises(jobs.JobError, match="không có link"):
        jobs.create_job_from_source(conn, LIMITS, "2")
    with pytest.raises(jobs.JobError, match="sheet-sync"):
        jobs.create_job_from_source(conn, LIMITS, "99")


def test_job_transitions(conn):
    job_id = jobs.create_flow_test_job(conn, LIMITS)
    with pytest.raises(jobs.JobError):
        jobs.set_status(conn, job_id, "COMPLETED")          # DRAFT không nhảy thẳng tới COMPLETED
    jobs.start_running(conn, job_id, "bước 1")
    jobs.set_status(conn, job_id, "NEEDS_USER", error_code="CAPTCHA")
    jobs.start_running(conn, job_id, "bước 2")
    jobs.set_status(conn, job_id, "COMPLETED")
    with pytest.raises(jobs.JobError):
        jobs.set_status(conn, job_id, "RUNNING")            # đã xong thì không chạy lại
    kinds = [r["to_status"] for r in conn.execute("SELECT to_status FROM events WHERE kind='job_status'")]
    assert kinds == ["READY", "RUNNING", "NEEDS_USER", "RUNNING", "COMPLETED"]


def test_interrupted_running_job_needs_user(conn):
    job_id = jobs.create_flow_test_job(conn, LIMITS)
    jobs.start_running(conn, job_id, "đang chạy")
    assert jobs.recover_running_jobs(conn) == [job_id]
    job = jobs.get_job(conn, job_id)
    assert (job["status"], job["error_code"]) == ("NEEDS_USER", "INTERRUPTED")


# ---------- lần tạo ----------
def test_only_one_open_attempt_per_scene(conn):
    job_id = jobs.create_flow_test_job(conn, LIMITS)
    new_attempt(conn, job_id)
    with pytest.raises(attempts.AttemptError) as err:
        new_attempt(conn, job_id)
    assert err.value.code == "ATTEMPT_ALREADY_OPEN"
    new_attempt(conn, job_id, scene="scene_02")             # cảnh khác vẫn được


def test_unique_index_blocks_duplicates_even_without_app_check(conn):
    job_id = jobs.create_flow_test_job(conn, LIMITS)
    new_attempt(conn, job_id)
    row = dict(conn.execute("SELECT * FROM generation_attempts").fetchone())
    row["generation_attempt_id"] = "att_manual"
    cols = ",".join(row)
    with pytest.raises(Exception, match="UNIQUE"):
        conn.execute(f"INSERT INTO generation_attempts({cols}) VALUES ({','.join('?' * len(row))})",
                     tuple(row.values()))


def test_scene_attempt_limit_counts_unknown_and_failed(conn):
    job_id = jobs.create_flow_test_job(conn, LIMITS)
    first = new_attempt(conn, job_id)
    attempts.transition(conn, first, "SUBMITTING")
    attempts.transition(conn, first, "UNKNOWN")
    attempts.resolve_unknown(conn, first, "failed")
    second = new_attempt(conn, job_id)
    attempts.transition(conn, second, "SUBMITTING")
    attempts.transition(conn, second, "SUBMITTED")
    attempts.transition(conn, second, "FAILED_REMOTE")
    with pytest.raises(attempts.AttemptError) as err:
        new_attempt(conn, job_id)
    assert err.value.code == "SCENE_ATTEMPT_LIMIT"


def test_aborted_before_submit_does_not_use_limits(conn):
    job_id = jobs.create_flow_test_job(conn, LIMITS)
    for _ in range(4):
        attempt = new_attempt(conn, job_id)
        attempts.transition(conn, attempt, "ABORTED_BEFORE_SUBMIT")
    assert attempts.attempts_used(conn, job_id) == 0
    assert attempts.credits_committed(conn, job_id) == 0


def test_job_attempt_limit(conn):
    job_id = jobs.create_flow_test_job(conn, LIMITS)
    for i in range(LIMITS["max_attempts_per_job"]):
        a = new_attempt(conn, job_id, scene=f"s{i}", credits=1)
        attempts.transition(conn, a, "SUBMITTING")
        attempts.transition(conn, a, "SUBMITTED")
    with pytest.raises(attempts.AttemptError) as err:
        new_attempt(conn, job_id, scene="other", credits=1)
    assert err.value.code == "JOB_ATTEMPT_LIMIT"


def test_credit_budget_includes_unknown_attempts(conn):
    job_id = jobs.create_flow_test_job(conn, LIMITS)   # ngân sách 20
    a = new_attempt(conn, job_id, credits=15)
    attempts.transition(conn, a, "SUBMITTING")
    attempts.transition(conn, a, "UNKNOWN")             # chưa rõ: vẫn tính là có thể đã tiêu
    assert attempts.credits_committed(conn, job_id) == 15
    with pytest.raises(attempts.AttemptError) as err:
        new_attempt(conn, job_id, scene="scene_02", credits=6)
    assert err.value.code == "CREDIT_BUDGET"


def test_unknown_cost_is_refused(conn):
    job_id = jobs.create_flow_test_job(conn, LIMITS)
    with pytest.raises(attempts.AttemptError) as err:
        attempts.prepare(conn, job_id, "s", "p", {}, credits=None, credit_source="read_from_ui")
    assert err.value.code == "CREDIT_UNKNOWN"


def test_illegal_attempt_transitions(conn):
    job_id = jobs.create_flow_test_job(conn, LIMITS)
    a = new_attempt(conn, job_id)
    with pytest.raises(attempts.AttemptError):
        attempts.transition(conn, a, "SUBMITTED")           # phải qua SUBMITTING
    attempts.transition(conn, a, "SUBMITTING")
    with pytest.raises(attempts.AttemptError):
        attempts.transition(conn, a, "ABORTED_BEFORE_SUBMIT")  # đã có thể bấm rồi thì không được coi là chưa gửi


def test_recovery_after_crash(conn):
    job_id = jobs.create_flow_test_job(conn, LIMITS)
    before_click = new_attempt(conn, job_id, scene="a")
    during_click = new_attempt(conn, job_id, scene="b")
    attempts.transition(conn, during_click, "SUBMITTING", baseline_refs_json=json.dumps(["old"]))
    changed = dict(attempts.recover_interrupted(conn))
    assert changed == {before_click: "ABORTED_BEFORE_SUBMIT", during_click: "UNKNOWN"}
    # Không thể tạo lần mới cho cảnh b khi lần cũ còn chưa rõ kết quả.
    with pytest.raises(attempts.AttemptError) as err:
        new_attempt(conn, job_id, scene="b")
    assert err.value.code == "ATTEMPT_ALREADY_OPEN"
    new_attempt(conn, job_id, scene="a")                    # cảnh a chưa bấm nên được làm lại


def test_resolve_unknown_only_from_unknown(conn):
    job_id = jobs.create_flow_test_job(conn, LIMITS)
    a = new_attempt(conn, job_id)
    with pytest.raises(attempts.AttemptError):
        attempts.resolve_unknown(conn, a, "submitted")
    attempts.transition(conn, a, "SUBMITTING")
    attempts.transition(conn, a, "UNKNOWN")
    attempts.resolve_unknown(conn, a, "not-submitted")
    assert attempts.get_attempt(conn, a)["status"] == "ABORTED_BEFORE_SUBMIT"


def test_update_fields_keeps_status(conn):
    job_id = jobs.create_flow_test_job(conn, LIMITS)
    a = new_attempt(conn, job_id)
    attempts.update_fields(conn, a, flow_result_ref="t9")
    row = attempts.get_attempt(conn, a)
    assert (row["status"], row["flow_result_ref"]) == ("PREPARED", "t9")
    with pytest.raises(ValueError):
        attempts.update_fields(conn, a, status="VERIFIED")


# ---------- khóa ----------
def test_controller_lock_is_exclusive(tmp_path):
    with controller_lock(tmp_path):
        with pytest.raises(LockBusy):
            with controller_lock(tmp_path):
                pass
    with controller_lock(tmp_path):   # đã nhả khóa
        pass
