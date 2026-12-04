"""Cảnh của công việc: prompt và cấu hình tạo video sẽ gửi lên Flow.

Giá trị hiệu lực của cảnh = ghi đè của cảnh → cấu hình công việc (bản chụp) → mặc định hệ thống. get_scene() trả về
các giá trị hiệu lực ở dạng phẳng (scene["model"], scene["duration_seconds"]...) nên mã cũ vẫn dùng được, kèm
scene["config"] = {"values", "sources"} và scene["override"].
"""
from __future__ import annotations

import json

from . import attempts, genconfig
from .db import OPEN_ATTEMPT_STATUSES, log_event, now, transaction

SETTING_KEYS = genconfig.FLOW_KEYS


class SceneError(Exception):
    pass


def settings_of(scene: dict) -> dict:
    """Phần gửi lên Flow (và dùng để kiểm tra clip)."""
    return {key: scene.get(key) for key in genconfig.FLOW_KEYS}


def config_of(scene: dict) -> dict:
    """Toàn bộ cấu hình hiệu lực, gồm cả chính sách (dự phòng, giới hạn credit, số lần thử lại)."""
    return {key: scene.get(key) for key in genconfig.KEYS}


def _job(conn, job_id):
    row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
    if row is None:
        raise SceneError(f"Không có công việc {job_id}")
    return row


def _effective(job, row, override=None):
    if override is None:
        override = json.loads(row["override_json"] or "{}")
    legacy = json.loads(row["settings_json"]) if job["gen_config_json"] is None else None
    try:
        return genconfig.effective(job, override, legacy), override
    except genconfig.ConfigError as exc:
        raise SceneError(str(exc)) from exc


def get_scene(conn, job_id: str, scene_id: str) -> dict:
    row = conn.execute("SELECT * FROM scenes WHERE job_id=? AND scene_id=?", (job_id, scene_id)).fetchone()
    if row is None:
        raise SceneError(f"Công việc {job_id} không có cảnh {scene_id}")
    eff, override = _effective(_job(conn, job_id), row)
    ref = row["reference_image"] if "reference_image" in row.keys() else None
    return {"job_id": job_id, "scene_id": scene_id, "position": row["position"], "prompt": row["prompt"],
            **eff["values"], "config": eff, "override": override, "reference_image": ref or None}


def list_scenes(conn, job_id: str) -> list[dict]:
    ids = [r["scene_id"] for r in conn.execute(
        "SELECT scene_id FROM scenes WHERE job_id=? ORDER BY position", (job_id,))]
    return [get_scene(conn, job_id, s) for s in ids]


def _override_from_flat(job, scene: dict) -> dict:
    """Cảnh truyền giá trị phẳng (vd. [test_scene]) → chỉ giữ phần khác cấu hình công việc."""
    base = genconfig.job_config(job) or {}
    return {k: scene[k] for k in genconfig.SCENE_KEYS if k in scene and base.get(k) != scene[k]}


def upsert_scene(conn, job_id: str, scene: dict, position: int = 1, *, override: dict | None = None):
    job = _job(conn, job_id)
    legacy_job = job["gen_config_json"] is None
    if override is None:
        override = scene.get("override")
    if override is None:
        override = {} if legacy_job else _override_from_flat(job, scene)
    try:
        override = genconfig.normalize(override, allowed=genconfig.SCENE_KEYS)
    except genconfig.ConfigError as exc:
        raise SceneError(str(exc)) from exc
    if legacy_job:
        # Công việc cũ: thiết lập gốc nằm ở cảnh và được giữ nguyên; thay đổi mới chỉ nằm ở phần ghi đè.
        row = conn.execute("SELECT settings_json FROM scenes WHERE job_id=? AND scene_id=?",
                           (job_id, scene["scene_id"])).fetchone()
        settings = (json.loads(row["settings_json"]) if row
                    else {k: scene[k] for k in genconfig.FLOW_KEYS if k in scene})
    else:
        eff = genconfig.effective(job, override)
        settings = genconfig.flow_settings(eff["values"])
    stamp = now()
    with transaction(conn):
        conn.execute(
            "INSERT INTO scenes(job_id, scene_id, position, prompt, settings_json, override_json, created_at, "
            "updated_at) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(job_id, scene_id) DO UPDATE SET "
            "position=excluded.position, prompt=excluded.prompt, settings_json=excluded.settings_json, "
            "override_json=excluded.override_json, updated_at=excluded.updated_at",
            (job_id, scene["scene_id"], position, scene["prompt"].strip(),
             json.dumps(settings, ensure_ascii=False, sort_keys=True),
             json.dumps(override, ensure_ascii=False, sort_keys=True), stamp, stamp))
        log_event(conn, "scene_saved", job_id=job_id, detail=scene["scene_id"])


def ensure_scene(conn, job_id: str, scene: dict, position: int = 1):
    """Tạo cảnh nếu chưa có; không ghi đè cảnh người dùng đã sửa."""
    exists = conn.execute("SELECT 1 FROM scenes WHERE job_id=? AND scene_id=?",
                          (job_id, scene["scene_id"])).fetchone()
    if not exists:
        upsert_scene(conn, job_id, scene, position)


def update_prompt(conn, job_id: str, scene_id: str, prompt: str):
    """Chỉ sửa khi cảnh không có lần tạo đang mở (tránh lệch giữa prompt đã gửi và prompt lưu)."""
    prompt = (prompt or "").strip()
    if not prompt:
        raise SceneError("Prompt trống.")
    if attempts.open_attempt(conn, job_id, scene_id):
        raise SceneError("Cảnh đang có lần tạo chưa xong; không sửa prompt lúc này.")
    scene = get_scene(conn, job_id, scene_id)
    scene["prompt"] = prompt
    upsert_scene(conn, job_id, scene, scene["position"], override=scene["override"])


def set_override(conn, job_id: str, scene_id: str, override: dict, *, prompt: str | None = None) -> dict:
    """Ghi đè cấu hình cho riêng cảnh này (override={} = quay lại kế thừa). Trả về kết quả đối chiếu danh mục."""
    if attempts.open_attempt(conn, job_id, scene_id):
        raise SceneError("Cảnh đang có lần tạo chưa xong; không đổi cấu hình lúc này.")
    scene = get_scene(conn, job_id, scene_id)
    row = conn.execute("SELECT * FROM scenes WHERE job_id=? AND scene_id=?", (job_id, scene_id)).fetchone()
    try:
        clean = genconfig.normalize(override, allowed=genconfig.SCENE_KEYS)
        eff, _ = _effective(_job(conn, job_id), row, clean)
        found = genconfig.require_valid(conn, eff["values"])
    except genconfig.ConfigError as exc:
        raise SceneError(str(exc)) from exc
    if prompt is not None:
        if not prompt.strip():
            raise SceneError("Prompt trống.")
        scene["prompt"] = prompt
    upsert_scene(conn, job_id, scene, scene["position"], override=clean)
    return found


def set_reference(conn, job_id: str, scene_id: str, path: str | None):
    """Gắn (hoặc bỏ) ảnh tham chiếu cho cảnh. Không đổi được khi cảnh đã có lần tạo."""
    if attempts.attempts_used(conn, job_id, scene_id):
        raise SceneError("Cảnh đã có lần tạo; không đổi ảnh tham chiếu.")
    with transaction(conn):
        conn.execute("UPDATE scenes SET reference_image=?, updated_at=? WHERE job_id=? AND scene_id=?",
                     (path, now(), job_id, scene_id))


def _pinned_reason(conn, job_id, scene_id):
    marks = ",".join("?" * len(OPEN_ATTEMPT_STATUSES))
    row = conn.execute(
        f"SELECT status FROM generation_attempts WHERE job_id=? AND scene_id=? AND "
        f"(status IN ({marks}) OR status='VERIFIED') ORDER BY created_at DESC LIMIT 1",
        (job_id, scene_id, *OPEN_ATTEMPT_STATUSES)).fetchone()
    if row is None:
        return None
    return "đã có clip đạt" if row["status"] == "VERIFIED" else f"có lần tạo đang mở ({row['status']})"


def apply_job_config(conn, job_id: str, values: dict, *, custom: bool = True) -> dict:
    """Áp dụng cấu hình mới cho một công việc đã có.

    Cảnh đã gửi lên Flow (đang mở) hoặc đã có clip đạt được GHIM bằng ghi đè đúng giá trị đang dùng, nên không bị
    đổi và không bị tạo lại. Chỉ cảnh chưa gửi mới nhận cấu hình mới.
    """
    try:
        clean = genconfig.normalize(values, complete=True)
        found = genconfig.require_valid(conn, clean)
    except genconfig.ConfigError as exc:
        raise SceneError(str(exc)) from exc
    current = list_scenes(conn, job_id)
    pinned, changed = [], []
    with transaction(conn):
        for scene in current:
            reason = _pinned_reason(conn, job_id, scene["scene_id"])
            if reason:
                keep = {k: scene[k] for k in genconfig.SCENE_KEYS}
                pinned.append({"scene_id": scene["scene_id"], "reason": reason})
            else:
                keep = scene["override"]
                changed.append(scene["scene_id"])
            conn.execute("UPDATE scenes SET override_json=?, updated_at=? WHERE job_id=? AND scene_id=?",
                         (json.dumps(keep, ensure_ascii=False, sort_keys=True), now(), job_id, scene["scene_id"]))
        conn.execute("UPDATE jobs SET gen_config_json=?, gen_config_custom=?, updated_at=? WHERE job_id=?",
                     (json.dumps(clean, ensure_ascii=False, sort_keys=True), 1 if custom else 0, now(), job_id))
        log_event(conn, "job_config_applied", job_id=job_id,
                  detail=f"đổi {len(changed)} cảnh, giữ nguyên {len(pinned)} cảnh: " + genconfig.describe(clean))
    # Cập nhật settings_json (bản sao giá trị hiệu lực) cho cảnh vừa đổi.
    for scene_id in changed:
        scene = get_scene(conn, job_id, scene_id)
        upsert_scene(conn, job_id, scene, scene["position"], override=scene["override"])
    return {"changed": changed, "pinned": pinned, **found}
