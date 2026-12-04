"""Cửa sổ Flow bị đóng / anh bấm Tạm dừng khi đang chờ Flow tạo clip.

Không mở trình duyệt thật, không dùng trang giả lập Flow: hàm theo dõi được thay bằng hàm giả ném đúng loại lỗi.
"""
from __future__ import annotations

from contextlib import contextmanager

import pytest

from app import attempts, db, jobs, taskqueue
from app.flow import runner
from app.flow.driver import FlowDriver
from app.flow.errors import MonitorPaused

from .conftest import LIMITS, make_config

SETTINGS = {"model": "Omni 1.2 Flash", "duration_seconds": 4}


class TargetClosedError(Exception):
    """Cùng tên với lỗi của Playwright khi trang/cửa sổ đã đóng."""


@contextmanager
def fake_browser(cfg):
    yield object()


@pytest.fixture
def setup(tmp_path):
    cfg = make_config(tmp_path / "data")
    cfg.data_dir.mkdir(parents=True)
    conn = db.connect(cfg.db_path)
    job_id = jobs.create_flow_test_job(conn, LIMITS)

    def attempt(status="GENERATING", scene="scene_01"):
        aid = attempts.prepare(conn, job_id, scene, "prompt", SETTINGS, credits=4, credit_source="read_from_ui",
                               flow_project_url="https://labs.google/fx/tools/flow/project/p1")
        for step in ("SUBMITTING", "SUBMITTED", "GENERATING"):
            attempts.transition(conn, aid, step)
            if step == status:
                break
        return aid

    yield cfg, conn, job_id, attempt
    conn.close()


def run_resume(cfg, conn, job_id, aid, monkeypatch, exc, during=None):
    def fake_resume(cfg_, conn_, page, attempt_id, log=print):
        jobs.start_running(conn_, job_id, "tiếp tục lần tạo")
        if during:
            during()
        raise exc

    monkeypatch.setattr(runner, "flow_resume", fake_resume)
    task = taskqueue.enqueue(conn, "flow_resume", job_id=job_id, scene_id="scene_01", attempt_id=aid)
    worker = taskqueue.Worker(cfg, browser_factory=fake_browser)
    assert worker.run_once(conn)
    return conn.execute("SELECT status FROM tasks WHERE task_id=?", (task,)).fetchone()[0]


def queued_resumes(conn):
    return conn.execute("SELECT COUNT(*) FROM tasks WHERE kind='flow_resume' AND status='QUEUED'").fetchone()[0]


CLOSED = TargetClosedError("Page.wait_for_timeout: Target page, context or browser has been closed")


def test_window_closed_while_waiting_stops_only_that_job(setup, monkeypatch):
    cfg, conn, job_id, attempt = setup
    aid = attempt()
    assert run_resume(cfg, conn, job_id, aid, monkeypatch, CLOSED) == "FAILED"
    job = jobs.get_job(conn, job_id)
    assert job["status"] == "NEEDS_USER" and job["error_code"] == "BROWSER_CLOSED"
    assert "không gửi lại" in job["error_message"]
    assert attempts.get_attempt(conn, aid)["status"] == "GENERATING"     # lần tạo đã gửi vẫn giữ
    assert not taskqueue.is_paused(conn)                                 # không khoá cả hàng đợi
    assert queued_resumes(conn) == 0                                     # không tự mở lại cửa sổ


def test_window_closed_after_pause_marks_job_paused(setup, monkeypatch):
    cfg, conn, job_id, attempt = setup
    aid = attempt()
    conn.execute("UPDATE jobs SET pause_requested=1 WHERE job_id=?", (job_id,))
    run_resume(cfg, conn, job_id, aid, monkeypatch, CLOSED)
    assert jobs.get_job(conn, job_id)["status"] == "PAUSED"
    assert not taskqueue.is_paused(conn)


def test_window_closed_during_submit_still_pauses_queue(setup, monkeypatch):
    cfg, conn, job_id, attempt = setup
    aid = attempt()
    sending = []                                            # cảnh khác đang ở đúng lúc bấm gửi
    run_resume(cfg, conn, job_id, aid, monkeypatch, CLOSED,
               during=lambda: sending.append(attempt("SUBMITTING", scene="scene_02")))
    assert attempts.get_attempt(conn, sending[0])["status"] == "UNKNOWN"
    assert taskqueue.is_paused(conn) and "đang gửi" in taskqueue.pause_reason(conn)


def test_other_crash_keeps_old_safety_pause(setup, monkeypatch):
    cfg, conn, job_id, attempt = setup
    aid = attempt()
    run_resume(cfg, conn, job_id, aid, monkeypatch, RuntimeError("bất ngờ"))
    assert taskqueue.is_paused(conn) and "lỗi giữa chừng" in taskqueue.pause_reason(conn)


def test_pause_while_waiting_pauses_job_without_resubmit(setup, monkeypatch):
    cfg, conn, job_id, attempt = setup
    aid = attempt()
    assert run_resume(cfg, conn, job_id, aid, monkeypatch, MonitorPaused()) == "DONE"
    job = jobs.get_job(conn, job_id)
    assert job["status"] == "PAUSED" and "không gửi lại" in job["current_step"]
    assert attempts.get_attempt(conn, aid)["status"] == "GENERATING"
    assert not taskqueue.is_paused(conn)


def test_monitor_stops_when_pause_requested(setup):
    cfg, conn, job_id, attempt = setup
    aid = attempt()
    driver = FlowDriver(None, None, conn, {"generation_timeout_seconds": 60}, log=lambda *a: None)
    driver._guard = lambda: None
    driver._baseline = lambda raw: None
    driver._tile = lambda ref: pytest.fail("không được xem ô kết quả sau khi đã tạm dừng")
    conn.execute("UPDATE jobs SET pause_requested=1 WHERE job_id=?", (job_id,))
    with pytest.raises(MonitorPaused):
        driver.monitor(aid, "ref1")
    assert attempts.get_attempt(conn, aid)["status"] == "GENERATING"


def test_ready_tile_recognised_in_english_and_vietnamese_ui():
    import json
    from pathlib import Path
    css = json.loads(Path("config/flow_selectors.json").read_text(encoding="utf-8"))["tile_ready"][0]["css"]
    assert "img[alt='Generated video thumbnail']" in css and "img[alt='Hình thu nhỏ của video đã tạo']" in css
