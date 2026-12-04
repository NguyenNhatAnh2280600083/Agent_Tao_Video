"""Sổ ghi các lần tạo cảnh. Mọi thao tác có thể tốn credit phải đi qua đây.

Quy tắc: ghi SUBMITTING xuống đĩa TRƯỚC khi bấm nút tạo. Nếu sau đó không chắc kết quả
thì chuyển UNKNOWN và chờ đối chiếu; tuyệt đối không tự gửi lại.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid

from .db import OPEN_ATTEMPT_STATUSES, log_event, now, transaction
from .jobs import get_job

TRANSITIONS: dict[str, set[str]] = {
    "PREPARED": {"SUBMITTING", "ABORTED_BEFORE_SUBMIT"},
    "SUBMITTING": {"SUBMITTED", "UNKNOWN"},
    "SUBMITTED": {"GENERATING", "READY", "FAILED_REMOTE", "UNKNOWN"},
    "GENERATING": {"READY", "FAILED_REMOTE", "UNKNOWN"},
    "UNKNOWN": {"SUBMITTED", "READY", "FAILED_REMOTE", "ABORTED_BEFORE_SUBMIT"},
    "READY": {"DOWNLOADED"},
    "DOWNLOADED": {"VERIFIED", "QC_FAILED"},
    "VERIFIED": {"REJECTED"},
    "QC_FAILED": set(),
    "REJECTED": set(),
    "FAILED_REMOTE": set(),
    "ABORTED_BEFORE_SUBMIT": set(),
}


class AttemptError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def prompt_hash(prompt: str, settings: dict) -> str:
    payload = json.dumps({"prompt": prompt.strip(), "settings": settings}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def get_attempt(conn, attempt_id: str):
    row = conn.execute("SELECT * FROM generation_attempts WHERE generation_attempt_id=?", (attempt_id,)).fetchone()
    if row is None:
        raise AttemptError("NOT_FOUND", f"Không có lần tạo {attempt_id}")
    return row


def open_attempt(conn, job_id: str, scene_id: str):
    marks = ",".join("?" * len(OPEN_ATTEMPT_STATUSES))
    return conn.execute(
        f"SELECT * FROM generation_attempts WHERE job_id=? AND scene_id=? AND status IN ({marks})",
        (job_id, scene_id, *OPEN_ATTEMPT_STATUSES),
    ).fetchone()


def open_attempts_for_job(conn, job_id: str) -> list:
    """Các lần tạo chưa kết thúc (đã/đang gửi, đang tạo, chưa rõ...) của cả công việc."""
    marks = ",".join("?" * len(OPEN_ATTEMPT_STATUSES))
    return conn.execute(
        f"SELECT * FROM generation_attempts WHERE job_id=? AND status IN ({marks})",
        (job_id, *OPEN_ATTEMPT_STATUSES),
    ).fetchall()


def verified_attempt(conn, job_id: str, scene_id: str):
    return conn.execute(
        "SELECT * FROM generation_attempts WHERE job_id=? AND scene_id=? AND status='VERIFIED' "
        "ORDER BY created_at DESC LIMIT 1",
        (job_id, scene_id),
    ).fetchone()


def credits_committed(conn, job_id: str) -> int:
    """Credit đã hoặc có thể đã tiêu (tính cả lần chưa rõ kết quả)."""
    return conn.execute(
        "SELECT COALESCE(SUM(estimated_credits),0) FROM generation_attempts "
        "WHERE job_id=? AND status<>'ABORTED_BEFORE_SUBMIT'",
        (job_id,),
    ).fetchone()[0]


def attempts_used(conn, job_id: str, scene_id: str | None = None) -> int:
    sql = "SELECT COUNT(*) FROM generation_attempts WHERE job_id=? AND status<>'ABORTED_BEFORE_SUBMIT'"
    args = [job_id]
    if scene_id is not None:
        sql += " AND scene_id=?"
        args.append(scene_id)
    return conn.execute(sql, args).fetchone()[0]


def prepare(conn, job_id: str, scene_id: str, prompt: str, settings: dict, *,
            credits: int, credit_source: str, credit_text: str | None = None,
            flow_project_url: str | None = None, requested_config: dict | None = None,
            actual_config: dict | None = None, check_id: str | None = None,
            max_scene_attempts: int | None = None) -> str:
    if credits is None or credits < 0:
        raise AttemptError("CREDIT_UNKNOWN", "Chưa biết chi phí credit nên không được phép gửi.")
    attempt_id = f"att_{uuid.uuid4().hex[:12]}"
    stamp = now()
    with transaction(conn):
        job = get_job(conn, job_id)
        existing = open_attempt(conn, job_id, scene_id)
        if existing:
            raise AttemptError(
                "ATTEMPT_ALREADY_OPEN",
                f"Cảnh {scene_id} đang có lần tạo {existing['generation_attempt_id']} ở trạng thái "
                f"{existing['status']}. Không gửi thêm để tránh tạo trùng.",
            )
        # Giới hạn của cảnh: 1 + "Số lần thử lại" trong cấu hình, nhưng không vượt giới hạn của công việc.
        scene_limit = job["max_attempts_per_scene"]
        if max_scene_attempts is not None:
            scene_limit = min(scene_limit, max_scene_attempts)
        if attempts_used(conn, job_id, scene_id) >= scene_limit:
            raise AttemptError("SCENE_ATTEMPT_LIMIT", f"Cảnh {scene_id} đã đạt giới hạn {scene_limit} lần tạo.")
        if attempts_used(conn, job_id) >= job["max_attempts_per_job"]:
            raise AttemptError("JOB_ATTEMPT_LIMIT",
                               f"Công việc đã đạt giới hạn {job['max_attempts_per_job']} lần tạo.")
        spent = credits_committed(conn, job_id)
        if spent + credits > job["credit_budget"]:
            raise AttemptError(
                "CREDIT_BUDGET",
                f"Vượt ngân sách credit: đã giữ {spent}, thêm {credits}, giới hạn {job['credit_budget']}.",
            )
        try:
            conn.execute(
                "INSERT INTO generation_attempts(generation_attempt_id, job_id, scene_id, prompt_hash, prompt_text, "
                "settings_json, status, estimated_credits, credit_source, credit_text, flow_project_url, "
                "requested_config_json, actual_config_json, check_id, "
                "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (attempt_id, job_id, scene_id, prompt_hash(prompt, settings), prompt,
                 json.dumps(settings, ensure_ascii=False, sort_keys=True), "PREPARED", credits,
                 credit_source, credit_text, flow_project_url,
                 json.dumps(requested_config, ensure_ascii=False, sort_keys=True) if requested_config else None,
                 json.dumps(actual_config, ensure_ascii=False, sort_keys=True) if actual_config else None,
                 check_id, stamp, stamp),
            )
        except sqlite3.IntegrityError as exc:
            raise AttemptError("ATTEMPT_ALREADY_OPEN", f"Cảnh {scene_id} đã có lần tạo đang mở.") from exc
        log_event(conn, "attempt_prepared", job_id=job_id, attempt_id=attempt_id, to_status="PREPARED")
    return attempt_id


_EXTRA_FIELDS = {"flow_project_url", "flow_result_ref", "baseline_refs_json", "output_file",
                 "qc_report_path", "error_code", "error_message", "submitted_at"}


def transition(conn, attempt_id: str, new_status: str, **fields):
    unknown = set(fields) - _EXTRA_FIELDS
    if unknown:
        raise ValueError(f"Trường không hợp lệ: {unknown}")
    with transaction(conn):
        row = get_attempt(conn, attempt_id)
        old = row["status"]
        if new_status not in TRANSITIONS[old]:
            raise AttemptError("BAD_TRANSITION", f"Không được chuyển lần tạo từ {old} sang {new_status}")
        sets = ["status=?", "updated_at=?"] + [f"{k}=?" for k in fields]
        conn.execute(
            f"UPDATE generation_attempts SET {','.join(sets)} WHERE generation_attempt_id=?",
            (new_status, now(), *fields.values(), attempt_id),
        )
        log_event(conn, "attempt_status", job_id=row["job_id"], attempt_id=attempt_id,
                  from_status=old, to_status=new_status, detail=fields.get("error_message"))


def update_fields(conn, attempt_id: str, **fields):
    """Ghi thêm thông tin mà không đổi trạng thái (ví dụ mã kết quả tìm lại được)."""
    unknown = set(fields) - _EXTRA_FIELDS
    if unknown or not fields:
        raise ValueError(f"Trường không hợp lệ: {unknown or 'trống'}")
    with transaction(conn):
        row = get_attempt(conn, attempt_id)
        sets = ["updated_at=?"] + [f"{k}=?" for k in fields]
        conn.execute(f"UPDATE generation_attempts SET {','.join(sets)} WHERE generation_attempt_id=?",
                     (now(), *fields.values(), attempt_id))
        log_event(conn, "attempt_fields", job_id=row["job_id"], attempt_id=attempt_id,
                  from_status=row["status"], to_status=row["status"], detail=",".join(fields))


def recover_interrupted(conn) -> list[tuple[str, str]]:
    """Chạy khi khởi động, CHỈ khi đang giữ khóa điều khiển (không có tiến trình nào đang thao tác).

    PREPARED: chưa kịp bấm (vì SUBMITTING luôn được ghi trước) -> bỏ, được phép làm lại.
    SUBMITTING: có thể đã bấm -> UNKNOWN, phải đối chiếu.
    """
    changed = []
    rows = conn.execute(
        "SELECT generation_attempt_id, status FROM generation_attempts WHERE status IN ('PREPARED','SUBMITTING')"
    ).fetchall()
    for row in rows:
        attempt_id = row["generation_attempt_id"]
        if row["status"] == "PREPARED":
            target, message = "ABORTED_BEFORE_SUBMIT", "Ứng dụng dừng trước khi bấm tạo."
        else:
            target, message = "UNKNOWN", "Ứng dụng dừng giữa lúc gửi. Chưa rõ Flow đã nhận yêu cầu hay chưa."
        transition(conn, attempt_id, target, error_code="INTERRUPTED", error_message=message)
        changed.append((attempt_id, target))
    return changed


RESOLUTIONS = {
    "not-submitted": "ABORTED_BEFORE_SUBMIT",
    "submitted": "SUBMITTED",
    "ready": "READY",
    "failed": "FAILED_REMOTE",
}


def resolve_unknown(conn, attempt_id: str, outcome: str):
    """Người dùng đã tự xem dự án/lịch sử trên Flow và xác nhận kết quả."""
    if get_attempt(conn, attempt_id)["status"] != "UNKNOWN":
        raise AttemptError("NOT_UNKNOWN", "Chỉ xác nhận thủ công cho lần tạo ở trạng thái UNKNOWN.")
    transition(conn, attempt_id, RESOLUTIONS[outcome],
               error_code="USER_RESOLVED", error_message=f"Người dùng xác nhận: {outcome}")
