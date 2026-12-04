"""Kiểm thử bộ lập kế hoạch thời lượng (hàm thuần, không Flow, không mock)."""
from __future__ import annotations

import pytest

from app import duration_plan as dp
from app import production

REF = lambda s: {"seconds": s, "source": "ffprobe", "confidence": "high"}  # noqa: E731


def total_use(plan):
    return round(sum(s["use_seconds"] for s in plan["scenes"]), 2)


def test_shorter_than_one_scene():
    p = dp.plan(REF(5.2), [8])
    assert [s["gen_seconds"] for s in p["scenes"]] == [8]
    assert total_use(p) == 5.2 and p["trim_seconds"] == 2.8


def test_exact_division():
    p = dp.plan(REF(24), [8])
    assert len(p["scenes"]) == 3 and p["trim_seconds"] == 0
    assert all(s["use_seconds"] == 8 for s in p["scenes"])


def test_remainder_50s_with_8s_clips_spreads_trim():
    p = dp.plan(REF(50), [8])
    uses = [s["use_seconds"] for s in p["scenes"]]
    assert len(uses) == 7 and total_use(p) == 50          # ceil(50/8)=7, phần dùng cộng lại đúng 50 giây
    assert min(uses) > 6.5                               # không dồn cắt cảnh cuối xuống 2 giây
    assert p["scenes"][-1]["end"] == 50 and p["scenes"][0]["start"] == 0


def test_multiple_durations_reduce_leftover():
    p = dp.plan(REF(39.4), [4, 6, 8, 10], preferred=8)
    gens = [s["gen_seconds"] for s in p["scenes"]]
    assert sum(gens) == 40 and total_use(p) == 39.4      # chỉ thừa 0,6 giây thay vì 8×5=40 (bằng nhau → ít cảnh)
    assert len(gens) == 4


def test_unknown_duration_needs_source():
    with pytest.raises(dp.PlanError) as err:
        dp.plan(None, [8])
    assert err.value.code == "NEED_REFERENCE_DURATION"
    assert dp.reference_from_probe({}) is None and dp.reference_from_probe({"duration_seconds": "abc"}) is None
    assert dp.reference_from_probe({"duration_seconds": 12.345})["source"] == "ffprobe"


def test_target_and_tolerance_are_separate_from_reference():
    p = dp.plan(REF(50), [8], target_seconds=30, tolerance=0.5)
    assert p["reference"]["seconds"] == 50 and p["target_seconds"] == 30 and p["tolerance_seconds"] == 0.5
    assert len(p["scenes"]) == 4 and total_use(p) == 30


def test_refit_follows_narration_and_reports_infeasible():
    p = dp.plan(REF(14), [8])                           # 2 cảnh, cắt 2 giây
    long = " ".join(["chữ"] * 21)                        # cần 7,5 giây
    fitted = dp.refit(p, [long, "ngắn"])
    first, second = (s["use_seconds"] for s in fitted["scenes"])
    assert first >= 7.5 and round(first + second, 2) == 14
    with pytest.raises(dp.PlanError) as err:
        dp.refit(dp.plan(REF(5), [8]), [" ".join(["chữ"] * 30)])
    assert err.value.code == "SCRIPT_DURATION_INFEASIBLE"
    with pytest.raises(dp.PlanError):
        dp.refit(p, ["một"])


def test_fit_uses_never_exceeds_real_clip_and_fills_shortfall():
    uses = production.fit_uses([7.0, 8.0, 8.0], [7.5, 7.5, 7.0], 22.0)
    assert uses[0] == 7.0 and round(sum(uses), 2) == 22.0 and all(u <= c for u, c in zip(uses, [7, 8, 8]))
