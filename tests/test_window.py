"""Chế độ chạy ngầm cửa sổ Flow.

Phần có trình duyệt mở Chrome CÓ GIAO DIỆN ở ngoài màn hình và chạy trên TRANG GIẢ LẬP (mock),
không phải Google Flow thật.
"""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from app import db
from app.flow import runner, window
from app.flow.browser import first_page, flow_context

from .conftest import make_config, needs_ffmpeg
from .test_flow_mock import clicks, mock_server, needs_chrome, quiet  # noqa: F401 (fixture dùng chung)
from .test_web import TOKEN, build, post

needs_desktop = pytest.mark.skipif(os.name != "nt", reason="cần màn hình Windows để mở Chrome có giao diện")


@pytest.fixture(autouse=True)
def reset_window_state():
    window.closed()
    yield
    window.closed()


def test_mode_defaults_to_hidden_and_is_saved(conn):
    assert window.get_mode(conn) == "hidden"
    window.set_mode(conn, "visible")
    assert window.get_mode(conn) == "visible"
    with pytest.raises(ValueError):
        window.set_mode(conn, "headless")
    db.set_state(conn, window.STATE_KEY, "lạ")
    assert window.get_mode(conn) == "hidden"


def test_hidden_args_do_not_disguise_automation():
    args = window.launch_args(True)
    assert any(a.startswith("--window-position=-") for a in args)
    joined = " ".join(args).lower()
    for banned in ("user-agent", "automationcontrolled", "headless", "disable-blink-features"):
        assert banned not in joined
    assert window.launch_args(False) == []


def test_request_needs_running_window():
    assert window.request("show")["ok"] is False
    window.opened(hidden=True)
    assert window.request("show") == {"ok": True}
    assert window.status()["pending"] == "show"
    window.apply_pending(None)          # không có trang: bỏ yêu cầu, không lỗi
    assert window.status()["pending"] is None


def test_web_window_mode_and_status(tmp_path):
    cfg, app = build(tmp_path)
    with TestClient(app) as client:
        status = client.get("/api/status").json()["flow_window"]
        assert status["mode"] == "hidden" and status["active"] is False
        assert post(client, "/api/flow/window-mode", {"mode": "visible"}).json()["mode"] == "visible"
        assert client.get("/api/status").json()["flow_window"]["mode"] == "visible"
        assert post(client, "/api/flow/window-mode", {"mode": "headless"}).status_code == 422
        assert post(client, "/api/flow/window", {"action": "show"}).json()["ok"] is False


def _bounds(page):
    cdp = page.context.new_cdp_session(page)
    try:
        return cdp.send("Browser.getWindowForTarget")["bounds"]
    finally:
        cdp.detach()


@needs_desktop
@needs_chrome
@needs_ffmpeg
def test_hidden_window_runs_mock_sync_offscreen_and_can_be_shown(tmp_path, mock_server, conn):  # noqa: F811
    cfg = make_config(tmp_path / "data", url=f"{mock_server}?mode=normal")
    with flow_context(tmp_path / "profile", "chrome", hidden=True) as context:
        page = first_page(context)
        assert window.status() == {"active": True, "visible": False, "pending": None, "error": None}
        b = _bounds(page)
        assert b["left"] + b["width"] < 0 and b["top"] + b["height"] < 0   # nằm ngoài màn hình

        # Tự động hóa chạy bình thường trong cửa sổ ẩn; yêu cầu "hiện" được áp dụng trong vòng chờ của driver.
        window.request("show")
        out = runner.sync_options(cfg, conn, page, log=quiet)
        assert out["ok"], out
        assert page.evaluate("document.visibilityState") == "visible"
        assert window.status()["visible"] is True and _bounds(page)["left"] >= 0
        assert clicks(page) == 0

        window.request("hide")
        window.apply_pending(page)
        assert window.status()["visible"] is False and _bounds(page)["left"] < 0
    assert window.status()["active"] is False
    assert conn.execute("SELECT COUNT(*) FROM generation_attempts").fetchone()[0] == 0
