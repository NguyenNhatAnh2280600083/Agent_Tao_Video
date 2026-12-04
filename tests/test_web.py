"""Kiểm thử web app local. Phần tạo clip chạy trên TRANG GIẢ LẬP (mock), không phải Google Flow thật."""
from __future__ import annotations

from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from app import db, taskqueue
from app.flow.browser import first_page, flow_context
from app.web import create_app

from .conftest import make_config, needs_ffmpeg
from .test_flow_mock import mock_server, needs_chrome  # noqa: F401 (fixture dùng chung)

TOKEN = "test-token"


def build(tmp_path, url="http://127.0.0.1:1/index.html", worker=None):
    cfg = make_config(tmp_path / "data", url=url)
    app = create_app(cfg, worker=worker, start_worker=False, token=TOKEN, allowed_hosts={"testserver"},
                     local_settings_path=tmp_path / "local_settings.json")
    return cfg, app


@pytest.fixture
def client(tmp_path):
    cfg, app = build(tmp_path)
    with TestClient(app) as c:
        c.cfg = cfg
        yield c


def post(client, path, body=None, **kw):
    return client.post(path, json=body, headers={"X-App-Token": TOKEN}, **kw)


# ---------- bảo vệ ----------
def test_foreign_host_is_rejected(client):
    assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 421


def test_post_needs_token_and_same_origin(client):
    assert client.post("/api/queue/pause", json={}).status_code == 403
    assert client.post("/api/queue/pause", json={}, headers={"X-App-Token": "sai"}).status_code == 403
    bad_origin = {"X-App-Token": TOKEN, "Origin": "http://evil.example"}
    assert client.post("/api/queue/pause", json={}, headers=bad_origin).status_code == 403
    assert post(client, "/api/queue/pause", {}).status_code == 200


def test_cross_site_requests_blocked_except_opening_home(client):
    assert client.get("/api/status", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    home = client.get("/", headers={"sec-fetch-site": "cross-site", "sec-fetch-mode": "navigate"})
    assert home.status_code == 200


def test_index_has_token_and_strict_headers(client):
    res = client.get("/")
    assert TOKEN in res.text and "__APP_TOKEN__" not in res.text
    assert "frame-ancestors 'none'" in res.headers["content-security-policy"]
    assert res.headers["x-frame-options"] == "DENY"
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404


def test_static_files_revalidate(client):
    assert client.get("/static/app.js").headers["cache-control"] == "no-cache"


def test_login_mode_is_validated_and_queued(client):
    assert post(client, "/api/flow/login", {"mode": "lach-chan"}).status_code == 422
    task_id = post(client, "/api/flow/login", {"timeout_minutes": 10}).json()["task_id"]
    task = client.get(f"/api/tasks/{task_id}").json()
    assert task["params"] == {"timeout_minutes": 10, "mode": "plain"}


def test_status_reports_data_flows_and_no_script_model(client, monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:1")   # máy test có thể đang chạy Ollama thật
    s = client.get("/api/status").json()
    assert s["connector"]["configured"] is False
    assert any(f["service"] == "Google Flow" for f in s["data_flows"])
    assert s["login"]["state"] == "CHƯA MỞ"


# ---------- file ----------
def test_file_paths_cannot_escape_job_folder(client):
    job = post(client, "/api/jobs/flow-test").json()["job_id"]
    (client.cfg.data_dir / "secret.txt").write_text("x", encoding="utf-8")
    assert client.get(f"/files/{job}/..%2F..%2Fsecret.txt").status_code == 404
    assert client.get("/files/..%2F/secret.txt").status_code in (404, 400)
    assert client.get("/exports/..%2Fapp.db").status_code == 404


def test_prompt_file_files_list_and_zip(client):
    job = post(client, "/api/jobs/flow-test").json()["job_id"]
    files = client.get(f"/api/jobs/{job}/files").json()["files"]
    assert any(f["path"] == "prompts/scene_01.txt" for f in files)
    z = post(client, f"/api/jobs/{job}/zip").json()
    res = client.get(z["url"])
    assert res.status_code == 200 and res.content[:2] == b"PK"


def test_data_dir_check_and_save_does_not_move_data(client, tmp_path):
    assert post(client, "/api/settings/data-dir/check", {"path": "tuong-doi"}).json()["ok"] is False
    target = tmp_path / "moi"
    out = post(client, "/api/settings/data-dir", {"path": str(target)}).json()
    assert out["ok"] and "KHÔNG" in out["note"]
    s = client.get("/api/settings").json()
    assert s["restart_needed"] and s["data_dir_running"] == str(client.cfg.data_dir)


# ---------- cảnh / tạo ----------
def test_scene_validation_is_strict(client):
    job = post(client, "/api/jobs/flow-test").json()["job_id"]
    body = {"scene_id": "scene_02", "prompt": "x", "model": "M", "resolution": "360p", "duration_seconds": "4",
            "aspect_ratio": "9:16"}
    assert post(client, f"/api/jobs/{job}/scenes", body).status_code == 422
    body["duration_seconds"] = 4
    body["scene_id"] = "../bad"
    assert post(client, f"/api/jobs/{job}/scenes", body).status_code == 422
    body["scene_id"] = "scene_02"
    assert post(client, f"/api/jobs/{job}/scenes", body).status_code == 200
    assert (client.cfg.data_dir / "jobs" / job / "prompts" / "scene_02.txt").is_file()


def test_generate_refused_without_check_or_confirmation(client):
    job = post(client, "/api/jobs/flow-test").json()["job_id"]
    body = {"allow_credits": 4, "approved_check_id": "chk_000000000000", "confirm": True}
    res = post(client, f"/api/jobs/{job}/scenes/scene_01/generate", body)
    assert res.status_code == 400 and "kiểm tra" in res.json()["detail"]
    body["confirm"] = False
    assert post(client, f"/api/jobs/{job}/scenes/scene_01/generate", body).status_code == 400
    body["allow_credits"] = "4"
    assert post(client, f"/api/jobs/{job}/scenes/scene_01/generate", body).status_code == 422
    assert client.get("/api/tasks").json()["tasks"] == []


def test_duplicate_check_task_rejected(client):
    job = post(client, "/api/jobs/flow-test").json()["job_id"]
    assert post(client, f"/api/jobs/{job}/scenes/scene_01/check").status_code == 200
    assert post(client, f"/api/jobs/{job}/scenes/scene_01/check").status_code == 400


def test_startup_pauses_queue_after_crash(tmp_path):
    cfg = make_config(tmp_path / "data")
    cfg.data_dir.mkdir(parents=True)
    conn = db.connect(cfg.db_path)
    task = taskqueue.enqueue(conn, "flow_login", params={"timeout_minutes": 5})
    conn.execute("UPDATE tasks SET status='RUNNING' WHERE task_id=?", (task,))
    conn.close()
    _, app = build(tmp_path)
    with TestClient(app) as c:
        s = c.get("/api/status").json()
        assert s["queue"]["paused"] and task in s["recovery"]["interrupted_tasks"]
        assert c.get(f"/api/tasks/{task}").json()["status"] == "INTERRUPTED"


@needs_ffmpeg
def test_import_clip_through_web(client, sample_clip):
    job = post(client, "/api/jobs/flow-test").json()["job_id"]
    url = f"/api/jobs/{job}/scenes/scene_01/import?filename=good.mp4&credits=0"
    res = client.post(url, content=sample_clip.read_bytes(), headers={"X-App-Token": TOKEN})
    assert res.status_code == 200, res.text
    assert res.json()["report"]["passed_automatic_checks"]
    detail = client.get(f"/api/jobs/{job}").json()
    assert detail["scenes"][0]["verified_attempt"]["status"] == "VERIFIED"
    again = client.post(url, content=sample_clip.read_bytes(), headers={"X-App-Token": TOKEN})
    assert again.status_code == 400
    assert not list((client.cfg.data_dir / "tmp_uploads").iterdir())
    bad = client.post(f"/api/jobs/{job}/scenes/scene_01/import?filename=x.exe", content=b"MZ",
                      headers={"X-App-Token": TOKEN})
    assert bad.status_code == 400


# ---------- đầu cuối trên trang giả lập ----------
@needs_chrome
@needs_ffmpeg
def test_web_check_then_generate_on_mock_flow(tmp_path, mock_server):  # noqa: F811
    @contextmanager
    def headless(cfg):
        with flow_context(tmp_path / "profile", "chrome", headless=True) as context:
            yield first_page(context)

    cfg = make_config(tmp_path / "data", url=f"{mock_server}?mode=normal")
    worker = taskqueue.Worker(cfg, browser_factory=headless)
    app = create_app(cfg, worker=worker, start_worker=False, token=TOKEN, allowed_hosts={"testserver"},
                     local_settings_path=tmp_path / "local_settings.json")
    with TestClient(app) as c:
        conn = db.connect(cfg.db_path)
        try:
            job = post(c, "/api/jobs/flow-test").json()["job_id"]
            assert post(c, f"/api/jobs/{job}/scenes/scene_01/check").status_code == 200
            assert worker.run_once(conn)
            scene = c.get(f"/api/jobs/{job}").json()["scenes"][0]
            check = scene["check"]
            assert check["credit_cost"] == 4 and scene["can_generate"], scene
            assert conn.execute("SELECT COUNT(*) FROM generation_attempts").fetchone()[0] == 0

            url = f"/api/jobs/{job}/scenes/scene_01/generate"
            over = post(c, url, {"allow_credits": 3, "approved_check_id": check["check_id"], "confirm": True})
            assert over.status_code == 400
            ok = post(c, url, {"allow_credits": 4, "approved_check_id": check["check_id"], "confirm": True})
            assert ok.status_code == 200, ok.text
            assert post(c, url, {"allow_credits": 4, "approved_check_id": check["check_id"],
                                 "confirm": True}).status_code == 400   # không xếp trùng
            assert worker.run_once(conn)
            task = c.get(f"/api/tasks/{ok.json()['task_id']}").json()
            assert task["status"] == "DONE", task
            scene = c.get(f"/api/jobs/{job}").json()["scenes"][0]
            verified = scene["verified_attempt"]
            assert verified["status"] == "VERIFIED" and verified["qc"]["passed_automatic_checks"]
            assert c.get(verified["output_url"]).status_code == 200
            # Lần kiểm tra đã dùng -> không thể tạo tiếp nếu không kiểm tra lại.
            again = post(c, url, {"allow_credits": 4, "approved_check_id": check["check_id"], "confirm": True})
            assert again.status_code == 400
        finally:
            conn.close()
