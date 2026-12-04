"""Lời thoại gần gũi, nói được nhiều hơn một chút, nêu lợi ích / giá trị của công thức (chỉ theo phân tích).

Không gọi mô hình thật, không mở trình duyệt, không tốn credit.
"""
from __future__ import annotations

from app import duration_plan as dp
from app import jobs, production

from .conftest import make_config, needs_ffmpeg
from .test_production import FakeModel, file_job, hooks, quiet


def test_spoken_dialogue_allows_more_words_than_subtitles():
    assert production.speech_rate({"mode": "ai"}) == dp.SPEAK_RATE > dp.READ_RATE
    assert production.speech_rate({"mode": "none"}) == production.speech_rate(None) == dp.READ_RATE
    assert dp.max_syllables(7.5, dp.SPEAK_RATE) == 28 > dp.max_syllables(7.5) == 21
    plan = dp.plan({"seconds": 30, "source": "ffprobe", "confidence": "high"}, [8])
    spoken = production._duration_block(plan, len(plan["scenes"]), 8, dp.SPEAK_RATE)
    silent = production._duration_block(plan, len(plan["scenes"]), 8)
    assert "tối đa 28 từ" in spoken and "tối đa 21 từ" in silent

    # 28 âm tiết: nói thành tiếng vừa 7,5 giây; nếu tính theo tốc độ đọc phụ đề thì không vừa.
    line = " ".join(["chữ"] * 28)
    fitted = dp.refit(plan, [line] * len(plan["scenes"]), dp.SPEAK_RATE)
    assert round(sum(s["use_seconds"] for s in fitted["scenes"]), 2) == 30
    try:
        dp.refit(plan, [line] * len(plan["scenes"]))
        raise AssertionError("theo tốc độ phụ đề phải báo không vừa")
    except dp.PlanError as err:
        assert err.code == "SCRIPT_DURATION_INFEASIBLE"


def test_dialogue_instructions_are_friendly_focused_and_grounded():
    ai = production._dialogue_block({"mode": "ai"}, production.profile("hands_30s"))
    for phrase in ("gần gũi", "nhiều hơn một chút", "đúng trọng tâm", "lợi gì", "giá trị", "supported là true",
                   "không bịa công dụng chữa bệnh", "đọc thành tiếng", "không dấu ngoặc kép"):
        assert phrase in ai, phrase
    assert "một hoặc hai câu ngắn" not in ai
    assert "lợi ích và giá trị" in production.SCRIPT_SYSTEM


def test_analysis_and_script_keep_value_field():
    raw = {"ingredients": [], "audience": {"text": "người bận rộn", "evidence": ["T1"]},
           "benefit": {"text": "giải khát nhanh", "evidence": ["T1"]},
           "value": {"text": "làm tại nhà trong năm phút", "evidence": ["T1"]}, "claims": [], "key_steps": []}
    evidence = {"items": [{"id": "T1", "kind": "transcript", "label": "Lời nói",
                           "text": "làm tại nhà trong năm phút để giải khát"}]}
    out = production.clean_analysis(raw, evidence)
    assert out["value"] == {"text": "làm tại nhà trong năm phút", "evidence": ["T1"], "supported": True}
    raw["value"] = {"text": "chữa khỏi bệnh", "evidence": ["X9"]}         # mã bằng chứng không có thật
    assert production.clean_analysis(raw, evidence)["value"]["supported"] is False
    script = production.clean_script({"title": "t", "value": "tiết kiệm thời gian",
                                      "scenes": [{"prompt_en": "hands pour juice", "narration_vi": "a"}]}, 1)
    assert script["value"] == "tiết kiệm thời gian"


def test_spoken_problems_only_for_dialogue():
    script = {"scenes": [{"scene_id": "S01", "narration_vi": "Rửa 50g nho"},
                         {"scene_id": "S02", "narration_vi": "Rót ra ly là xong"}]}
    assert "S01" in production.spoken_problems(script, {"mode": "ai"})
    assert "S02" not in production.spoken_problems(script, {"mode": "ai"})
    assert production.spoken_problems(script, {"mode": "none"}) == ""      # không lời thoại: phụ đề cho phép số
    clean = {"scenes": [{"scene_id": "S01", "narration_vi": "Rửa năm mươi gam nho, các bạn nhé."}]}
    assert production.spoken_problems(clean, {"mode": "ai"}) == ""


class DigitsThenClean:
    """Mô hình giả (chỉ dùng trong kiểm thử): lần viết đầu còn chữ số, lần sau sửa (nếu fix=True)."""

    def __init__(self, fix=True):
        self.base, self.fix, self.scripts = FakeModel(), fix, []

    def status(self):
        return self.base.status()

    def complete_json(self, system, user, *, timeout=600):
        if system == production.ANALYZE_SYSTEM:
            return self.base.complete_json(system, user)
        self.scripts.append(user)
        digits = not (self.fix and len(self.scripts) > 1)
        lines = (["Rửa 500g nho", "Ép 2 phút", "Rót ra ly"] if digits
                 else ["Rửa năm trăm gam nho", "Ép hai phút", "Rót ra ly"])
        return {"title": "Nước ép nho", "scenes": [{"narration_vi": t, "prompt_en": "Hands make grape juice."}
                                                   for t in lines]}


def _run_with(tmp_path, conn, model):
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path)
    production.set_dialogue_request(conn, job_id, mode="ai", voice=production.DEFAULT_VOICE)
    out = production.run(cfg, conn, job_id, log=quiet, hooks=hooks(model))
    return out, production.load_state(jobs.get_job(conn, job_id))["script"]


@needs_ffmpeg
def test_dialogue_with_digits_is_rewritten_once(tmp_path, conn):
    model = DigitsThenClean()
    out, script = _run_with(tmp_path, conn, model)
    assert out["code"] == "GENERATE_BLOCKED"                # dừng trước khi tạo cảnh (không có credit)
    assert len(model.scripts) == 2 and "chữ số" in model.scripts[1]
    assert [s["narration_vi"] for s in script["scenes"]][:2] == ["Rửa năm trăm gam nho", "Ép hai phút"]


@needs_ffmpeg
def test_dialogue_digits_left_after_rewrite_do_not_block(tmp_path, conn):
    model = DigitsThenClean(fix=False)
    out, script = _run_with(tmp_path, conn, model)
    assert out["code"] == "GENERATE_BLOCKED" and len(model.scripts) == 2   # không viết lại lần ba, không dừng hẳn
    assert script["scenes"][0]["narration_vi"] == "Rửa 500g nho"


def test_too_short_dialogue_asks_for_a_bit_more():
    plan = dp.plan({"seconds": 30, "source": "ffprobe", "confidence": "high"}, [8])
    n = len(plan["scenes"])
    allowed = sum(dp.max_syllables(s["use_seconds"], dp.SPEAK_RATE) for s in plan["scenes"])
    short = {"scenes": [{"scene_id": f"S{i:02d}", "narration_vi": "Rót ra ly"} for i in range(n)]}
    assert "còn ngắn" in production.spoken_problems(short, {"mode": "ai"}, plan)
    assert production.spoken_problems(short, {"mode": "none"}, plan) == ""
    per = int(allowed * 0.7 / n)
    full = {"scenes": [{"scene_id": f"S{i:02d}", "narration_vi": " ".join(["chữ"] * per)} for i in range(n)]}
    assert production.spoken_problems(full, {"mode": "ai"}, plan) == ""


def test_health_claims_outside_analysis_are_flagged():
    analysis = {"benefit": {"text": "dễ làm tại nhà", "evidence": ["E1"], "supported": True}}
    script = {"title": "Nước ép", "value": "giúp bổ sung vitamin", "benefit": "dễ làm",
              "scenes": [{"scene_id": "S01", "narration_vi": "Uống để giảm cân nhé các bạn."}]}
    assert production.unsupported_terms(script, analysis) == ["vitamin", "giảm cân"]
    note = production.spoken_problems(script, {"mode": "none"}, None, analysis)   # kiểm cả khi không lời thoại
    assert "vitamin" in note and "phân tích không có" in note
    grounded = {"benefit": {"text": "giàu vitamin C theo lời người làm", "evidence": ["E1"], "supported": True}}
    assert production.unsupported_terms(dict(script, scenes=[]), grounded) == []
    assert production.unsupported_terms({"value": "giá trị lớn", "scenes": []}, analysis) == []   # "trị" không bị bắt
    assert production.unsupported_terms({"value": "món này bổ dưỡng, thanh nhiệt", "scenes": []}, analysis) == [
        "bổ dưỡng", "thanh nhiệt"]
