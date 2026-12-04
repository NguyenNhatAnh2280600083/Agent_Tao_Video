"""Bộ điều khiển Flow chạy trên TRANG GIẢ LẬP (tests/mock_flow), Chrome chạy ẩn.

Đây là kiểm thử MOCK: chứng minh logic an toàn (không bấm khi chưa cho phép, hết giờ sau khi bấm thì
chuyển 'chưa rõ' và không gửi lại, dừng khi gặp CAPTCHA/hết credit...). KHÔNG chứng minh selector
đúng với giao diện Google Flow thật. Kiểm chứng thật làm bằng flow-check / flow-test.
"""
from __future__ import annotations

import functools
import http.server
import json
import re
import shutil
import threading
from pathlib import Path

import pytest

from app import attempts, jobs
from app.flow import runner
from app.flow.browser import first_page, flow_context
from app.flow.driver import parse_credit_cost, summary_problems
from app.flow.selectors import Selectors

from .conftest import make_config, needs_ffmpeg

MOCK_DIR = Path(__file__).parent / "mock_flow"
CHROME = shutil.which("chrome") or any(
    p.exists() for p in (Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
                         Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe")))
needs_chrome = pytest.mark.skipif(not CHROME, reason="cần Google Chrome")


# ---------- không cần trình duyệt ----------
@pytest.mark.parametrize("text,expected", [
    ("This generation will use 4 credits\nYou have 1000 credits remaining", 4),
    ("Cost: 10 credits", 10),
    ("You have 996 credits left", None),            # số dư, không phải chi phí
    ("4 credits ... 8 credits", None),              # hai giá trị khác nhau -> không đoán
    ("Generate", None),
    ("Quá trình tạo sẽ tốn 48 tín dụng", 48),        # chữ trên Flow thật (720p, 8 giây, x2)
    ("Quá trình tạo sẽ tốn 4 tín dụng\nBạn còn 1000 tín dụng", 4),
    ("Số dư: 1000 tín dụng", None),
    ("1000 tín dụng còn lại", None),
])
def test_parse_credit_cost(text, expected):
    assert parse_credit_cost(text)[0] == expected


@pytest.mark.parametrize("summary,problems", [
    ("Video · 360p · 4 giây x1", []),
    ("Video · 360p · 4 giây crop_9_16 x1", []),      # dòng thật đọc được trên Flow ngày 30/11/2026
    ("Video · 360p · 4 giây crop_16_9 x1", ["tỉ lệ khác 9:16"]),
    ("Video · 720p · 8 giây x2", ["thời lượng khác 4 giây", "số kết quả khác x1", "độ phân giải khác 360p"]),
    ("🍌 Nano Banana 2.1 x2", []),                     # dạng lạ: không kết luận từ dòng tóm tắt
])
def test_summary_problems(summary, problems):
    settings = {"duration_seconds": 4, "outputs": 1, "resolution": "360p", "aspect_ratio": "9:16"}
    assert summary_problems(summary, settings) == problems


def test_shipped_selector_file_has_every_key_the_driver_uses():
    data = Selectors(Path(__file__).parent.parent / "config" / "flow_selectors.json").data
    needed = {"logged_in_marker", "signed_out_marker", "new_project", "project_ready", "prompt_box",
              "settings_opener", "mode_video", "aspect_option", "model_opener", "model_option",
              "resolution_option", "outputs_option", "duration_label", "duration_slider", "credit_cost",
              "generate_button", "result_tile", "tile_ready", "tile_failed", "tile_more",
              "download_menu", "download_option"}
    assert needed <= set(data)
    assert all(isinstance(data[k], list) and data[k] for k in needed)
    # Mọi khóa driver gọi tới đều phải có trong file.
    used = set(re.findall(r"\"([a-z_]+)\"", (Path(__file__).parent.parent / "app" / "flow" / "driver.py")
                          .read_text(encoding="utf-8"))) & (needed | {"mode_opener", "option", "settings_panel"})
    assert used <= set(data)


# ---------- dùng trình duyệt + trang giả lập ----------
class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def mock_server(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("cần ffmpeg")
    from .conftest import make_clip
    root = tmp_path_factory.mktemp("mock_site")
    for item in MOCK_DIR.iterdir():
        shutil.copy(item, root / item.name)
    make_clip(root / "clip.mp4")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0),
                                             functools.partial(QuietHandler, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
    server.shutdown()


@pytest.fixture
def flow(tmp_path, conn, mock_server):
    """Trả về hàm tạo (cfg, page) cho một chế độ giả lập."""
    contexts = []

    def start(mode: str = "normal"):
        cfg = make_config(tmp_path / "data", url=f"{mock_server}?mode={mode}")
        ctx = flow_context(tmp_path / "profile", "chrome", headless=True)
        context = ctx.__enter__()
        contexts.append(ctx)
        return cfg, first_page(context)

    yield start
    for ctx in contexts:
        ctx.__exit__(None, None, None)


def clicks(page) -> int:
    if not page.url.startswith("http"):
        return 0   # chưa từng mở trang giả lập
    return page.evaluate("() => JSON.parse(localStorage.getItem('mock_clicks') || '0')")


def quiet(*args):
    pass


pytestmark = [needs_chrome, needs_ffmpeg]


def test_flow_check_stops_before_generate(flow, conn):
    cfg, page = flow()
    result = runner.flow_check(cfg, conn, page, log=quiet)
    assert result is not None
    assert result["credit_cost_read"] == 4               # 4 giây x 360p trên trang giả lập
    assert "mở Flow và kiểm tra đăng nhập" in result["passed_steps"]
    assert clicks(page) == 0                             # KHÔNG bấm tạo
    assert conn.execute("SELECT COUNT(*) FROM generation_attempts").fetchone()[0] == 0
    job = jobs.get_job(conn, result["job_id"])
    assert job["status"] == "PAUSED" and job["flow_project_url"].endswith("project=p1")
    saved = runner.latest_check(conn, result["job_id"], "scene_01")
    assert json.loads(saved["settings_json"])["aspect_ratio"] == "9:16" and saved["credit_cost"] == 4
    assert saved["used_by_attempt"] is None


def test_flow_check_switches_model_through_menu(flow, conn):
    cfg, page = flow("othermodel")       # model đang chọn khác; chọn model trên trang giả lập làm đóng bảng cài đặt
    result = runner.flow_check(cfg, conn, page, log=quiet)
    assert result is not None and result["credit_cost_read"] == 4
    assert any(s.startswith("chọn model") for s in result["passed_steps"]) and clicks(page) == 0


def test_each_check_unlocks_only_one_generation(flow, conn):
    cfg, page = flow()
    check = runner.flow_check(cfg, conn, page, log=quiet)
    assert runner.flow_test(cfg, conn, page, allow_credits=4, log=quiet)["passed_automatic_checks"]
    attempt = conn.execute("SELECT * FROM generation_attempts").fetchone()
    assert runner.latest_check(conn, check["job_id"], "scene_01")["used_by_attempt"] == attempt["generation_attempt_id"]
    # Bỏ clip để tạo lại: vẫn phải kiểm tra lại trước, và file cũ không bị xóa.
    runner.reject_clip(conn, attempt["generation_attempt_id"])
    assert runner.generate_scene(cfg, conn, page, check["job_id"], "scene_01", allow_credits=4, log=quiet) is None
    assert clicks(page) == 1 and Path(attempt["output_file"]).is_file()


def test_prompt_edit_after_check_requires_new_check(flow, conn):
    from app import scenes
    cfg, page = flow()
    check = runner.flow_check(cfg, conn, page, log=quiet)
    scenes.update_prompt(conn, check["job_id"], "scene_01", "A different prompt.")
    assert runner.generate_scene(cfg, conn, page, check["job_id"], "scene_01", allow_credits=4, log=quiet) is None
    assert clicks(page) == 0


def test_flow_test_requires_flow_check_first(flow, conn):
    cfg, page = flow()
    assert runner.flow_test(cfg, conn, page, allow_credits=100, log=quiet) is None
    assert clicks(page) == 0


def test_flow_test_refuses_cost_over_allowance(flow, conn):
    cfg, page = flow()
    check = runner.flow_check(cfg, conn, page, log=quiet)
    assert runner.flow_test(cfg, conn, page, allow_credits=3, log=quiet) is None
    assert clicks(page) == 0
    assert conn.execute("SELECT COUNT(*) FROM generation_attempts").fetchone()[0] == 0
    assert jobs.get_job(conn, check["job_id"])["error_code"] == "CREDIT_OVER_LIMIT"


def test_flow_test_generates_downloads_and_verifies(flow, conn):
    cfg, page = flow()
    check = runner.flow_check(cfg, conn, page, log=quiet)
    report = runner.flow_test(cfg, conn, page, allow_credits=4, log=quiet)
    assert report is not None and report["passed_automatic_checks"], report
    assert clicks(page) == 1
    row = conn.execute("SELECT * FROM generation_attempts").fetchone()
    assert row["status"] == "VERIFIED" and row["flow_result_ref"] == "media/t2"   # ô mới, không nhầm ô cũ 'old1'
    assert row["estimated_credits"] == 4 and row["credit_source"] == "read_from_ui"
    assert Path(row["output_file"]).is_file()
    assert not page.evaluate("() => localStorage.getItem('mock_paid_download')")  # không chọn bản tăng độ phân giải
    assert not page.evaluate("() => localStorage.getItem('mock_gif_download')")   # không chọn bản GIF
    assert jobs.get_job(conn, check["job_id"])["status"] == "COMPLETED"
    # Chạy lại không tạo thêm.
    assert runner.flow_test(cfg, conn, page, allow_credits=4, log=quiet) is None
    assert clicks(page) == 1


def test_timeout_after_click_is_unknown_and_never_resubmitted(flow, conn):
    cfg, page = flow("late")
    runner.flow_check(cfg, conn, page, log=quiet)
    assert runner.flow_test(cfg, conn, page, allow_credits=4, log=quiet) is None
    row = conn.execute("SELECT * FROM generation_attempts").fetchone()
    assert row["status"] == "UNKNOWN" and clicks(page) == 1
    # Gọi lại flow-test: phải từ chối, không bấm lần hai.
    assert runner.flow_test(cfg, conn, page, allow_credits=4, log=quiet) is None
    assert clicks(page) == 1
    # Tiếp tục: mở lại dự án, đối chiếu kết quả xuất hiện sau, tải và kiểm tra — vẫn không bấm.
    report = runner.flow_resume(cfg, conn, page, row["generation_attempt_id"], log=quiet)
    assert report is not None and report["passed_automatic_checks"]
    assert clicks(page) == 1
    assert attempts.get_attempt(conn, row["generation_attempt_id"])["status"] == "VERIFIED"


def test_remote_failure_is_recorded(flow, conn):
    cfg, page = flow("fail")
    check = runner.flow_check(cfg, conn, page, log=quiet)
    assert runner.flow_test(cfg, conn, page, allow_credits=4, log=quiet) is None
    assert conn.execute("SELECT status FROM generation_attempts").fetchone()[0] == "FAILED_REMOTE"
    assert jobs.get_job(conn, check["job_id"])["status"] == "NEEDS_USER"


@pytest.mark.parametrize("mode,code", [("captcha", "CAPTCHA"), ("nocredit", "NO_CREDITS"),
                                       ("dupgen", "SELECTOR_AMBIGUOUS")])
def test_blockers_pause_without_clicking(flow, conn, mode, code):
    cfg, page = flow(mode)
    assert runner.flow_check(cfg, conn, page, log=quiet) is None
    job = conn.execute("SELECT * FROM jobs").fetchone()
    assert (job["status"], job["error_code"]) == ("NEEDS_USER", code)
    assert clicks(page) == 0
    assert conn.execute("SELECT COUNT(*) FROM flow_checks").fetchone()[0] == 0


def test_manual_import_clip(tmp_path, conn, sample_clip):
    cfg = make_config(tmp_path / "data")
    report = runner.import_clip(cfg, conn, sample_clip, credits=4, log=quiet)
    assert report["passed_automatic_checks"]
    row = conn.execute("SELECT * FROM generation_attempts").fetchone()
    assert (row["status"], row["credit_source"], row["error_code"]) == ("VERIFIED", "manual_external", "MANUAL_IMPORT")


@pytest.mark.parametrize("mode", ["normal", "addprompt"])   # addprompt: phải bấm 'Add to prompt' sau khi chọn ảnh
def test_reference_image_is_attached_before_cost_and_generate(flow, conn, tmp_path, mode):
    from app import scenes
    from .conftest import make_clip
    import subprocess
    cfg, page = flow(mode)
    check = runner.flow_check(cfg, conn, page, log=quiet)
    job_id = check["job_id"]
    clip = make_clip(tmp_path / "ref.mp4", seconds=1)
    image = tmp_path / f"ref_{job_id}_abcd1234.jpg"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(clip), "-frames:v", "1", str(image)], check=True)
    scenes.set_reference(conn, job_id, "scene_01", str(image))
    # ảnh mới làm đổi mã cấu hình: lần kiểm tra cũ không mở khóa lần tạo
    assert runner.generate_scene(cfg, conn, page, job_id, "scene_01", allow_credits=4, log=quiet) is None
    assert clicks(page) == 0
    seen = []
    again = runner.check_scene(cfg, conn, page, job_id, "scene_01", log=seen.append)
    assert again is not None and "gắn ảnh tham chiếu" in again["passed_steps"]
    assert any("Thêm vào câu lệnh" in line for line in seen) == (mode == "addprompt")
    assert page.evaluate("() => JSON.parse(localStorage.getItem('mock_assets') || '[]')") == [image.name]
    assert runner.generate_scene(cfg, conn, page, job_id, "scene_01", allow_credits=4, log=quiet) is not None
    tiles = page.evaluate("() => JSON.parse(localStorage.getItem('mock_tiles') || '[]')")
    assert clicks(page) == 1 and tiles[-1]["ingredients"] == 1
    # lần sau ảnh đã có trong dự án: chọn lại, không tải trùng
    assert page.evaluate("() => JSON.parse(localStorage.getItem('mock_assets') || '[]')") == [image.name]


def test_missing_reference_file_pauses_without_clicking(flow, conn, tmp_path):
    from app import scenes
    cfg, page = flow()
    check = runner.flow_check(cfg, conn, page, log=quiet)
    scenes.set_reference(conn, check["job_id"], "scene_01", str(tmp_path / "khong_co.jpg"))
    assert runner.check_scene(cfg, conn, page, check["job_id"], "scene_01", log=quiet) is None
    assert clicks(page) == 0
    assert jobs.get_job(conn, check["job_id"])["error_code"] == "REFERENCE_MISSING"
