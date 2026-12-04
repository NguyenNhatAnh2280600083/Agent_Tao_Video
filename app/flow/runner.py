"""Quy trình Flow cho từng cảnh: kiểm tra không tốn credit, tạo, tiếp tục, nhập clip thủ công.

Quy tắc credit:
- check_scene đi tới trước nút tạo, đọc chi phí, chụp màn hình, KHÔNG bấm.
- generate_scene chỉ chạy khi có một lần kiểm tra còn mới, khớp đúng selector + thiết lập + prompt,
  chưa được dùng cho lần tạo nào, và người dùng đã cho phép mức credit tối đa.
- Mỗi lần kiểm tra chỉ mở khóa đúng MỘT lần bấm tạo.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import attempts, genconfig, jobs, scenes
from ..db import get_state, log_event, now, set_state, transaction
from .driver import FlowDriver, config_mismatches, verify_attempt
from .errors import FlowPause
from .selectors import Selectors

CHECK_MAX_AGE_MINUTES = 60
scene_settings = scenes.settings_of


def job_dir(cfg, job_id: str) -> Path:
    return cfg.data_dir / "jobs" / job_id


def _selectors(cfg) -> Selectors:
    return Selectors(cfg.path(cfg.flow["selectors_file"]))


def _screenshot(page, target: Path) -> str | None:
    from .browser import capture_page
    try:
        return str(target / "screen.png") if capture_page(page, target) else None
    except Exception:
        return None


def _pause(cfg, conn, job_id: str, driver: FlowDriver, pause: FlowPause, log):
    step = pause.step or driver.current_step
    shot = _screenshot(driver.page, job_dir(cfg, job_id) / "screens" / f"pause_{datetime.now():%Y%m%d-%H%M%S}")
    jobs.set_status(conn, job_id, "NEEDS_USER", step=step, error_code=pause.code, error_message=str(pause))
    log(f"\nDỪNG ở bước: {step}\nMã: {pause.code}\nChi tiết: {pause}\nBạn cần: {pause.user_action}")
    log(f"Các bước đã qua: {', '.join(driver.passed) or '(chưa có)'}")
    if shot:
        log(f"Ảnh chụp lúc dừng: {shot}")


SESSION_NOTE = "Đã đăng nhập (thấy giao diện tạo của Flow)"


def apply_config(driver: FlowDriver, conn, config: dict, log) -> tuple[dict, dict]:
    """Đặt cấu hình lên Flow rồi ĐỌC LẠI và so sánh. Trả về (thiết lập đã đặt, cấu hình đọc lại).

    Không chọn được model: KHÔNG tạo bằng model đang chọn sẵn. Chỉ đổi sang model dự phòng khi người dùng đã bật
    và model đó được xác minh hỗ trợ đúng thời lượng, độ phân giải, tỉ lệ, số kết quả, chế độ tạo.
    """
    found = genconfig.problems(conn, config)
    if found["errors"]:
        raise FlowPause("CONFIG_INVALID", " ".join(e["message"] for e in found["errors"]))
    settings = genconfig.flow_settings(config)
    try:
        driver.apply_settings(settings)          # gồm cả chọn chế độ Video; bảng cài đặt còn mở
    except FlowPause as pause:
        if pause.code != "MODEL_UNAVAILABLE":
            raise
        usable, reason = genconfig.fallback_usable(conn, config)
        if not usable:
            raise FlowPause("MODEL_UNAVAILABLE", f"{pause} {reason}") from pause
        log(f"[Flow] Không chọn được '{settings['model']}'. Đổi sang model dự phòng đã được cho phép: "
            f"'{config['fallback_model']}' (giữ nguyên thời lượng, độ phân giải, tỉ lệ, số kết quả).")
        settings = {**settings, "model": config["fallback_model"]}
        driver.apply_settings(settings)
    actual = driver.read_actual()
    wrong = config_mismatches(settings, actual)
    if wrong:
        raise FlowPause("CONFIG_MISMATCH", "Cấu hình đọc lại trên Flow khác yêu cầu: " + "; ".join(wrong) + ".")
    return settings, actual


def _prepare_screen(driver: FlowDriver, cfg, conn, job_id: str, scene: dict, log):
    driver.open_flow(cfg.flow["url"])
    driver.open_project(job_id)
    if scene.get("reference_image"):
        image = Path(scene["reference_image"])
        if not image.is_file():
            raise FlowPause("REFERENCE_MISSING", f"Không thấy file ảnh tham chiếu: {image}")
        driver.attach_reference(image)          # gắn trước khi đọc chi phí để chi phí tính cả ảnh
    settings, actual = apply_config(driver, conn, scenes.config_of(scene), log)
    cost, snippets = driver.read_credit_cost()   # chi phí nằm trong bảng cài đặt
    driver.close_settings(settings)          # đóng bảng và đối chiếu dòng tóm tắt trên nút
    driver.fill_prompt(scene["prompt"])
    if scene.get("reference_image") and len(driver._chips()) != 1:   # điền prompt không được làm rơi ảnh
        raise FlowPause("REFERENCE_ATTACH_FAILED", "Sau khi điền prompt, ô prompt không còn đúng 1 ảnh tham chiếu.")
    return cost, snippets, settings, actual


def config_hash(scene: dict) -> str:
    """Lần kiểm tra gắn với prompt + TOÀN BỘ cấu hình hiệu lực (đổi bất kỳ giá trị nào là phải kiểm tra lại)."""
    config = scenes.config_of(scene)
    if scene.get("reference_image"):   # đổi ảnh tham chiếu (nội dung file) là phải kiểm tra lại
        try:
            digest = hashlib.sha256(Path(scene["reference_image"]).read_bytes()).hexdigest()
        except OSError:
            digest = "missing"
        config = {**config, "reference_image_sha256": digest}
    return attempts.prompt_hash(scene["prompt"], config)


# ---------- lần kiểm tra ----------
def latest_check(conn, job_id: str, scene_id: str):
    return conn.execute("SELECT * FROM flow_checks WHERE job_id=? AND scene_id=? ORDER BY at DESC LIMIT 1",
                        (job_id, scene_id)).fetchone()


def check_problem(check, selectors: Selectors, scene: dict) -> str | None:
    """Trả về lý do lần kiểm tra không dùng được, hoặc None nếu hợp lệ."""
    if check is None:
        return "Chưa có lần kiểm tra (không tốn credit) cho cảnh này."
    if check["used_by_attempt"]:
        return "Lần kiểm tra gần nhất đã được dùng cho một lần tạo. Hãy kiểm tra lại."
    if check["selectors_digest"] != selectors.digest:
        return "Bộ selector đã thay đổi sau lần kiểm tra."
    if check["prompt_hash"] != config_hash(scene):
        return "Prompt hoặc cấu hình tạo video đã thay đổi sau lần kiểm tra."
    age = datetime.now(timezone.utc) - datetime.fromisoformat(check["at"])
    if age > timedelta(minutes=CHECK_MAX_AGE_MINUTES):
        return f"Lần kiểm tra đã quá {CHECK_MAX_AGE_MINUTES} phút."
    return None


def check_scene(cfg, conn, page, job_id: str, scene_id: str, *, log=print) -> dict | None:
    """Đi qua mọi bước tới trước nút tạo. KHÔNG bấm tạo, không tốn credit."""
    scene = scenes.get_scene(conn, job_id, scene_id)
    selectors = _selectors(cfg)
    driver = FlowDriver(page, selectors, conn, cfg.flow, log=log)
    jobs.start_running(conn, job_id, f"kiểm tra {scene_id}")
    try:
        cost, snippets, settings, actual = _prepare_screen(driver, cfg, conn, job_id, scene, log)
        driver.locate_generate()
    except FlowPause as pause:
        _pause(cfg, conn, job_id, driver, pause, log)
        return None
    shot = _screenshot(page, job_dir(cfg, job_id) / "screens" / f"check_{scene_id}_{datetime.now():%Y%m%d-%H%M%S}")
    config = scenes.config_of(scene)
    result = {
        "check_id": f"chk_{uuid.uuid4().hex[:12]}", "at": now(), "job_id": job_id, "scene_id": scene_id,
        "selectors_digest": selectors.digest, "settings": settings, "config": config, "actual": actual,
        "passed_steps": driver.passed, "credit_cost_read": cost, "credit_text": snippets, "screenshot": shot,
    }
    with transaction(conn):
        conn.execute(
            "INSERT INTO flow_checks(check_id, job_id, scene_id, at, selectors_digest, prompt_hash, settings_json, "
            "credit_cost, credit_text, passed_steps_json, screenshot, config_json, actual_json, session_note, "
            "flow_project_url) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (result["check_id"], job_id, scene_id, result["at"], selectors.digest, config_hash(scene),
             json.dumps(settings, ensure_ascii=False, sort_keys=True), cost, " | ".join(snippets),
             json.dumps(driver.passed, ensure_ascii=False), shot,
             json.dumps(config, ensure_ascii=False, sort_keys=True), json.dumps(actual, ensure_ascii=False),
             SESSION_NOTE, page.url))
        log_event(conn, "flow_check_passed", job_id=job_id, detail=f"{scene_id} cost={cost}")
    jobs.set_status(conn, job_id, "PAUSED", step=f"{scene_id}: chờ người dùng cho phép dùng credit")
    log("\nKiểm tra ĐẠT tới trước nút tạo. Chưa bấm tạo, chưa dùng credit.")
    log(f"Cấu hình yêu cầu: {genconfig.describe(config)}")
    log(f"Đọc lại trên Flow: {actual}")
    limit = config.get("credit_limit")
    if limit and cost is not None and cost > limit:
        log(f"LƯU Ý: chi phí {cost} lớn hơn giới hạn credit của cấu hình ({limit}); lần tạo sẽ bị chặn.")
    log(f"Chi phí đọc được: {cost if cost is not None else 'KHÔNG ĐỌC ĐƯỢC'} | văn bản: {snippets}")
    log(f"HÃY MỞ ẢNH và tự đối chiếu model, tỉ lệ, thời lượng, số kết quả: {shot}")
    return result


# ---------- lần tạo thật ----------
def generate_scene(cfg, conn, page, job_id: str, scene_id: str, *, allow_credits: int,
                   assume_cost: int | None = None, approved_check_id: str | None = None,
                   log=print) -> dict | None:
    """Tạo THẬT một cảnh. Chỉ chạy khi người dùng đã cho phép mức credit tối đa.

    approved_check_id: lần kiểm tra mà người dùng đã xem (chi phí + ảnh) khi bấm cho phép.
    """
    scene = scenes.get_scene(conn, job_id, scene_id)
    selectors = _selectors(cfg)
    check = latest_check(conn, job_id, scene_id)
    problem = check_problem(check, selectors, scene)
    if not problem and approved_check_id and check["check_id"] != approved_check_id:
        problem = "Lần kiểm tra bạn đã duyệt không còn là lần mới nhất."
    if problem:
        log(f"{problem} Hãy chạy kiểm tra (không tốn credit) trước.")
        return None
    existing = attempts.open_attempt(conn, job_id, scene_id)
    if existing:
        log(f"Cảnh đang có lần tạo {existing['generation_attempt_id']} ({existing['status']}). "
            "Dùng 'tiếp tục' hoặc xác nhận thủ công; không gửi lại.")
        return None
    done = attempts.verified_attempt(conn, job_id, scene_id)
    if done:
        log(f"Cảnh đã có clip đạt kiểm tra: {done['output_file']}. Muốn tạo lại thì bấm 'bỏ clip này' trước.")
        return None

    driver = FlowDriver(page, selectors, conn, cfg.flow, log=log)
    jobs.start_running(conn, job_id, f"tạo {scene_id}")
    try:
        cost, snippets, settings, actual = _prepare_screen(driver, cfg, conn, job_id, scene, log)
        if json.loads(check["settings_json"]) != settings:
            raise FlowPause("CHECK_MISMATCH", "Thiết lập đặt trên Flow lần này khác lúc kiểm tra "
                            f"({json.loads(check['settings_json'])} → {settings}).")
        button = driver.locate_generate()
        source = "read_from_ui"
        if cost is None:
            if assume_cost is None:
                raise FlowPause("CREDIT_UNREADABLE")
            cost, source = assume_cost, "assumed_by_user"
        if check["credit_cost"] is not None and cost != check["credit_cost"]:
            raise FlowPause("CREDIT_CHANGED", f"Chi phí lúc kiểm tra là {check['credit_cost']}, bây giờ là {cost}.")
        if cost > allow_credits:
            raise FlowPause("CREDIT_OVER_LIMIT", f"Chi phí {cost} > mức cho phép {allow_credits}.")
        limit = scene.get("credit_limit")
        if limit and cost > limit:
            raise FlowPause("CREDIT_OVER_LIMIT",
                            f"Chi phí {cost} > giới hạn credit mỗi lần tạo trong cấu hình ({limit}).")
        try:
            attempt_id = attempts.prepare(
                conn, job_id, scene_id, scene["prompt"], settings, credits=cost,
                credit_source=source, credit_text=" | ".join(snippets), flow_project_url=page.url,
                requested_config=scenes.config_of(scene), actual_config=actual, check_id=check["check_id"],
                max_scene_attempts=1 + int(scene.get("retries") or 0))
        except attempts.AttemptError as exc:
            raise FlowPause(exc.code, str(exc)) from exc
        conn.execute("UPDATE flow_checks SET used_by_attempt=? WHERE check_id=?", (attempt_id, check["check_id"]))
        log(f"Chi phí: {cost} credit ({source}). Lần tạo: {attempt_id}")
        ref = driver.submit(attempt_id, button)
        return _finish(cfg, conn, driver, job_id, attempt_id, ref, log)
    except FlowPause as pause:
        _pause(cfg, conn, job_id, driver, pause, log)
        return None


def flow_resume(cfg, conn, page, attempt_id: str, *, log=print) -> dict | None:
    """Theo dõi và tải một lần tạo đã gửi. Không bao giờ bấm tạo."""
    row = attempts.get_attempt(conn, attempt_id)
    if row["status"] == "DOWNLOADED":
        return _report(cfg, conn, row["job_id"], attempt_id, log)
    if row["status"] not in ("SUBMITTED", "GENERATING", "READY", "UNKNOWN"):
        log(f"Lần tạo đang ở trạng thái {row['status']}, không có gì để tiếp tục.")
        return None
    job_id = row["job_id"]
    if not row["flow_project_url"]:
        log("Không có địa chỉ dự án để mở lại.")
        return None
    driver = FlowDriver(page, _selectors(cfg), conn, cfg.flow, log=log)
    jobs.start_running(conn, job_id, "tiếp tục lần tạo")
    try:
        driver.open_flow(row["flow_project_url"])
        ref = driver.reconcile(attempt_id)
        return _finish(cfg, conn, driver, job_id, attempt_id, ref, log)
    except FlowPause as pause:
        _pause(cfg, conn, job_id, driver, pause, log)
        return None


def _finish(cfg, conn, driver: FlowDriver, job_id: str, attempt_id: str, ref: str | None, log) -> dict:
    ref = driver.monitor(attempt_id, ref)    # ref có thể chưa có khi ô mới còn đang tạo
    row = attempts.get_attempt(conn, attempt_id)
    settings = json.loads(row["settings_json"])
    stem = job_dir(cfg, job_id) / "clips" / f"{row['scene_id']}_{attempt_id}"
    driver.download(attempt_id, ref, stem, settings.get("resolution"))
    return _report(cfg, conn, job_id, attempt_id, log)


def _report(cfg, conn, job_id: str, attempt_id: str, log) -> dict:
    report = verify_attempt(conn, attempt_id, job_dir(cfg, job_id) / "reports")
    passed = report["passed_automatic_checks"]
    job = jobs.get_job(conn, job_id)
    if job["status"] != "RUNNING":
        jobs.start_running(conn, job_id, "kiểm tra file")
    if passed and job["job_kind"] == "flow_test":
        jobs.set_status(conn, job_id, "COMPLETED", step="đã tải và kiểm tra clip thử")
    elif passed:
        jobs.set_status(conn, job_id, "PAUSED", step="đã tải và kiểm tra clip")
    else:
        jobs.set_status(conn, job_id, "NEEDS_USER", step="kiểm tra file", error_code="QC_FAILED",
                        error_message="; ".join(report["errors"])[:300])
    log(f"\nFile: {report['file']}")
    log(f"Kiểm tra tự động: {'ĐẠT' if passed else 'KHÔNG ĐẠT'} {report['errors']}")
    log(f"Thông số: {report['info']}")
    log("Vẫn cần người xem để duyệt nội dung.")
    return report


def reject_clip(conn, attempt_id: str, reason: str = "Người dùng muốn tạo lại") -> None:
    """Đánh dấu clip đã đạt là bị bỏ để cho phép tạo lại. KHÔNG xóa file."""
    attempts.transition(conn, attempt_id, "REJECTED", error_code="USER_REJECTED", error_message=reason)


# ---------- nhập clip thủ công ----------
def import_clip(cfg, conn, source: Path, *, job_id: str | None = None, scene_id: str | None = None,
                attempt_id: str | None = None, credits: int = 0, log=print):
    """Người dùng tự tạo/tải clip trên Flow rồi gắn file vào cảnh."""
    source = Path(source)
    if not source.is_file() or source.suffix.lower() not in {".mp4", ".webm", ".mov"}:
        log("File không tồn tại hoặc không phải .mp4/.webm/.mov.")
        return None
    note = {"error_code": "MANUAL_IMPORT", "error_message": "Clip do người dùng nhập thủ công."}
    if attempt_id is None:
        if job_id is None:
            job_id, scene_id = ensure_test_job(cfg, conn)
        scene = scenes.get_scene(conn, job_id, scene_id)
        attempt_id = attempts.prepare(conn, job_id, scene_id, scene["prompt"], scene_settings(scene),
                                      credits=credits, credit_source="manual_external",
                                      requested_config=scenes.config_of(scene))
        attempts.transition(conn, attempt_id, "SUBMITTING", **note)
        attempts.transition(conn, attempt_id, "SUBMITTED", **note)
    row = attempts.get_attempt(conn, attempt_id)
    if row["status"] not in ("UNKNOWN", "SUBMITTED", "GENERATING", "READY"):
        log(f"Lần tạo đang ở trạng thái {row['status']}, không gắn file được.")
        return None
    job_id = row["job_id"]
    target = job_dir(cfg, job_id) / "clips" / f"{row['scene_id']}_{attempt_id}{source.suffix.lower()}"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    if row["status"] != "READY":
        attempts.transition(conn, attempt_id, "READY", **note)
    attempts.transition(conn, attempt_id, "DOWNLOADED", output_file=str(target), **note)
    log_event(conn, "manual_import", job_id=job_id, attempt_id=attempt_id, detail=source.name)
    return _report(cfg, conn, job_id, attempt_id, log)


# ---------- công việc thử Mốc 1 (dùng cảnh trong config) ----------
def ensure_test_job(cfg, conn) -> tuple[str, str]:
    job_id = jobs.get_or_create_flow_test_job(conn, cfg.limits, genconfig.get_default(conn, cfg)["values"])
    scenes.ensure_scene(conn, job_id, cfg.test_scene)
    return job_id, cfg.test_scene["scene_id"]


def flow_check(cfg, conn, page, *, log=print) -> dict | None:
    job_id, scene_id = ensure_test_job(cfg, conn)
    return check_scene(cfg, conn, page, job_id, scene_id, log=log)


def flow_test(cfg, conn, page, *, allow_credits: int, assume_cost: int | None = None, log=print) -> dict | None:
    job_id, scene_id = ensure_test_job(cfg, conn)
    return generate_scene(cfg, conn, page, job_id, scene_id, allow_credits=allow_credits,
                          assume_cost=assume_cost, log=log)


# ---------- đồng bộ lựa chọn và kiểm tra cấu hình (KHÔNG điền prompt, KHÔNG bấm tạo) ----------
def _scratch_project(driver: FlowDriver, conn):
    """Một dự án riêng chỉ dùng để đọc bảng cài đặt; tạo một lần rồi dùng lại."""
    driver._step("mở dự án dùng để đọc cài đặt")
    saved = get_state(conn, "flow_sync_project_url")
    if saved:
        driver.page.goto(saved, wait_until="domcontentloaded")
        if driver.wait_project():
            driver._done()
            return
        driver.log(f"[Flow] Dự án đọc cài đặt không còn trên Flow (trang 404) — tạo dự án mới.")
        driver.page.goto(driver.home_url(saved), wait_until="domcontentloaded")
    url = driver.new_project()
    with transaction(conn):
        set_state(conn, "flow_sync_project_url", url)
    if not driver.wait_project():
        raise FlowPause("UI_ERROR", "Dự án Flow vừa tạo không mở được (Flow báo trang 404).")
    driver._done()


def _close_panel(driver: FlowDriver):
    try:
        if driver._settings_open():
            driver.page.keyboard.press("Escape")
    except Exception:
        pass


def sync_options(cfg, conn, page, *, log=print) -> dict:
    """Đọc danh sách model và các lựa chọn từ giao diện Flow rồi lưu danh mục. Không bấm tạo."""
    driver = FlowDriver(page, _selectors(cfg), conn, cfg.flow, log=log)
    try:
        driver.open_flow(cfg.flow["url"])
        _scratch_project(driver, conn)
        models = driver.read_options()
        _close_panel(driver)
    except FlowPause as pause:
        log(f"\nDỪNG ở bước: {driver.current_step}\nMã: {pause.code}\nChi tiết: {pause}\nBạn cần: {pause.user_action}")
        info = {"at": now(), "code": pause.code, "message": str(pause), "step": driver.current_step,
                "user_action": pause.user_action}
        with transaction(conn):
            set_state(conn, "catalog_sync_error", json.dumps(info, ensure_ascii=False))
        return {"ok": False, **info}
    store = genconfig.store_sync(conn, models, note=f"Đọc từ giao diện Flow ({SESSION_NOTE.lower()})")
    with transaction(conn):
        set_state(conn, "catalog_sync_error", "")
    log(f"\nĐã đồng bộ {len(models)} model từ Flow. Không điền prompt, không bấm tạo, không dùng credit.")
    return {"ok": True, "models": [m["display_name"] for m in models], "synced_at": store.get("synced_at")}


def config_check(cfg, conn, page, values: dict, *, log=print) -> dict:
    """Đặt cấu hình lên bảng cài đặt, đọc lại, đọc chi phí. Không điền prompt, không bấm tạo."""
    driver = FlowDriver(page, _selectors(cfg), conn, cfg.flow, log=log)
    result = {"at": now(), "requested": genconfig.flow_settings(values), "applied": None, "actual": None,
              "mismatches": [], "credit_cost": None, "credit_text": "", "session": None, "ok": False,
              "code": None, "message": ""}
    try:
        driver.open_flow(cfg.flow["url"])
        result["session"] = SESSION_NOTE
        _scratch_project(driver, conn)
        settings, actual = apply_config(driver, conn, values, log)
        result["applied"], result["actual"] = settings, actual
        cost, snippets = driver.read_credit_cost()
        result["credit_cost"], result["credit_text"] = cost, " | ".join(snippets)[:300]
        _close_panel(driver)
        result["ok"] = True
        result["message"] = "Cấu hình đọc lại trên Flow khớp yêu cầu."
        if settings.get("model") != result["requested"].get("model"):
            result["message"] += f" Đã dùng model dự phòng '{settings['model']}'."
        if cost is None:
            result["message"] += " Không đọc được chi phí (không coi là 0)."
    except FlowPause as pause:
        result.update(code=pause.code, message=str(pause), user_action=pause.user_action, step=driver.current_step)
        if pause.code not in ("LOGIN_REQUIRED", "CAPTCHA", "BLOCKED", "LOGIN_BLOCKED_BY_GOOGLE"):
            try:
                result["actual"] = driver.read_actual()
                result["mismatches"] = config_mismatches(result["requested"], result["actual"])
            except Exception:
                pass
            _close_panel(driver)
    with transaction(conn):
        set_state(conn, "gen_config_last_check", json.dumps(result, ensure_ascii=False))
        log_event(conn, "gen_config_checked", detail=f"ok={result['ok']} {result.get('code') or ''}")
    log(("\nKIỂM TRA CẤU HÌNH ĐẠT. " if result["ok"] else f"\nKIỂM TRA CẤU HÌNH KHÔNG ĐẠT ({result['code']}): ")
        + result["message"] + " Không điền prompt, không bấm tạo.")
    return result
