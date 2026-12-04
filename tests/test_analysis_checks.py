"""Kiểm tra bản phân tích của mô hình viết kịch bản có thật sự rút từ bằng chứng (không chép câu mẫu, nguyên liệu
có trong chữ nguồn, dịch đúng tên). Mô hình ở đây là GIẢ LẬP."""
from __future__ import annotations

import json

from app import jobs, production
from app.flow import runner

from .conftest import make_config, needs_ffmpeg
from .test_flow_mock import quiet
from .test_production import FakeModel, file_job, hooks
from .test_vision import fake_describer, music_only

FRAMES = ("0.0s: Hands cut a watermelon on a board.\n1.0s: Watermelon chunks go into a juicer.\n"
          "2.0s: Hands cut a pineapple.\n3.0s: Pineapple pieces in the juicer.\n"
          "4.0s: Sliced strawberries above a glass, showing it to the camera.")
EVIDENCE = {"items": [
    {"id": "E1", "kind": "probe", "label": "Thông số", "text": "Thời lượng 10s"},
    {"id": "E2", "kind": "keyframe", "label": "Khung hình tại 1s", "text": "Khung hình trích từ video gốc tại 1s"},
    {"id": "E3", "kind": "frame_description", "label": "Diễn biến hình ảnh", "text": FRAMES}]}


def good(**over):
    base = {"ingredients": [{"vi": "dưa hấu", "en": "watermelon", "evidence": ["E3", "E3"]},
                            {"vi": "dứa", "en": "pineapple", "evidence": ["E3"]}],
            "audience": {"text": "Người thích nước ép trái cây", "evidence": ["E3"]},
            "benefit": {"text": "Biết cách ép dưa hấu với dứa", "evidence": ["E3"]},
            "claims": [{"text": "Cắt dưa hấu rồi cho vào máy ép", "evidence": ["E3"]},
                       {"text": "Ý dẫn ảnh khung hình", "evidence": ["E2"]}],
            "key_steps": ["Cắt dưa hấu", "Cắt dứa", "Ép lấy nước"]}
    return base | over


def test_evidence_block_puts_descriptions_first_and_hides_image_only_frames():
    block = production._evidence_block(EVIDENCE)
    assert block.startswith("[E3] (frame_description)") and "[E2]" not in block and "[E1]" in block


def test_good_analysis_passes_and_counts_frames_once():
    a = production.clean_analysis(good(), EVIDENCE)
    assert production.analysis_problems(a) == []
    water = a["ingredients"][0]
    assert water["evidence"] == ["E3"] and water["frames_seen"] == 2 and water["verified"]
    assert [c["text"] for c in a["claims"]] == ["Cắt dưa hấu rồi cho vào máy ép"]   # ảnh khung hình không là dẫn chứng
    assert a["dropped_unsupported_claims"] == 1


def test_template_text_and_missing_audience_are_problems():
    a = production.clean_analysis(good(audience={"text": "video mới dành cho ai", "evidence": ["E3"]},
                                       benefit={"text": "<người xem được lợi gì>"}), EVIDENCE)
    probs = production.analysis_problems(a)
    assert any("khán giả" in p for p in probs) and any("lợi ích" in p for p in probs)
    a = production.clean_analysis({k: v for k, v in good().items() if k != "audience"}, EVIDENCE)
    assert any("khán giả" in p for p in production.analysis_problems(a))


def test_single_frame_ingredient_and_wrong_translation_are_flagged_then_dropped():
    raw = good(ingredients=good()["ingredients"] + [
        {"vi": "dâu", "en": "strawberries", "evidence": ["E3", "E3"]},     # chỉ 1 khung (trùng mã không tính 2 lần)
        {"vi": "cam", "en": "orange", "evidence": ["E3"]},                 # "camera" không phải "cam"
        {"vi": "lê", "en": "pineapple", "evidence": ["E3"]}],              # dịch sai
        key_steps=["Cắt dưa hấu", "Thêm dâu vào ly", "Thêm cam", "Cho lê vào máy ép", "Ép lấy nước"])
    a = production.clean_analysis(raw, EVIDENCE)
    probs = " | ".join(production.analysis_problems(a))
    assert "dâu" in probs and "cam" in probs and "pineapple là dứa / thơm / khóm chứ không phải lê" in probs
    a = production.drop_bad_ingredients(a)
    assert [i["vi"] for i in a["ingredients"]] == ["dưa hấu", "dứa"]
    assert a["key_steps"] == ["Cắt dưa hấu", "Ép lấy nước"]
    assert {d["vi"]: d["reason"] for d in a["dropped_ingredients"]} == {
        "dâu": "không đủ căn cứ", "cam": "không đủ căn cứ", "lê": "dịch sai"}
    assert production.analysis_problems(a) == []


def test_mentions_matches_whole_words_and_plurals():
    m = production._mentions
    assert not m("cam", "showing it to the camera")
    assert m("strawberry", "sliced strawberries") and m("strawberries", "a strawberry") and m("orange", "oranges")
    assert m("dưa hấu", "Cắt dưa hấu.") and not m("lê", "lên men")


class Scripted(FakeModel):
    """Trả lần lượt các bản phân tích cho sẵn; phần kịch bản dùng FakeModel."""

    def __init__(self, analyses):
        super().__init__()
        self.analyses = list(analyses)
        self.prompts = []

    def complete_json(self, system, user, *, timeout=600):
        if system == production.ANALYZE_SYSTEM:
            self.calls.append(system)
            self.prompts.append(user)
            return self.analyses.pop(0)
        return super().complete_json(system, user, timeout=timeout)


def _run(conn, tmp_path, analyses):
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path)
    model = Scripted(analyses)
    h = hooks(model) | {"transcribe": music_only, "describe_frames": fake_describer([])}
    out = production.run(cfg, conn, job_id, log=quiet, hooks=h)
    return cfg, job_id, model, out


def _desc_id(cfg, job_id):
    ev = json.loads((runner.job_dir(cfg, job_id) / "source" / "evidence.json").read_text(encoding="utf-8"))
    return next(i["id"] for i in ev["items"] if i["kind"] == "frame_description")


@needs_ffmpeg
def test_bad_analysis_is_retried_once_then_stops_without_using_it(conn, tmp_path):
    bad = {"audience": {"text": "video mới dành cho ai"}, "benefit": {"text": "người xem được lợi gì"}, "claims": []}
    cfg, job_id, model, out = _run(conn, tmp_path, [bad, bad])
    assert out["code"] == "SCRIPT_MODEL_FAILED" and "sau 2 lần" in out["message"]
    assert model.calls.count(production.ANALYZE_SYSTEM) == 2 and "LƯU Ý: bản trước chưa đạt" in model.prompts[1]
    folder = runner.job_dir(cfg, job_id)
    assert (folder / "script" / "analysis_rejected.json").is_file()
    assert not (folder / "script" / "analysis.json").exists()
    assert production.SCRIPT_SYSTEM not in model.calls                    # không viết kịch bản từ bản phân tích sai
    assert production.load_state(jobs.get_job(conn, job_id))["stages"]["analyze"]["status"] == "blocked"


@needs_ffmpeg
def test_retry_fixes_analysis_and_unsupported_ingredient_is_dropped(conn, tmp_path):
    # mô tả giả lập: STEPS lặp lại (watermelon ở nhiều khung, "lemon slice" cũng lặp) → chỉ dùng nguyên liệu không có
    def analyses(eid):
        first = {"ingredients": [{"vi": "dưa hấu", "en": "watermelon", "evidence": [eid]},
                                 {"vi": "xoài", "en": "mango", "evidence": [eid]}],
                 "audience": {"text": "Người thích nước ép", "evidence": [eid]},
                 "benefit": {"text": "Biết ép dưa hấu", "evidence": [eid]},
                 "claims": [{"text": "Cắt dưa hấu", "evidence": [eid]}],
                 "key_steps": ["Cắt dưa hấu", "Thêm xoài", "Rót ra ly"]}
        return [first, first]
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path)
    h0 = hooks(FakeModel()) | {"transcribe": music_only, "describe_frames": fake_describer([])}
    production.run(cfg, conn, job_id, log=quiet, hooks=h0)              # thu bằng chứng để biết mã mô tả
    eid = _desc_id(cfg, job_id)
    state = production.load_state(jobs.get_job(conn, job_id))
    for k in ("analyze", "plan", "script", "scenes", "generate"):
        state["stages"].pop(k, None)
    state.pop("analysis", None)
    production.save_state(conn, job_id, state)
    model = Scripted(analyses(eid))
    out = production.run(cfg, conn, job_id, log=quiet,
                         hooks=hooks(model) | {"transcribe": music_only, "describe_frames": fake_describer([])})
    assert out["code"] == "GENERATE_BLOCKED"
    a = json.loads((runner.job_dir(cfg, job_id) / "script" / "analysis.json").read_text(encoding="utf-8"))
    assert [i["vi"] for i in a["ingredients"]] == ["dưa hấu"]
    assert a["key_steps"] == ["Cắt dưa hấu", "Rót ra ly"]
    assert a["dropped_ingredients"] == [{"vi": "xoài", "en": "mango", "reason": "không đủ căn cứ"}]
    detail = production.load_state(jobs.get_job(conn, job_id))["stages"]["analyze"]["detail"]
    assert "nguyên liệu: dưa hấu" in detail and "bỏ 1 nguyên liệu" in detail


def test_ingredient_named_in_sheet_is_grounded_even_if_model_cites_frames():
    # video không lời: tên "dâu, gừng" chỉ có trong tên công thức ở Sheet, mô hình lại dẫn mô tả khung hình
    ev = {"items": EVIDENCE["items"] + [
        {"id": "E4", "kind": "sheet_metadata", "label": "Dòng Sheet", "text": "Tên công thức: Dưa hấu, dâu, dứa, gừng"},
        {"id": "E5", "kind": "user_request", "label": "Yêu cầu", "text": "thêm xoài cho đẹp"}]}
    raw = good(ingredients=good()["ingredients"] + [{"vi": "dâu", "en": "strawberries", "evidence": ["E3"]},
                                                    {"vi": "gừng", "en": "ginger", "evidence": []},
                                                    {"vi": "xoài", "en": "mango", "evidence": []}])
    a = production.clean_analysis(raw, ev)
    got = {i["vi"]: i for i in a["ingredients"]}
    assert got["dâu"]["verified"] and got["dâu"]["evidence"] == ["E3", "E4"]
    assert got["dâu"]["evidence_added_by_app"] == ["E4"] and got["gừng"]["verified"]
    assert not got["xoài"]["verified"]                    # app không tự gắn yêu cầu của người dùng làm căn cứ
    assert "evidence_added_by_app" not in got["dưa hấu"]


@needs_ffmpeg
def test_worse_retry_keeps_first_analysis(conn, tmp_path):
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path)
    h0 = hooks(FakeModel()) | {"transcribe": music_only, "describe_frames": fake_describer([])}
    production.run(cfg, conn, job_id, log=quiet, hooks=h0)
    eid = _desc_id(cfg, job_id)
    state = production.load_state(jobs.get_job(conn, job_id))
    for k in ("analyze", "plan", "script", "scenes", "generate"):
        state["stages"].pop(k, None)
    state.pop("analysis", None)
    production.save_state(conn, job_id, state)
    first = {"ingredients": [{"vi": "dưa hấu", "en": "watermelon", "evidence": [eid]},
                             {"vi": "xoài", "en": "mango", "evidence": [eid]}],
             "audience": {"text": "Người thích nước ép", "evidence": [eid]},
             "benefit": {"text": "Biết ép dưa hấu", "evidence": [eid]},
             "claims": [], "key_steps": ["Cắt dưa hấu", "Thêm xoài"]}
    worse = first | {"ingredients": [{"vi": "dưa hấu", "en": "watermelon", "evidence": []},
                                     {"vi": "xoài", "en": "mango", "evidence": []}]}
    logs = []
    out = production.run(cfg, conn, job_id, log=logs.append,
                         hooks=hooks(Scripted([first, worse])) | {"transcribe": music_only,
                                                                  "describe_frames": fake_describer([])})
    assert out["code"] == "GENERATE_BLOCKED"
    a = json.loads((runner.job_dir(cfg, job_id) / "script" / "analysis.json").read_text(encoding="utf-8"))
    assert [i["vi"] for i in a["ingredients"]] == ["dưa hấu"] and a["key_steps"] == ["Cắt dưa hấu"]
    assert any("dùng lại bản đầu" in line for line in logs)


def test_foreign_ingredients_only_flags_known_names_outside_the_list():
    a = production.clean_analysis(good(), EVIDENCE)            # dưa hấu, dứa
    f = production.foreign_ingredients
    assert f("Dùng máy ép lấy nước từ cam và chanh", a) == ["chanh", "cam"]
    assert f("Juicer extracting orange juice, then adding lemons", a) == ["cam", "chanh"]
    assert f("Ép dưa hấu và thơm; pineapple chunks, watermelons", a) == []
    assert f("warm orange light, lime green towel, cam kết, táo bạo, nghệ thuật, camera", a) == []
    assert f("Thêm chanh dây", a) == ["chanh dây"]             # tên dài khớp trước, không báo thêm "chanh"
    assert f("Ép cam", {"ingredients": []}) == []               # không có danh sách thì không kiểm
    lemon = production.clean_analysis(good(ingredients=[{"vi": "chanh", "en": "lemon", "evidence": ["E3"]}]), EVIDENCE)
    assert f("Vắt chanh, thêm lime và lemon", lemon) == []      # chanh = lemon = lime


def test_steps_with_ingredients_outside_the_list_are_dropped():
    a = production.clean_analysis(good(key_steps=["Cắt dưa hấu", "Dùng máy ép lấy nước từ cam và chanh", "Rót ra ly"],
                                       claims=[{"text": "Thêm chanh cho chua", "evidence": ["E3"]},
                                               {"text": "Cắt dưa hấu", "evidence": ["E3"]}]), EVIDENCE)
    out = production.drop_foreign_steps(a)
    assert out["key_steps"] == ["Cắt dưa hấu", "Rót ra ly"]
    assert [c["text"] for c in out["claims"]] == ["Cắt dưa hấu"]
    assert out["dropped_foreign_steps"][0] == {"text": "Dùng máy ép lấy nước từ cam và chanh", "foreign": ["chanh", "cam"]}


def test_script_scene_with_foreign_ingredient_must_be_rewritten():
    a = production.clean_analysis(good(), EVIDENCE)
    scene = {"scene_id": "S03", "narration_vi": "Máy ép lấy nước từ cam và chanh.", "on_screen_text_vi": "",
             "visual_vi": "", "prompt_en": "Close-up of juicer extracting orange juice"}
    ok = scene | {"narration_vi": "Ép dưa hấu lấy nước.", "prompt_en": "Juicer pressing watermelon, warm orange light"}
    msg = production.spoken_problems({"scenes": [scene]}, None, None, a)
    assert "cam (cảnh S03)" in msg and "chanh (cảnh S03)" in msg and "dưa hấu, dứa" in msg
    assert production.spoken_problems({"scenes": [ok]}, None, None, a) == ""
