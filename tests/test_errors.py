"""Lời báo lỗi thân thiện: không bảo người dùng chạy lệnh nội bộ."""
from __future__ import annotations

import pytest

from app.flow.errors import TITLES, USER_ACTIONS, FlowPause, friendly

CLI_NAMES = ["flow-login", "flow-session", "flow-capture", "--assume-cost", "attempt-resolve", "flow-resume",
             "import-clip", "chay.ps1", "python "]

NEW_CODES = ["NEED_SOURCE_VIDEO", "SCRIPT_MODEL_UNAVAILABLE", "SCRIPT_MODEL_FAILED", "BUDGET_EXCEEDED",
             "RETRIES_EXHAUSTED", "ASSEMBLE_FAILED", "FINAL_QC_FAILED", "INTERRUPTED", "QC_FAILED",
             "PAUSED_BY_USER", "NEED_CREDIT_BUDGET"]


@pytest.mark.parametrize("code", sorted(USER_ACTIONS))
def test_no_cli_commands_in_user_actions(code):
    text = USER_ACTIONS[code]
    assert text.strip()
    for name in CLI_NAMES:
        assert name not in text, f"{code} nhắc lệnh nội bộ {name!r}"


def test_every_code_has_title_and_new_codes_exist():
    for code in NEW_CODES:
        assert code in USER_ACTIONS
    assert set(TITLES) == set(USER_ACTIONS)
    assert all(t.strip() for t in TITLES.values())


def test_safety_statements_kept():
    assert "không giải CAPTCHA" in USER_ACTIONS["CAPTCHA"]
    assert "không mua credit" in USER_ACTIONS["NO_CREDITS"]
    assert "không tự gửi lại" in USER_ACTIONS["SUBMIT_UNKNOWN"]
    assert "không gửi lại" in USER_ACTIONS["GENERATION_TIMEOUT"]


def test_friendly_duration_special_case():
    msg = "Không tìm thấy phần tử 'duration_slider'"
    out = friendly("SELECTOR_NOT_FOUND", msg)
    assert out["title"] == "Chưa chọn được thời lượng trên Flow"
    assert out["code"] == "SELECTOR_NOT_FOUND" and out["detail"] == msg
    assert "Cấu hình tạo video" in out["action"] and "Kiểm tra lại (không tốn credit)" in out["action"]
    assert friendly("SETTING_NOT_APPLIED", "", step="set_duration_option")["title"] == out["title"]
    assert friendly("CONFIG_MISMATCH", "thời lượng 8s khác 6s")["title"] == out["title"]
    # mã khác hoặc không nhắc thời lượng thì dùng tiêu đề thường
    assert friendly("SELECTOR_NOT_FOUND", "Không tìm thấy 'prompt_box'")["title"] == TITLES["SELECTOR_NOT_FOUND"]
    assert friendly("NO_CREDITS", "duration")["title"] == TITLES["NO_CREDITS"]


def test_friendly_basic_and_unknown():
    assert friendly(None) is None and friendly("") is None
    out = friendly("ASSEMBLE_FAILED", "ffmpeg stderr ...", step="assemble")
    assert out == {"code": "ASSEMBLE_FAILED", "title": TITLES["ASSEMBLE_FAILED"],
                   "action": USER_ACTIONS["ASSEMBLE_FAILED"], "detail": "ffmpeg stderr ..."}
    unknown = friendly("SOMETHING_NEW", "x")
    assert unknown["title"] == "Cần anh xem lại" and unknown["action"] and unknown["detail"] == "x"


def test_flow_pause_unchanged():
    p = FlowPause("NO_CREDITS", step="read_cost")
    assert p.code == "NO_CREDITS" and p.step == "read_cost"
    assert p.user_action == USER_ACTIONS["NO_CREDITS"] and str(p) == USER_ACTIONS["NO_CREDITS"]
    assert str(FlowPause("NO_CREDITS", "chi tiết")) == "chi tiết"
    assert str(FlowPause("WHATEVER")) == "WHATEVER" and FlowPause("WHATEVER").user_action == ""
