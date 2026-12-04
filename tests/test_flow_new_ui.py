"""Giao diện Flow tiếng Anh thấy ngày 30/11/2026 (15:06–15:10), dựng lại bằng TRANG GIẢ LẬP (page.route).

Đây là kiểm thử MOCK: nhãn và cấu trúc chép từ ảnh chụp lúc dừng (aria.yaml) của chính ứng dụng — nút 'Settings'
(cài đặt tài khoản) cạnh nút 'Settings trigger' (bảng cài đặt tạo video), nút 'Start generation', hộp thoại
"What's new" che trang, và dự án cũ chuyển sang trang /404. KHÔNG chứng minh hành vi trên Flow thật.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app import jobs
from app.flow import runner
from app.flow.browser import first_page, flow_context
from app.flow.driver import FlowDriver, summary_problems
from app.flow.errors import FlowPause
from app.flow.selectors import Selectors

from .conftest import make_config
from .test_flow_mock import needs_chrome, quiet

SELECTORS = Path(__file__).parent.parent / "config" / "flow_selectors.json"
HOME = "https://flow.test/"

PROJECT_BAR = """
<button aria-label="Settings">settings_2</button>
<button aria-label="More options">more_vert</button>
<div role="textbox" aria-label="What do you want to create?" contenteditable="true"></div>
<button aria-label="Add ingredients to the prompt box">add</button>
<button aria-label="Settings trigger">Video · 720p · 8s crop_9_16 x1</button>
<button aria-label="Flow Agent">spark</button>
<button aria-label="Start generation" disabled>arrow_forward</button>
"""
INTRO = """
<div role="dialog" aria-label="What's new" id="intro">
  <h2>A faster Flow Agent</h2><button>View all changelogs</button><button disabled>Get started</button>
</div>
<script>
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !window.stuck) document.getElementById('intro')?.remove();
  });
</script>
"""
PAGES = {
    "/": '<button onclick="location.href=\'/project/new1\'">New project</button>',
    "/project/gone": "<script>location.replace('/404')</script>",
    "/404": INTRO + "<p>Not found</p>",
    "/project/new1": INTRO + PROJECT_BAR,
    "/project/stuck": "<script>window.stuck = true</script>" + INTRO + PROJECT_BAR,
}


@pytest.mark.parametrize("summary,problems", [
    ("Video · 720p · 8s x1", ["thời lượng khác 4 giây", "độ phân giải khác 360p"]),
    ("Video · 360p · 4s crop_9_16 x1", []),
    ("Video · 360p · 4s x2", ["số kết quả khác x1"]),
])
def test_summary_problems_english(summary, problems):
    settings = {"duration_seconds": 4, "outputs": 1, "resolution": "360p", "aspect_ratio": "9:16"}
    assert summary_problems(summary, settings) == problems


@pytest.fixture
def page(tmp_path):
    ctx = flow_context(tmp_path / "profile", "chrome", headless=True)
    context = ctx.__enter__()
    pg = first_page(context)

    def serve(route):
        path = "/" + route.request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        body = PAGES.get(path)
        if body is None:
            return route.fulfill(status=404, body="")
        route.fulfill(status=200, content_type="text/html; charset=utf-8",
                      body=f"<!doctype html><html><body>{body}</body></html>")
    pg.route("https://flow.test/**", serve)
    yield pg
    ctx.__exit__(None, None, None)


def driver_for(tmp_path, conn, pg):
    cfg = make_config(tmp_path / "data", url=HOME)
    return cfg, FlowDriver(pg, Selectors(SELECTORS), conn, cfg.flow, log=quiet)


pytestmark = needs_chrome


def test_settings_trigger_is_not_confused_with_account_settings(tmp_path, conn, page):
    _, driver = driver_for(tmp_path, conn, page)
    page.goto(HOME + "project/new1")
    driver.dismiss_intro()
    opener = driver._resolve("settings_opener")
    assert opener.get_attribute("aria-label") == "Settings trigger"
    assert driver._resolve("generate_button").get_attribute("aria-label") == "Start generation"
    assert driver._duration_now() == 8 and driver._resolution_now() == "720p"


def test_whats_new_dialog_is_closed_with_escape(tmp_path, conn, page):
    _, driver = driver_for(tmp_path, conn, page)
    page.goto(HOME + "project/new1")
    assert driver.wait_project()
    assert page.locator("#intro").count() == 0


def test_dialog_that_will_not_close_pauses_instead_of_clicking(tmp_path, conn, page):
    _, driver = driver_for(tmp_path, conn, page)
    page.goto(HOME + "project/stuck")
    with pytest.raises(FlowPause) as err:
        driver.wait_project()
    assert err.value.code == "UI_ERROR" and "What's new" in str(err.value)


def test_missing_saved_project_gets_a_new_project(tmp_path, conn, page):
    cfg, driver = driver_for(tmp_path, conn, page)
    job_id, _ = runner.ensure_test_job(cfg, conn)
    jobs.set_project_url(conn, job_id, HOME + "project/gone")
    page.goto(HOME)
    driver.open_project(job_id)
    assert jobs.get_job(conn, job_id)["flow_project_url"] == HOME + "project/new1"


def test_missing_project_with_open_attempt_pauses(tmp_path, conn, page):
    from app import attempts
    cfg, driver = driver_for(tmp_path, conn, page)
    job_id, scene_id = runner.ensure_test_job(cfg, conn)
    jobs.set_project_url(conn, job_id, HOME + "project/gone")
    attempts.prepare(conn, job_id, scene_id, "a prompt", {"duration_seconds": 4, "outputs": 1},
                     credits=0, credit_source="read_from_ui")
    page.goto(HOME)
    with pytest.raises(FlowPause) as err:
        driver.open_project(job_id)
    assert err.value.code == "UI_ERROR" and "404" in str(err.value)
    assert jobs.get_job(conn, job_id)["flow_project_url"] == HOME + "project/gone"   # không tự đổi dự án
