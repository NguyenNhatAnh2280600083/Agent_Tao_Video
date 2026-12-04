"""Thư viện prompt mẫu: lưu/sửa/xóa, chọn theo ngân sách, đưa vào lời nhắc viết kịch bản, API và nút "Chỉnh theo mẫu".
Mô hình ở đây là GIẢ LẬP; không gọi Ollama/Claude thật."""
from __future__ import annotations

import pytest

from app import production, prompt_library as pl

from .conftest import make_config, needs_ffmpeg
from .test_flow_mock import quiet
from .test_production import FakeModel, file_job, hooks
from .test_vision import fake_describer, music_only
from .test_web import client, post  # noqa: F401 (fixture dùng chung)


def add(conn, title="Mẫu", kind="example", content="Close-up of hands slicing a lime, soft daylight.", **kw):
    return pl.save_item(conn, item_id=None, title=title, kind=kind, content=content, **kw)


def test_crud_and_validation(conn):
    a = add(conn, "A")
    assert pl.list_items(conn)[0]["id"] == a["id"] and a["enabled"]
    b = pl.save_item(conn, item_id=a["id"], title="A2", kind="rule", content="Luôn tả ánh sáng ấm.", enabled=False)
    assert b["title"] == "A2" and b["kind"] == "rule" and not b["enabled"] and len(pl.list_items(conn)) == 1
    pl.set_enabled(conn, a["id"], True)
    assert pl.list_items(conn)[0]["enabled"]
    pl.delete_item(conn, a["id"])
    assert pl.list_items(conn) == []
    for bad in (dict(content="   "), dict(kind="khác"), dict(content="x" * (pl.MAX_CONTENT + 1))):
        with pytest.raises(pl.LibraryError):
            add(conn, **bad)
    with pytest.raises(pl.LibraryError):
        pl.save_item(conn, item_id="khongco", title="t", kind="rule", content="c")
    with pytest.raises(pl.LibraryError):
        pl.delete_item(conn, "khongco")


def test_item_limit(conn):
    for i in range(pl.MAX_ITEMS):
        add(conn, f"m{i}")
    with pytest.raises(pl.LibraryError):
        add(conn, "thừa")


def test_block_empty_when_nothing_enabled(conn):
    assert pl.block(conn) == ""
    add(conn, enabled=False)
    assert pl.block(conn) == ""


def test_block_puts_rules_first_and_warns_not_to_copy(conn):
    add(conn, "Mẫu 1", "example", "Hands pour green juice into a tall glass.")
    add(conn, "Giọng", "rule", "Lời thoại thân mật, xưng mình.")
    text = pl.block(conn)
    assert text.index("Quy tắc phải tuân theo") < text.index("Prompt mẫu để học")
    assert "Lời thoại thân mật" in text and "Hands pour green juice" in text
    assert "KHÔNG chép nguyên văn" in text and "không bịa nguyên liệu" in text


def test_several_long_rules_are_all_used(conn):
    for n, size in enumerate((5479, 2018, 1696, 8424, 5565, 3932)):
        pl.save_item(conn, item_id=None, title=f"Quy tắc {n}", kind="rule", content="q" * size)
    out = pl.summary(conn)
    assert len(out["used_ids"]) == 6 and out["skipped_ids"] == []


def test_budget_keeps_rules_and_newest_examples_and_reports_skipped(conn):
    rule = add(conn, "Luật", "rule", "r" * 100)
    old = add(conn, "Cũ", "example", "o" * 3000)
    new = add(conn, "Mới", "example", "n" * 3000)
    items = pl.list_items(conn)
    items[1]["updated_at"], items[2]["updated_at"] = "2026-01-01", "2026-06-01"      # "Mới" mới hơn
    used, skipped = pl.select(items, budget=3500)
    assert [i["id"] for i in used] == [rule["id"], new["id"]] and [i["id"] for i in skipped] == [old["id"]]
    # mục đầu tiên luôn được dùng dù vượt ngân sách
    used, _ = pl.select([dict(new, content="n" * 9000)], budget=100)
    assert len(used) == 1


def test_script_prompt_includes_library_text(conn):
    add(conn, "Giọng", "rule", "Luôn kết thúc bằng lời rủ làm thử.")
    prof = production.profile("hands_30s")
    job = {"transformation_request": "x"}
    with_lib = production._script_prompt(job, {"a": 1}, prof, 2, 8, library_text=pl.block(conn))
    without = production._script_prompt(job, {"a": 1}, prof, 2, 8)
    assert "Luôn kết thúc bằng lời rủ làm thử." in with_lib and "HƯỚNG DẪN RIÊNG" in with_lib
    assert "HƯỚNG DẪN RIÊNG" not in without
    assert with_lib.rstrip().endswith('"prompt_en": "English video prompt"}]}')     # dạng JSON yêu cầu vẫn nằm cuối


class Recording(FakeModel):
    def __init__(self):
        super().__init__()
        self.scripts = []

    def complete_json(self, system, user, *, timeout=600):
        if system == production.SCRIPT_SYSTEM:
            self.scripts.append(user)
        return super().complete_json(system, user, timeout=timeout)


@needs_ffmpeg
def test_script_stage_sends_library_to_model(conn, tmp_path):
    from app import jobs
    add(conn, "Giọng", "rule", "QUY-TAC-RIENG-12345")
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path)
    model = Recording()
    production.run(cfg, conn, job_id, log=quiet,
                   hooks=hooks(model) | {"transcribe": music_only, "describe_frames": fake_describer([])})
    assert model.scripts and "QUY-TAC-RIENG-12345" in model.scripts[0]
    assert jobs.get_job(conn, job_id)


# ---------- API ----------
def test_api_roundtrip(client):
    r = post(client, "/api/prompt-library", {"title": "Mẫu A", "kind": "example", "content": "Hands slice a lime."})
    assert r.status_code == 200, r.text
    item = r.json()["item"]
    assert r.json()["used_ids"] == [item["id"]]
    assert client.get("/api/prompt-library").json()["items"][0]["title"] == "Mẫu A"
    r = post(client, f"/api/prompt-library/{item['id']}/enabled", {"enabled": False})
    assert r.json()["used_ids"] == [] and not r.json()["items"][0]["enabled"]
    r = post(client, "/api/prompt-library", {"id": item["id"], "title": "Đổi", "kind": "rule", "content": "Quy tắc mới"})
    assert r.json()["items"][0]["title"] == "Đổi" and r.json()["items"][0]["kind"] == "rule"
    assert post(client, f"/api/prompt-library/{item['id']}/delete").status_code == 200
    assert client.get("/api/prompt-library").json()["items"] == []


def test_api_rejects_bad_input_and_needs_token(client):
    assert post(client, "/api/prompt-library", {"kind": "example", "content": ""}).status_code == 422
    assert post(client, "/api/prompt-library", {"kind": "sai", "content": "x"}).status_code == 422
    assert client.post("/api/prompt-library", json={"kind": "rule", "content": "x"}).status_code == 403
    assert post(client, "/api/prompt-library/khongco/delete").status_code == 404
    assert post(client, "/api/prompt-library/khongco/enabled", {"enabled": True}).status_code == 404


def test_rewrite_uses_library_and_returns_prompt(conn):
    add(conn, "Giọng", "rule", "Luôn tả ánh sáng ấm.")

    class Rewriter:
        def complete_json(self, system, user, *, timeout=600):
            self.system, self.user = system, user
            return {"prompt": "Warm light. Hands slice a lime.", "changes": ["Thêm ánh sáng ấm", " "]}

    m = Rewriter()
    out = pl.rewrite(conn, m, "Hands slice a lime.", "ngắn gọn")
    assert out == {"prompt": "Warm light. Hands slice a lime.", "changes": ["Thêm ánh sáng ấm"]}
    assert "Luôn tả ánh sáng ấm." in m.user and "Hands slice a lime." in m.user and "ngắn gọn" in m.user
    assert m.system == pl.REWRITE_SYSTEM


def test_rewrite_needs_text_library_and_answer(conn):
    class Empty:
        def complete_json(self, *a, **k):
            return {}

    with pytest.raises(pl.LibraryError, match="trống|Chưa có"):
        pl.rewrite(conn, Empty(), "  ")
    with pytest.raises(pl.LibraryError, match="Thư viện chưa có"):
        pl.rewrite(conn, Empty(), "abc")
    add(conn)
    with pytest.raises(pl.LibraryError, match="không trả về"):
        pl.rewrite(conn, Empty(), "abc")


def test_rewrite_api_reports_model_not_configured(client, monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:1")      # cổng đóng: không phụ thuộc Ollama thật trên máy chạy kiểm thử
    post(client, "/api/prompt-library", {"title": "m", "kind": "rule", "content": "c"})
    r = post(client, "/api/prompt-library/rewrite", {"text": "abc"})
    assert r.status_code == 409          # Ollama không chạy trong kiểm thử → báo chưa kết nối, không treo
    assert "Ollama" in r.json()["detail"] or "mô hình" in r.json()["detail"].lower()


# ---------- bước "Đọc prompt quy tắc" ----------
def test_rules_stage_sits_between_plan_and_script():
    keys = [k for k, _ in production.STAGES]
    assert keys.index("plan") < keys.index("rules") < keys.index("script")
    assert production.LABELS["rules"] == "Đọc prompt quy tắc"


def test_read_rules_and_digest_block_only_when_still_matching(conn):
    add(conn, "Giọng", "rule", "Luôn kết thúc bằng lời rủ làm thử.")
    text = pl.block(conn)

    class Reader:
        def complete_json(self, system, user, *, timeout=600):
            assert system == pl.READ_SYSTEM and "Luôn kết thúc" in user
            return {"checklist": ["Kết thúc bằng lời rủ làm thử", " "], "style": "Thân mật"}

    d = pl.read_rules(Reader(), text)
    assert d["checklist"] == ["Kết thúc bằng lời rủ làm thử"] and d["style"] == "Thân mật"
    assert "Kết thúc bằng lời rủ làm thử" in pl.digest_block(d, text)
    assert pl.digest_block(d, text + "đã đổi") == ""        # thư viện đổi sau khi đọc → bỏ bảng kiểm cũ
    assert pl.digest_block(None, text) == ""


class Reading(Recording):
    def __init__(self, fail=False):
        super().__init__()
        self.reads, self.fail = 0, fail

    def complete_json(self, system, user, *, timeout=600):
        if system == pl.READ_SYSTEM:
            self.reads += 1
            if self.fail:
                from app.connectors.base import ConnectorError
                raise ConnectorError("hỏng")
            return {"checklist": ["MUC-BANG-KIEM-777"], "style": ""}
        return super().complete_json(system, user, timeout=timeout)


def _run(conn, tmp_path, model):
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path)
    production.run(cfg, conn, job_id, log=quiet,
                   hooks=hooks(model) | {"transcribe": music_only, "describe_frames": fake_describer([])})
    from app import jobs
    return production.load_state(jobs.get_job(conn, job_id))


@needs_ffmpeg
def test_rules_stage_reads_then_script_follows_checklist(conn, tmp_path):
    add(conn, "Giọng", "rule", "QUY-TAC-RIENG-12345")
    model = Reading()
    state = _run(conn, tmp_path, model)
    assert model.reads == 1 and state["stages"]["rules"]["status"] == "done"
    assert "1 quy tắc" in state["stages"]["rules"]["detail"]
    assert "MUC-BANG-KIEM-777" in model.scripts[0] and "QUY-TAC-RIENG-12345" in model.scripts[0]


@needs_ffmpeg
def test_rules_stage_skipped_without_library_and_no_model_call(conn, tmp_path):
    model = Reading()
    state = _run(conn, tmp_path, model)
    assert model.reads == 0 and state["stages"]["rules"]["status"] == "skipped"


@needs_ffmpeg
def test_rules_stage_falls_back_to_raw_rules_when_reading_fails(conn, tmp_path):
    add(conn, "Giọng", "rule", "QUY-TAC-RIENG-12345")
    model = Reading(fail=True)
    state = _run(conn, tmp_path, model)
    assert state["stages"]["rules"]["status"] == "done" and "script" in state
    assert "QUY-TAC-RIENG-12345" in model.scripts[0] and "BẢNG KIỂM" not in model.scripts[0]
