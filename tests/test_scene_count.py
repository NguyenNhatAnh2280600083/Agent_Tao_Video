"""Số cảnh và thời lượng do anh chọn trong hộp thoại "Tạo video" (hàm thuần + API, không Flow, không mock Flow)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import duration_plan as dp
from app import jobs, production
from app.web import create_app

from .conftest import LIMITS, make_config
from .test_flow_mock import quiet
from .test_web import TOKEN, post

REF = lambda s: {"seconds": s, "source": "ffprobe", "confidence": "high"}  # noqa: E731


def gens(plan):
    return [s["gen_seconds"] for s in plan["scenes"]]


def total_use(plan):
    return round(sum(s["use_seconds"] for s in plan["scenes"]), 2)


def test_scene_count_and_duration_both_chosen():
    p = dp.plan(REF(50), [8], target_seconds=30, scene_count=5)
    assert gens(p) == [8] * 5 and total_use(p) == 30
    assert all(s["use_seconds"] == 6 for s in p["scenes"])
    assert p["target_source"] == "user" and p["scene_count_requested"] == 5


def test_scene_count_without_duration_keeps_reference_when_it_fits():
    p = dp.plan(REF(50), [8], scene_count=8)
    assert len(p["scenes"]) == 8 and p["target_seconds"] == 50 and p["target_source"] == "reference"


@pytest.mark.parametrize("ref,count,target", [(50, 5, 40), (50, 3, 24), (10, 5, 20)])
def test_scene_count_without_duration_is_brought_into_reach_and_marked(ref, count, target):
    p = dp.plan(REF(ref), [8], scene_count=count)
    assert len(p["scenes"]) == count and p["target_seconds"] == target and total_use(p) == target
    assert p["target_source"] == "scene_count"
    assert "số cảnh đã chọn" in production.plan_summary(p) and "anh chọn" in production.plan_summary(p)


def test_too_few_scenes_for_duration_is_reported_not_changed():
    with pytest.raises(dp.PlanError) as err:
        dp.plan(REF(50), [8], target_seconds=30, scene_count=3)
    assert err.value.code == "SCENE_COUNT_INFEASIBLE" and "ít nhất 4 cảnh" in str(err.value)


def test_too_many_scenes_for_duration_is_reported_not_changed():
    with pytest.raises(dp.PlanError) as err:
        dp.plan(REF(50), [8], target_seconds=30, scene_count=10)
    assert err.value.code == "SCENE_COUNT_INFEASIBLE" and "tối đa 7 cảnh" in str(err.value)


def test_single_scene_shorter_than_clip():
    p = dp.plan(REF(50), [8], target_seconds=6, scene_count=1)
    assert gens(p) == [8] and total_use(p) == 6


def test_scene_count_with_several_clip_lengths_uses_least_trim():
    p = dp.plan(REF(50), [4, 6, 8], scene_count=7, preferred=8)
    assert len(p["scenes"]) == 7 and sum(gens(p)) == 50 and p["trim_seconds"] == 0


def test_scene_count_out_of_range():
    with pytest.raises(dp.PlanError):
        dp.plan(REF(50), [8], scene_count=31)


def test_auto_plan_unchanged_without_scene_count():
    p = dp.plan(REF(50), [8])
    assert len(p["scenes"]) == 7 and p["scene_count_requested"] is None and p["target_source"] == "reference"


def _job(conn, scene_count, target=None):
    job_id = jobs.create_production_job(conn, LIMITS, source={"kind": "link", "url": "https://x.test/v"},
                                        request="", profile=production.profile("hands_30s"),
                                        gen_config={"duration_seconds": 8}, custom=False, credit_budget=None,
                                        retries=1)
    production.set_duration_request(conn, job_id, target_seconds=target, scene_count=scene_count)
    return job_id


def test_plan_stage_uses_requested_scene_count(tmp_path, conn):
    job_id = _job(conn, 5, target=30)
    job = jobs.get_job(conn, job_id)
    production._stage_plan(conn, job, production.load_state(job), tmp_path, {"probe": {"duration_seconds": 50}}, quiet)
    state = production.load_state(jobs.get_job(conn, job_id))
    assert len(state["duration_plan"]["scenes"]) == 5 and state["duration_plan"]["target_seconds"] == 30
    view = production.duration_view(state)
    assert view["scene_count_requested"] == 5 and view["planned_scenes"] == 5


def test_plan_stage_halts_with_clear_message_when_count_impossible(tmp_path, conn):
    job_id = _job(conn, 2, target=30)
    job = jobs.get_job(conn, job_id)
    with pytest.raises(production.Halt) as err:
        production._stage_plan(conn, job, production.load_state(job), tmp_path, {"probe": {"duration_seconds": 50}},
                               quiet)
    assert err.value.code == "SCENE_COUNT_INFEASIBLE"
    assert "duration_plan" not in production.load_state(jobs.get_job(conn, job_id))


def test_web_scene_count_is_validated_stored_and_remembered(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    app = create_app(cfg, start_worker=False, token=TOKEN, allowed_hosts={"testserver"},
                     local_settings_path=tmp_path / "local_settings.json")
    src = {"kind": "link", "url": "https://www.tiktok.com/@kenh/video/1"}
    with TestClient(app) as c:
        assert c.get("/api/production/form").json()["defaults"]["scene_count"] is None
        for bad in (0, 31, 2.5, "5"):
            assert post(c, "/api/production/start", {"source": src, "scene_count": bad}).status_code == 422
        job_id = post(c, "/api/production/start", {"source": src, "scene_count": 6, "target_seconds": 40}).json()["job_id"]
        du = c.get(f"/api/jobs/{job_id}").json()["production"]["duration"]
        assert du["scene_count_requested"] == 6 and du["target_seconds"] == 40
        assert c.get("/api/production/form").json()["last"]["scene_count"] == 6
