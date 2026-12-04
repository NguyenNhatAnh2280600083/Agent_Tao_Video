"""Cấu hình model tạo video: lưu mặc định, kế thừa công việc → cảnh, đối chiếu danh mục, dự phòng, API web.

Phần cuối chạy đồng bộ/kiểm tra cấu hình trên TRANG GIẢ LẬP (tests/mock_flow): đó là kiểm thử MOCK, chứng minh
logic (không bấm tạo, đọc lại, dừng khi thiếu model) chứ KHÔNG chứng minh selector đúng với Google Flow thật.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import attempts, db, genconfig, jobs, scenes
from app.flow import runner
from app.flow.browser import first_page, flow_context

from .conftest import make_config, needs_ffmpeg
from .test_flow_mock import clicks, mock_server, needs_chrome, quiet  # noqa: F401 (fixture dùng chung)
from .test_web import TOKEN, build, post


def cap(values: dict, complete=True, **extra) -> dict:
    return {"values": {str(k): v for k, v in values.items()}, "complete": complete, **extra}


S, U = "supported", "unsupported"
CATALOG = [
    {"display_name": "Omni 1.2 Flash", "capabilities": {
        "resolution": cap({"360p": S, "720p": S}), "aspect_ratio": cap({"9:16": S, "16:9": S}),
        "outputs": cap({1: S, 2: S}),
        "duration_seconds": cap({d: S for d in range(3, 16)}, by_resolution={"360p": list(range(3, 11)),
                                                                             "720p": list(range(3, 16))})}},
    {"display_name": "Veo 3.1 - Lite", "capabilities": {
        "resolution": cap({"360p": U, "720p": S}), "aspect_ratio": cap({"9:16": S, "16:9": S}),
        "outputs": cap({1: S, 2: S}),
        "duration_seconds": cap({4: S, 6: S, 8: S}, by_resolution={"720p": [4, 6, 8]})}},
    {"display_name": "Omni 1.1 Flash", "note": "Sẽ ngừng hoạt động", "capabilities": {
        "resolution": cap({"360p": S, "720p": S}), "aspect_ratio": cap({"9:16": S}),
        "outputs": cap({1: S}), "duration_seconds": cap({d: S for d in range(4, 9)})}},
]


def base_values(**kw) -> dict:
    v = {"provider": "google_flow", "model": "Omni 1.2 Flash", "compose": None, "resolution": "360p",
         "duration_seconds": 4, "aspect_ratio": "9:16", "outputs": 1, "expect_audio": True,
         "fallback_model": None, "credit_limit": None, "retries": 1}
    v.update(kw)
    return v


@pytest.fixture
def cfg(tmp_path):
    return make_config(tmp_path / "data")


def new_job(conn, cfg, values=None, custom=False) -> str:
    return jobs.get_or_create_flow_test_job(conn, cfg.limits, values or base_values()) if not custom else None


# ---------- mặc định + bản chụp ----------
def test_default_persists_across_restart(cfg):
    conn = db.connect(cfg.db_path)
    assert genconfig.get_default(conn, cfg)["source"] == "config.toml"
    genconfig.save_default(conn, base_values(resolution="720p", duration_seconds=8, retries=2))
    conn.close()
    conn = db.connect(cfg.db_path)                       # "khởi động lại"
    saved = genconfig.get_default(conn, cfg)
    assert saved["source"] == "saved" and saved["values"]["resolution"] == "720p" and saved["values"]["retries"] == 2


def test_job_keeps_snapshot_when_default_changes(conn, cfg):
    job_id = new_job(conn, cfg, base_values())
    scenes.ensure_scene(conn, job_id, {"scene_id": "s1", "prompt": "p"})
    genconfig.save_default(conn, base_values(resolution="720p", duration_seconds=8))
    scene = scenes.get_scene(conn, job_id, "s1")
    assert scene["config"]["values"]["resolution"] == "360p"
    assert set(scene["config"]["sources"].values()) == {"default"}


# ---------- kế thừa ----------
def test_scene_override_and_back_to_inherit(conn, cfg):
    job_id = new_job(conn, cfg)
    scenes.ensure_scene(conn, job_id, {"scene_id": "s1", "prompt": "p"})
    scenes.set_override(conn, job_id, "s1", {"duration_seconds": 6})
    scene = scenes.get_scene(conn, job_id, "s1")
    assert scene["config"]["values"]["duration_seconds"] == 6
    assert scene["config"]["sources"]["duration_seconds"] == "scene"
    assert scene["config"]["sources"]["model"] == "default"
    scenes.set_override(conn, job_id, "s1", {})
    scene = scenes.get_scene(conn, job_id, "s1")
    assert scene["config"]["values"]["duration_seconds"] == 4 and "scene" not in scene["config"]["sources"].values()


def test_override_rejects_unknown_or_bad_values(conn, cfg):
    job_id = new_job(conn, cfg)
    scenes.ensure_scene(conn, job_id, {"scene_id": "s1", "prompt": "p"})
    for bad in ({"provider": "x"}, {"duration_seconds": "4"}, {"outputs": 9}, {"foo": 1}):
        with pytest.raises(scenes.SceneError):
            scenes.set_override(conn, job_id, "s1", bad)


# ---------- đổi model: giữ giá trị, báo giá trị không hợp lệ, không tự đổi ----------
def test_model_change_flags_invalid_values(conn):
    genconfig.store_sync(conn, CATALOG)
    ok = genconfig.problems(conn, base_values())
    assert ok["errors"] == [] and ok["unverified"] == []
    veo = base_values(model="Veo 3.1 - Lite")              # giữ 360p / 4 giây từ model cũ
    found = genconfig.problems(conn, veo)
    assert [e["field"] for e in found["errors"]] == ["resolution"]
    veo = base_values(model="Veo 3.1 - Lite", resolution="720p", duration_seconds=5)
    found = genconfig.problems(conn, veo)
    assert [e["field"] for e in found["errors"]] == ["duration_seconds"] and "4, 6, 8" in found["errors"][0]["message"]
    assert genconfig.problems(conn, base_values(model="Veo 3.1 - Lite", resolution="720p", duration_seconds=8))["errors"] == []
    # Omni 1.2 Flash: 360p tối đa 10 giây, 720p tới 15 giây.
    assert genconfig.problems(conn, base_values(duration_seconds=12))["errors"][0]["field"] == "duration_seconds"
    assert genconfig.problems(conn, base_values(resolution="720p", duration_seconds=12))["errors"] == []
    with pytest.raises(genconfig.ConfigError):
        genconfig.require_valid(conn, base_values(duration_seconds=12))


def test_unknown_capability_is_unverified_not_supported(conn):
    assert genconfig.problems(conn, base_values())["unverified"]           # chưa đồng bộ → chưa xác minh
    genconfig.store_sync(conn, [{"display_name": "Omni 1.2 Flash",
                                 "capabilities": {"resolution": cap({"360p": S}, complete=False)}}])
    found = genconfig.problems(conn, base_values(resolution="720p"))
    assert found["errors"] == [] and any(u["field"] == "resolution" for u in found["unverified"])


def test_model_missing_after_sync_is_warned(conn):
    genconfig.store_sync(conn, CATALOG)
    assert any("ngừng" in w["message"] for w in genconfig.problems(conn, base_values(model="Omni 1.1 Flash"))["warnings"])
    genconfig.store_sync(conn, CATALOG[:1])
    found = genconfig.problems(conn, base_values(model="Veo 3.1 - Lite", resolution="720p", duration_seconds=8))
    assert any("lần đồng bộ" in w["message"] for w in found["warnings"])


# ---------- model dự phòng ----------
def test_fallback_rules(conn):
    genconfig.store_sync(conn, CATALOG)
    assert genconfig.fallback_usable(conn, base_values())[0] is False                       # mặc định tắt
    assert genconfig.fallback_usable(conn, base_values(fallback_model="Veo 3.1 - Lite"))[0] is False  # 360p
    v = base_values(model="Omni 1.2 Flash", resolution="720p", duration_seconds=8, fallback_model="Veo 3.1 - Lite")
    assert genconfig.fallback_usable(conn, v) == (True, "")
    assert genconfig.fallback_usable(conn, {**v, "duration_seconds": 5})[0] is False        # phải đổi thời lượng
    assert genconfig.fallback_usable(conn, {**v, "fallback_model": "Không có"})[0] is False
    with pytest.raises(genconfig.ConfigError):
        genconfig.normalize(base_values(fallback_model="Omni 1.2 Flash"))                 # trùng model chính


# ---------- lần kiểm tra gắn với cấu hình ----------
def test_config_change_invalidates_check_hash(conn, cfg):
    job_id = new_job(conn, cfg)
    scenes.ensure_scene(conn, job_id, {"scene_id": "s1", "prompt": "p"})
    before = runner.config_hash(scenes.get_scene(conn, job_id, "s1"))
    scenes.set_override(conn, job_id, "s1", {"retries": 0})                 # kể cả trường không gửi lên Flow
    after = runner.config_hash(scenes.get_scene(conn, job_id, "s1"))
    assert before != after
    scenes.set_override(conn, job_id, "s1", {})
    assert runner.config_hash(scenes.get_scene(conn, job_id, "s1")) == before


# ---------- áp dụng cấu hình mới cho công việc đã có ----------
def _attempt(conn, job_id, scene_id, status):
    scene = scenes.get_scene(conn, job_id, scene_id)
    attempt_id = f"att_{scene_id}"
    stamp = db.now()
    conn.execute(
        "INSERT INTO generation_attempts(generation_attempt_id, job_id, scene_id, prompt_hash, prompt_text, "
        "settings_json, status, estimated_credits, credit_source, requested_config_json, actual_config_json, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (attempt_id, job_id, scene_id, "h", scene["prompt"], json.dumps(scenes.settings_of(scene)), status, 4,
         "read_from_ui", json.dumps(scene["config"]["values"]), json.dumps({"resolution": "360p"}), stamp, stamp))
    return attempt_id


def test_apply_job_config_changes_only_unsubmitted_scenes(conn, cfg):
    job_id = new_job(conn, cfg)
    for sid in ("s1", "s2", "s3"):
        scenes.ensure_scene(conn, job_id, {"scene_id": sid, "prompt": f"p {sid}"})
    scenes.set_override(conn, job_id, "s3", {"aspect_ratio": "16:9"})
    done = _attempt(conn, job_id, "s1", "VERIFIED")
    _attempt(conn, job_id, "s2", "SUBMITTED")
    history = dict(conn.execute("SELECT * FROM generation_attempts WHERE generation_attempt_id=?", (done,)).fetchone())

    out = scenes.apply_job_config(conn, job_id, base_values(resolution="720p", duration_seconds=8), custom=True)
    assert out["changed"] == ["s3"] and {p["scene_id"] for p in out["pinned"]} == {"s1", "s2"}
    assert scenes.get_scene(conn, job_id, "s1")["config"]["values"]["resolution"] == "360p"   # giữ nguyên
    s3 = scenes.get_scene(conn, job_id, "s3")["config"]
    assert s3["values"]["resolution"] == "720p" and s3["values"]["aspect_ratio"] == "16:9"  # ghi đè vẫn giữ
    assert s3["sources"]["resolution"] == "job"
    after = dict(conn.execute("SELECT * FROM generation_attempts WHERE generation_attempt_id=?", (done,)).fetchone())
    assert after == history                                     # lịch sử lần tạo không bị sửa
    assert conn.execute("SELECT COUNT(*) FROM generation_attempts").fetchone()[0] == 2   # không tạo lại


def test_apply_job_config_rejects_invalid(conn, cfg):
    genconfig.store_sync(conn, CATALOG)
    job_id = new_job(conn, cfg)
    with pytest.raises(scenes.SceneError):
        scenes.apply_job_config(conn, job_id, base_values(model="Veo 3.1 - Lite"))


# ---------- API web ----------
@pytest.fixture
def client(tmp_path):
    cfg, app = build(tmp_path)
    with TestClient(app) as c:
        c.cfg = cfg
        yield c


def test_web_gen_config_get_validate_save(client):
    view = client.get("/api/settings/gen-config").json()
    assert view["default"]["source"] == "config.toml" and view["catalog"]["verified"] is False
    assert view["problems"]["unverified"] and view["last_check"] is None
    v = view["default"]["values"]
    bad = post(client, "/api/settings/gen-config/validate", {"values": {**v, "duration_seconds": "x"}})
    assert bad.status_code == 400
    assert post(client, "/api/settings/gen-config/validate", {"values": {**v, "duration_seconds": 6}}).json()["errors"] == []
    saved = post(client, "/api/settings/gen-config", {"values": {**v, "duration_seconds": 6}}).json()
    assert saved["default"]["source"] == "saved" and saved["default"]["values"]["duration_seconds"] == 6
    assert post(client, "/api/settings/gen-config", {"values": {"model": "M"}}).status_code == 400   # thiếu trường


def test_web_save_refuses_unsupported_combo(client):
    with db.connect(client.cfg.db_path) as conn:
        genconfig.store_sync(conn, CATALOG)
    v = client.get("/api/settings/gen-config").json()["default"]["values"]
    res = post(client, "/api/settings/gen-config", {"values": {**v, "model": "Veo 3.1 - Lite"}})
    assert res.status_code == 400 and "360p" in res.json()["detail"]
    assert client.get("/api/settings/gen-config").json()["default"]["source"] == "config.toml"   # không đổi gì


def test_web_sync_and_check_only_enqueue_no_generate_tasks(client):
    assert post(client, "/api/flow/sync-options").status_code == 200
    v = client.get("/api/settings/gen-config").json()["default"]["values"]
    assert post(client, "/api/flow/config-check", {"values": v}).status_code == 200
    kinds = [t["kind"] for t in client.get("/api/tasks").json()["tasks"]]
    assert sorted(kinds) == ["flow_config_check", "flow_sync_options"]
    assert client.get("/api/settings/gen-config").json()["open_tasks"].keys() == {"flow_config_check", "flow_sync_options"}


def test_web_job_snapshot_custom_override_and_apply(client):
    with db.connect(client.cfg.db_path) as conn:
        cfg = client.cfg
        job_id = jobs.get_or_create_flow_test_job(conn, cfg.limits, genconfig.get_default(conn, cfg)["values"])
        scenes.ensure_scene(conn, job_id, {"scene_id": "s1", "prompt": "p"})
    base = f"/api/jobs/{job_id}"
    d = client.get(base).json()
    assert d["job"]["gen_config"]["model"] and d["job"]["gen_config_custom"] is False
    gen = d["scenes"][0]["gen"]
    assert gen["line"] and gen["overridden"] == [] and set(gen["sources"].values()) == {"default"}

    out = post(client, f"{base}/scenes/s1/override", {"override": {"duration_seconds": 6}}).json()
    assert out["ok"] and "kiểm tra lại" in out["note"]
    d = client.get(base).json()
    assert d["scenes"][0]["gen"]["overridden"] == ["duration_seconds"]
    # Sửa prompt (chỉ prompt) giữ nguyên ghi đè.
    assert post(client, f"{base}/scenes", {"scene_id": "s1", "prompt": "prompt mới"}).status_code == 200
    d = client.get(base).json()
    assert d["scenes"][0]["prompt"] == "prompt mới" and d["scenes"][0]["gen"]["overridden"] == ["duration_seconds"]
    # Cảnh mới thêm vào kế thừa cấu hình công việc.
    assert post(client, f"{base}/scenes", {"scene_id": "s2", "prompt": "x"}).status_code == 200
    s2 = next(s for s in client.get(base).json()["scenes"] if s["scene_id"] == "s2")
    assert s2["gen"]["overridden"] == []

    values = {**d["job"]["gen_config"], "resolution": "720p", "duration_seconds": 8}
    out = post(client, f"{base}/config", {"values": values, "custom": True}).json()
    assert set(out["changed"]) == {"s1", "s2"} and out["pinned"] == []
    d = client.get(base).json()
    assert d["job"]["gen_config_custom"] is True
    s1 = next(s for s in d["scenes"] if s["scene_id"] == "s1")
    assert s1["gen"]["values"]["resolution"] == "720p" and s1["gen"]["values"]["duration_seconds"] == 6
    assert post(client, f"{base}/scenes/s1/override", {"override": {}}).json()["ok"]
    s1 = next(s for s in client.get(base).json()["scenes"] if s["scene_id"] == "s1")
    assert s1["gen"]["values"]["duration_seconds"] == 8 and set(s1["gen"]["sources"].values()) == {"job"}


def test_web_create_job_custom_requires_full_valid_config(client):
    res = post(client, "/api/jobs", {"stt": "1", "custom": True})
    assert res.status_code == 400
    res = post(client, "/api/jobs", {"stt": "1", "custom": True, "gen_config": {"model": "M"}})
    assert res.status_code == 400


# ---------- trang Flow giả lập: đồng bộ / kiểm tra cấu hình không bấm tạo ----------
@pytest.fixture
def mock_page(tmp_path, mock_server):
    pages = []

    def start(mode="normal"):
        cfg = make_config(tmp_path / "data", url=f"{mock_server}?mode={mode}")
        ctx = flow_context(tmp_path / f"profile_{len(pages)}", "chrome", headless=True)
        pages.append(ctx)
        return cfg, first_page(ctx.__enter__())

    yield start
    for ctx in pages:
        ctx.__exit__(None, None, None)


@needs_chrome
@needs_ffmpeg
def test_mock_sync_reads_catalog_without_generating(mock_page, conn):
    cfg, page = mock_page()
    out = runner.sync_options(cfg, conn, page, log=quiet)
    assert out["ok"], out
    names = set(out["models"])
    assert {"Omni 1.2 Flash", "Veo 3.1 - Lite"} <= names
    veo = genconfig.find_model(conn, "Veo 3.1 - Lite")
    assert genconfig.capability(veo, "resolution", "720p") == "supported"
    assert genconfig.problems(conn, base_values(model="Veo 3.1 - Lite", resolution="720p", duration_seconds=5))["errors"]
    assert clicks(page) == 0
    assert conn.execute("SELECT COUNT(*) FROM generation_attempts").fetchone()[0] == 0


@needs_chrome
@needs_ffmpeg
def test_mock_config_check_reads_back_without_generating(mock_page, conn):
    cfg, page = mock_page()
    values = base_values(model="Veo 3.1 - Lite", resolution="720p", duration_seconds=8)
    out = runner.config_check(cfg, conn, page, values, log=quiet)
    assert out["ok"], out
    assert out["actual"]["resolution"] == "720p" and out["credit_cost"] == 10
    assert clicks(page) == 0
    assert conn.execute("SELECT COUNT(*) FROM generation_attempts").fetchone()[0] == 0
    assert json.loads(db.get_state(conn, "gen_config_last_check"))["ok"] is True


@needs_chrome
@needs_ffmpeg
def test_mock_missing_model_pauses_unless_fallback_allowed(mock_page, conn):
    cfg, page = mock_page("nomodel")
    values = base_values(model="Veo 3.1 - Lite", resolution="720p", duration_seconds=8)
    out = runner.config_check(cfg, conn, page, values, log=quiet)
    assert out["ok"] is False and out["code"] == "MODEL_UNAVAILABLE"
    assert clicks(page) == 0
    # Có dự phòng nhưng chưa đồng bộ danh mục → không được dùng.
    out = runner.config_check(cfg, conn, page, {**values, "fallback_model": "Omni 1.2 Flash"}, log=quiet)
    assert out["ok"] is False and out["code"] == "MODEL_UNAVAILABLE"
    assert clicks(page) == 0


@needs_chrome
@needs_ffmpeg
def test_mock_duration_buttons_and_missing_duration_control(mock_page, conn):
    """Như Flow thật 30/11/2026: Omni 1.1 Flash chọn thời lượng bằng nút; Veo 3.1 - Lite không có lựa chọn thời lượng.

    Đồng bộ không được dừng giữa chừng; thời lượng không đọc được thì để 'chưa kiểm chứng', không đoán."""
    cfg, page = mock_page("noslider")
    out = runner.sync_options(cfg, conn, page, log=quiet)
    assert out["ok"], out
    assert {"Omni 1.2 Flash", "Omni 1.1 Flash", "Veo 3.1 - Lite"} <= set(out["models"])
    old = genconfig.find_model(conn, "Omni 1.1 Flash")
    dur = old["capabilities"]["duration_seconds"]
    assert dur["complete"] is True and dur["by_resolution"] == {"360p": [4, 6, 8, 10], "720p": [4, 6, 8, 10]}
    assert "other_controls" not in old["capabilities"]
    assert genconfig.capability(old, "duration_seconds", 6) == "supported"
    assert genconfig.capability(old, "duration_seconds", 5) == "unsupported"
    veo = genconfig.find_model(conn, "Veo 3.1 - Lite")
    vdur = veo["capabilities"]["duration_seconds"]
    # Không có nút chọn: chỉ ghi giá trị Flow hiển thị trên dòng tóm tắt, các giá trị khác để "chưa kiểm chứng".
    assert vdur["complete"] is False and vdur["shown_without_slider"] == {"*": [8]}
    assert genconfig.capability(veo, "duration_seconds", 8) == "supported"
    assert genconfig.capability(veo, "duration_seconds", 6) == "unverified"
    assert veo["capabilities"]["resolution"]["values"] == {"720p": "supported"}
    assert "lựa chọn thời lượng" in vdur["note"] and not veo["note"]
    assert genconfig.find_model(conn, "Omni 1.2 Flash")["capabilities"]["duration_seconds"]["complete"] is True
    # Chọn được thời lượng bằng nút và đọc lại đúng.
    values = base_values(model="Omni 1.1 Flash", resolution="720p", duration_seconds=6)
    good = runner.config_check(cfg, conn, page, values, log=quiet)
    assert good["ok"], good
    assert good["actual"]["duration_seconds"] == 6
    # Veo: đúng giá trị Flow hiển thị thì đạt; giá trị khác thì dừng, không đoán.
    veo_ok = runner.config_check(cfg, conn, page, base_values(model="Veo 3.1 - Lite", resolution="720p",
                                                               duration_seconds=8), log=quiet)
    assert veo_ok["ok"], veo_ok
    assert veo_ok["actual"]["resolution"] == "720p" and veo_ok["actual"]["duration_seconds"] == 8
    bad = runner.config_check(cfg, conn, page, base_values(model="Veo 3.1 - Lite", resolution="720p",
                                                            duration_seconds=6), log=quiet)
    assert bad["ok"] is False and bad["code"] == "SETTING_NOT_APPLIED" and "đang hiện 8 giây" in bad["message"]
    assert clicks(page) == 0
    assert conn.execute("SELECT COUNT(*) FROM generation_attempts").fetchone()[0] == 0
