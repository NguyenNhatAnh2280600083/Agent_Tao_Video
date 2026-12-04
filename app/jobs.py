from __future__ import annotations

import json
import uuid

from .db import log_event, now, transaction

TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"READY", "CANCELLED"},
    "READY": {"RUNNING", "PAUSED", "CANCELLED"},
    "RUNNING": {"READY", "PAUSED", "NEEDS_USER", "COMPLETED", "FAILED", "REVIEW"},
    "PAUSED": {"READY", "RUNNING", "CANCELLED"},
    "NEEDS_USER": {"READY", "RUNNING", "PAUSED", "CANCELLED", "FAILED"},
    "FAILED": {"READY", "CANCELLED"},
    "COMPLETED": {"READY"},   # chỉ để tạo lại một cảnh đã bỏ; file cũ vẫn giữ
    # Sản xuất tự động dừng ở REVIEW (chờ người dùng duyệt video cuối). Không tự duyệt, không tự đăng.
    "REVIEW": {"APPROVED", "REJECTED", "READY"},
    "APPROVED": set(),
    "REJECTED": set(),
    "CANCELLED": set(),
}


class JobError(Exception):
    pass


def get_job(conn, job_id: str):
    row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
    if row is None:
        raise JobError(f"Không có công việc {job_id}")
    return row


def _insert(conn, limits: dict, gen_config: dict | None = None, custom: bool = False, **fields) -> str:
    """gen_config: BẢN CHỤP cấu hình tạo video lúc tạo công việc (đổi mặc định về sau không ảnh hưởng)."""
    job_id = f"job_{uuid.uuid4().hex[:10]}"
    stamp = now()
    if gen_config is not None:
        fields["gen_config_json"] = json.dumps(gen_config, ensure_ascii=False, sort_keys=True)
        fields["gen_config_custom"] = 1 if custom else 0
    data = {
        "job_id": job_id, "status": "DRAFT", "created_at": stamp, "updated_at": stamp,
        "credit_budget": limits["credit_budget_per_job"],
        "max_attempts_per_scene": limits["max_attempts_per_scene"],
        "max_attempts_per_job": limits["max_attempts_per_job"],
        **fields,
    }
    cols = ",".join(data)
    marks = ",".join("?" * len(data))
    with transaction(conn):
        conn.execute(f"INSERT INTO jobs({cols}) VALUES ({marks})", tuple(data.values()))
        log_event(conn, "job_created", job_id=job_id, to_status="DRAFT")
    return job_id


def create_job_from_source(conn, limits: dict, stt: str, request: str = "", profile_id: str = "default", *,
                           gen_config: dict | None = None, custom: bool = False) -> str:
    """Một video mẫu có thể có nhiều công việc; STT không phải khóa công việc."""
    rows = conn.execute("SELECT * FROM source_videos WHERE stt=?", (str(stt),)).fetchall()
    if not rows:
        raise JobError(f"Không thấy STT {stt} trong kho nguồn. Hãy chạy sheet-sync trước.")
    if len(rows) > 1:
        numbers = ", ".join(str(r["row_number"]) for r in rows)
        raise JobError(f"STT {stt} bị lặp ở các dòng {numbers}; cần sửa nguồn hoặc chọn theo dòng.")
    src = rows[0]
    if not src["video_url"]:
        raise JobError(f"STT {stt} không có link video.")
    return _insert(
        conn, limits, gen_config, custom,
        job_kind="production",
        source_stt=src["stt"],
        source_video_url=src["video_url"],
        source_platform_video_id=src["platform_video_id"],
        recipe_name=src["recipe_name"],
        category=src["category"],
        transformation_request=request,
        production_profile_id=profile_id,
    )


def create_production_job(conn, limits: dict, *, source: dict, request: str, profile: dict,
                          gen_config: dict, custom: bool, credit_budget: int | None, retries: int,
                          parent_job_id: str | None = None) -> str:
    """Công việc sản xuất tự động (auto=1).

    source: {"kind": "sheet", "stt"} | {"kind": "link", "url"} | {"kind": "file", "path", "name"}.
    credit_budget None = người dùng CHƯA cấp ngân sách: chạy được tới lần kiểm tra không tốn credit rồi dừng hỏi.
    """
    import json as _json
    fields = {"job_kind": "production", "auto": 1, "transformation_request": request,
              "production_profile_id": profile.get("id", "default"),
              "profile_json": _json.dumps(profile, ensure_ascii=False, sort_keys=True),
              "source_kind": source["kind"], "parent_job_id": parent_job_id,
              "production_json": _json.dumps({"stages": {}, "budget_granted": credit_budget is not None},
                                             ensure_ascii=False)}
    kind = source["kind"]
    if kind == "sheet":
        rows = conn.execute("SELECT * FROM source_videos WHERE stt=?", (str(source["stt"]),)).fetchall()
        if not rows:
            raise JobError(f"Không thấy STT {source['stt']} trong kho nguồn. Hãy đồng bộ Sheet trước.")
        if len(rows) > 1:
            numbers = ", ".join(str(r["row_number"]) for r in rows)
            raise JobError(f"STT {source['stt']} bị lặp ở các dòng {numbers}; cần sửa nguồn.")
        src = rows[0]
        fields.update(source_stt=src["stt"], source_video_url=src["video_url"],
                      source_platform_video_id=src["platform_video_id"], recipe_name=src["recipe_name"],
                      category=src["category"])
    elif kind == "link":
        url = str(source.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            raise JobError("Link nguồn phải bắt đầu bằng http:// hoặc https://")
        fields.update(source_video_url=url, recipe_name=source.get("name") or "Video từ link")
    elif kind == "file":
        fields.update(source_file=str(source["path"]), recipe_name=source.get("name") or "Video tải lên")
    else:
        raise JobError(f"Loại nguồn không hợp lệ: {kind}")
    job_limits = dict(limits)
    job_limits["max_attempts_per_scene"] = 1 + int(retries)
    job_id = _insert(conn, job_limits, gen_config, custom, **fields)
    if credit_budget is not None:
        conn.execute("UPDATE jobs SET credit_budget=? WHERE job_id=?", (int(credit_budget), job_id))
    else:   # chưa cấp: 0 để không lần tạo nào qua được kiểm tra ngân sách
        conn.execute("UPDATE jobs SET credit_budget=0 WHERE job_id=?", (job_id,))
    return job_id


def create_flow_test_job(conn, limits: dict, gen_config: dict | None = None) -> str:
    return _insert(conn, limits, gen_config, job_kind="flow_test", recipe_name="Thử đường ống Flow (Mốc 1)")


def get_or_create_flow_test_job(conn, limits: dict, gen_config: dict | None = None) -> str:
    row = conn.execute(
        "SELECT job_id FROM jobs WHERE job_kind='flow_test' AND status NOT IN ('COMPLETED','CANCELLED') "
        "ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    return row["job_id"] if row else create_flow_test_job(conn, limits, gen_config)


def set_status(conn, job_id: str, new_status: str, *, step=None, error_code=None, error_message=None):
    with transaction(conn):
        job = get_job(conn, job_id)
        old = job["status"]
        if new_status != old and new_status not in TRANSITIONS[old]:
            raise JobError(f"Không được chuyển công việc từ {old} sang {new_status}")
        conn.execute(
            "UPDATE jobs SET status=?, current_step=COALESCE(?, current_step), error_code=?, error_message=?, "
            "updated_at=? WHERE job_id=?",
            (new_status, step, error_code, error_message, now(), job_id),
        )
        log_event(conn, "job_status", job_id=job_id, from_status=old, to_status=new_status,
                  detail=error_message or step)


def start_running(conn, job_id: str, step: str):
    status = get_job(conn, job_id)["status"]
    if status in ("DRAFT", "FAILED", "COMPLETED", "REVIEW"):
        set_status(conn, job_id, "READY")
    set_status(conn, job_id, "RUNNING", step=step)


def recover_running_jobs(conn) -> list[str]:
    """Chỉ gọi khi đang giữ khóa điều khiển: công việc còn RUNNING nghĩa là đã bị ngắt giữa chừng."""
    ids = [r["job_id"] for r in conn.execute("SELECT job_id FROM jobs WHERE status='RUNNING'")]
    for job_id in ids:
        set_status(conn, job_id, "NEEDS_USER", error_code="INTERRUPTED",
                   error_message="Ứng dụng dừng giữa chừng. Xem các lần tạo đang mở trước khi chạy tiếp.")
    return ids


def set_project_url(conn, job_id: str, url: str):
    conn.execute("UPDATE jobs SET flow_project_url=?, updated_at=? WHERE job_id=?", (url, now(), job_id))
