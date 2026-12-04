"""Lịch tự động tạo video.

Không mở trình duyệt, không gọi Flow, không tốn credit: hàm tạo công việc là hàm giả (trừ bài thử qua web,
bài đó tạo công việc thật trong CSDL tạm nhưng không chạy hàng đợi).
"""
from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import db, jobs, production, schedule, taskqueue

from .conftest import LIMITS
from .test_proof_delete import app_client
from .test_web import TOKEN, post

MON_0700 = datetime(2026, 11, 30, 7, 0)      # thứ Hai


def add_rows(conn, rows):
    for i, (stt, cat, url, dup) in enumerate(rows, start=2):
        conn.execute("INSERT INTO source_videos(row_number, stt, category, recipe_name, channel, video_url, "
                     "duplicate_of_row, synced_at) VALUES (?,?,?,?,?,?,?,?)",
                     (i, stt, cat, f"Món {stt}", "kênh", url, dup, "2026-11-30T00:00:00"))


ROWS = [("1", "Nước", "https://t/1", None), ("2", "Bánh", "https://t/2", None), ("3", "Nước", None, None),
        ("4", "Nước", "https://t/4", 2), ("5", "Nước", "https://t/5", None), ("6", "Bánh", "https://t/6", None)]


def base(**kw):
    return {"enabled": True, "times": ["08:00"], "weekdays": list(range(7)), "per_run": 1,
            "source_mode": "sheet_next", "sync_sheet": False, **kw}


class FakeCreate:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def __call__(self, source, settings, budget):
        if source["stt"] in self.fail:
            raise jobs.JobError("hỏng")
        self.calls.append((source["stt"], budget))
        return {"job_id": f"job_{source['stt']}"}


# ---------- kiểm tra cài đặt ----------
def test_settings_validation_and_credit_consent(conn):
    with pytest.raises(schedule.ScheduleError):
        schedule.normalize(base(times=["25:00"]))
    with pytest.raises(schedule.ScheduleError):
        schedule.normalize(base(weekdays=[]))
    with pytest.raises(schedule.ScheduleError):
        schedule.normalize(base(source_mode="stt_list", stt_list=""))
    with pytest.raises(schedule.ScheduleError):
        schedule.normalize(base(per_run=9))
    assert schedule.normalize(base(times=["8:05", "20:00", "08:05"]))["times"] == ["08:05", "20:00"]
    assert schedule.normalize(base(source_mode="stt_list", stt_list="5, 2\n5"))["stt_list"] == ["5", "2"]

    budget = base(credit_mode="budget", credit_per_video=10, daily_credit_cap=30)
    with pytest.raises(schedule.ScheduleError, match="xác nhận"):          # chưa tích cho phép tiêu credit
        schedule.save(conn, budget, now=MON_0700)
    with pytest.raises(schedule.ScheduleError):
        schedule.save(conn, dict(budget, daily_credit_cap=5, confirm_credit=True), now=MON_0700)
    saved = schedule.save(conn, dict(budget, confirm_credit=True), now=MON_0700)
    assert saved["credit_confirmed_at"]
    again = schedule.save(conn, budget, now=MON_0700)                       # cùng mức: giữ xác nhận cũ
    assert again["credit_confirmed_at"] == saved["credit_confirmed_at"]
    with pytest.raises(schedule.ScheduleError, match="xác nhận"):          # đổi mức: phải xác nhận lại
        schedule.save(conn, dict(budget, credit_per_video=20), now=MON_0700)
    assert schedule.get(conn)["credit_per_video"] == 10


# ---------- giờ chạy ----------
def test_tick_runs_once_at_time_and_records_missed(conn):
    add_rows(conn, ROWS)
    schedule.save(conn, base(times=["08:00", "12:00"]), now=MON_0700)
    fake = FakeCreate()
    assert schedule.tick(conn, fake, now=datetime(2026, 11, 30, 7, 59)) is None
    entry = schedule.tick(conn, fake, now=datetime(2026, 11, 30, 8, 0, 20))
    assert entry["status"] == "created" and fake.calls == [("1", None)]
    assert schedule.tick(conn, fake, now=datetime(2026, 11, 30, 8, 5)) is None     # không chạy lặp
    missed = schedule.tick(conn, fake, now=datetime(2026, 11, 30, 13, 0))          # 12:00 lỡ quá 30 phút
    assert missed["status"] == "missed" and len(fake.calls) == 1
    assert schedule.next_run(schedule.get(conn), datetime(2026, 11, 30, 13, 0)) == datetime(2026, 12, 1, 8, 0)


def test_saving_does_not_fire_past_slot_and_weekdays_respected(conn):
    add_rows(conn, ROWS)
    schedule.save(conn, base(weekdays=[1]), now=datetime(2026, 11, 30, 8, 10))     # chỉ thứ Ba
    fake = FakeCreate()
    assert schedule.tick(conn, fake, now=datetime(2026, 11, 30, 8, 11)) is None
    assert schedule.next_run(schedule.get(conn), datetime(2026, 11, 30, 8, 11)) == datetime(2026, 12, 1, 8, 0)
    schedule.save(conn, base(enabled=False), now=MON_0700)
    assert schedule.tick(conn, fake, now=datetime(2026, 11, 30, 8, 1)) is None and not fake.calls


# ---------- chọn nguồn ----------
def test_pick_sources_skips_done_duplicate_and_missing_links(conn):
    add_rows(conn, ROWS)
    settings = schedule.normalize(base(per_run=5))
    assert [r["stt"] for r in schedule.pick_sources(conn, settings, 5)] == ["1", "2", "5", "6"]
    jobs.create_production_job(conn, LIMITS,
                               source={"kind": "sheet", "stt": "1"}, request="", profile=production.profile(production.DEFAULT_PROFILE),
                               gen_config={}, custom=False, credit_budget=None, retries=1)
    assert [r["stt"] for r in schedule.pick_sources(conn, settings, 5)] == ["2", "5", "6"]
    cat = schedule.normalize(base(category="Bánh"))
    assert [r["stt"] for r in schedule.pick_sources(conn, cat, 5)] == ["2", "6"]
    lst = schedule.normalize(base(source_mode="stt_list", stt_list="6, 3, 1, 9, 5"))
    assert [r["stt"] for r in schedule.pick_sources(conn, lst, 5)] == ["6", "5"]


# ---------- credit + điều kiện bỏ qua ----------
def test_daily_credit_cap_limits_jobs(conn):
    add_rows(conn, ROWS)
    schedule.save(conn, base(per_run=5, credit_mode="budget", credit_per_video=10, daily_credit_cap=25,
                             confirm_credit=True), now=MON_0700)
    fake = FakeCreate()
    first = schedule.run(conn, fake, now=datetime(2026, 11, 30, 9, 0), trigger="manual")
    assert first["status"] == "created" and fake.calls == [("1", 10), ("2", 10)]
    assert schedule.credits_granted_on(conn, datetime(2026, 11, 30).date()) == 20
    second = schedule.run(conn, fake, now=datetime(2026, 11, 30, 10, 0), trigger="manual")
    assert second["status"] == "skipped" and "trần" in second["note"] and len(fake.calls) == 2
    # ngày mới: tính lại từ 0 (nguồn 1, 2 vẫn chưa có công việc thật trong CSDL nên được chọn lại ở bài giả này)
    third = schedule.run(conn, fake, now=datetime(2026, 12, 1, 9, 0), trigger="manual")
    assert third["status"] == "created" and len(fake.calls) == 4


def test_skips_when_paused_busy_or_no_source(conn):
    add_rows(conn, ROWS)
    schedule.save(conn, base(), now=MON_0700)
    fake = FakeCreate()
    taskqueue.set_paused(conn, True, "thử")
    assert "tạm dừng" in schedule.run(conn, fake, now=MON_0700)["note"]
    taskqueue.set_paused(conn, False)
    job = jobs.create_production_job(conn, LIMITS, source={"kind": "sheet", "stt": "1"}, request="",
                                     profile=production.profile(production.DEFAULT_PROFILE), gen_config={}, custom=False,
                                     credit_budget=None, retries=1)
    taskqueue.enqueue(conn, "production_run", job_id=job)
    assert "đang chạy" in schedule.run(conn, fake, now=MON_0700)["note"] and not fake.calls
    conn.execute("UPDATE tasks SET status='DONE'")
    schedule.save(conn, base(source_mode="stt_list", stt_list="1, 3"), now=MON_0700)
    assert "Hết video nguồn" in schedule.run(conn, fake, now=MON_0700)["note"]


def test_one_failure_does_not_stop_others_and_sync_error_is_noted(conn):
    add_rows(conn, ROWS)
    schedule.save(conn, base(per_run=3, sync_sheet=True), now=MON_0700)
    fake = FakeCreate(fail={"2"})

    def bad_sync():
        raise OSError("mất mạng")

    entry = schedule.run(conn, fake, now=MON_0700, sync_fn=bad_sync)
    assert entry["status"] == "partial" and [c[0] for c in fake.calls] == ["1", "5"]
    assert entry["errors"][0]["stt"] == "2" and "Không đồng bộ được Sheet" in entry["note"]
    assert schedule.history(conn)[0] == entry


# ---------- qua web: tạo công việc thật (không chạy hàng đợi, không tốn credit) ----------
def test_web_schedule_save_and_run_now_creates_prepare_only_jobs(tmp_path):
    cfg, app = app_client(tmp_path)
    with TestClient(app) as c:
        conn = db.connect(cfg.db_path)
        add_rows(conn, ROWS)
        production.remember_form(conn, {"profile_id": "hands_30s", "request": "Bản ngắn gọn", "retries": 2,
                                        "dialogue": "none"})
        assert c.get("/api/schedule", headers={"X-App-Token": TOKEN}).json()["settings"]["enabled"] is False
        bad = post(c, "/api/schedule", base(credit_mode="budget", credit_per_video=5, daily_credit_cap=10))
        assert bad.status_code == 400
        ok = post(c, "/api/schedule", base(per_run=2, request="Làm lại kiểu mới"))
        assert ok.status_code == 200, ok.text
        assert ok.json()["preview"][0]["stt"] == "1" and ok.json()["next_run"]

        out = post(c, "/api/schedule/run-now")
        assert out.status_code == 200, out.text
        entry = out.json()["entry"]
        assert entry["status"] == "created" and [j["stt"] for j in entry["jobs"]] == ["1", "2"]
        for j in entry["jobs"]:
            row = jobs.get_job(conn, j["job_id"])
            assert row["status"] == "READY" and row["credit_budget"] == 0          # chưa cấp credit
            assert row["transformation_request"] == "Làm lại kiểu mới"
            assert row["production_profile_id"] == "hands_30s"
        assert conn.execute("SELECT COUNT(*) FROM tasks WHERE kind='production_run' AND status='QUEUED'"
                            ).fetchone()[0] == 2
        assert production.form_last(conn)["request"] == "Bản ngắn gọn"           # không ghi đè biểu mẫu của anh
        again = post(c, "/api/schedule/run-now").json()["entry"]                   # việc trước còn chờ: bỏ qua
        assert again["status"] == "skipped"
        conn.close()


def test_web_schedule_face_profile_needs_consent(tmp_path):
    from .test_proof_delete import png_bytes, upload
    cfg, app = app_client(tmp_path)
    with TestClient(app) as c:
        fid = upload(c, "/api/uploads/image", "mat.png", png_bytes(), "image/png").json()["file_id"]
        no = post(c, "/api/schedule", base(profile_id="hands_face_ref",
                                            reference_image={"file_id": fid, "consent": False}))
        assert no.status_code == 400
        wrong = post(c, "/api/schedule", base(profile_id="hands_30s", reference_image={"file_id": fid,
                                                                                         "consent": True}))
        assert wrong.status_code == 400
        ok = post(c, "/api/schedule", base(profile_id="hands_face_ref",
                                            reference_image={"file_id": fid, "consent": True}))
        assert ok.status_code == 200, ok.text
        assert ok.json()["settings"]["reference_image"]["name"] == "mat.png"
