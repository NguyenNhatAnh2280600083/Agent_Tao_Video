"""Đăng nhập bằng Chrome thường: không chạy Chrome thật, dùng tiến trình giả."""
from __future__ import annotations

import json

from app.flow import browser

from .conftest import make_config


class FakeProc:
    def __init__(self, polls_before_exit=2):
        self.left = polls_before_exit
        self.terminated = False

    def poll(self):
        if self.terminated:
            return 1
        self.left -= 1
        return None if self.left >= 0 else 0

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


def status(cfg):
    return json.loads((cfg.data_dir / "flow_inspect" / "session_status.json").read_text(encoding="utf-8"))["state"]


def test_plain_login_waits_for_window_then_verifies(tmp_path, monkeypatch):
    monkeypatch.setattr(browser.time, "sleep", lambda s: None)
    cfg = make_config(tmp_path / "data")
    seen = []
    state = browser.run_plain_login(cfg, None, log=seen.append, launcher=lambda: FakeProc(),
                                    verifier=lambda cfg, sel, log: "LOGGED_IN")
    assert state == "LOGGED_IN" and status(cfg) == "LOGGED_IN"
    assert any("Chrome THƯỜNG" in line for line in seen)


def test_plain_login_stop_closes_window_without_verifying(tmp_path, monkeypatch):
    monkeypatch.setattr(browser.time, "sleep", lambda s: None)
    cfg = make_config(tmp_path / "data")
    proc = FakeProc(polls_before_exit=10_000)

    def verifier(*a, **k):
        raise AssertionError("không được kiểm tra khi đã dừng")

    state = browser.run_plain_login(cfg, None, log=lambda *_: None, launcher=lambda: proc,
                                    stop=lambda: True, verifier=verifier)
    assert state == "NEEDS_LOGIN" and proc.terminated


def test_plain_login_refuses_profile_in_use(tmp_path, monkeypatch):
    cfg = make_config(tmp_path / "data")
    monkeypatch.setattr(browser, "profile_in_use", lambda p: True)

    def launcher():
        raise AssertionError("không được mở Chrome khi profile đang dùng")

    assert browser.run_plain_login(cfg, None, log=lambda *_: None, launcher=launcher) == "PROFILE_IN_USE"
    assert status(cfg) == "PROFILE_IN_USE"
