"""Xoá mục sản xuất khỏi danh sách = chuyển vào thùng rác của ứng dụng (không xoá vĩnh viễn).

- Chỉ người dùng bấm "Xoá" và xác nhận mới gọi tới đây.
- Thư mục công việc được CHUYỂN (đổi tên, cùng ổ đĩa) sang data/trash/<mã>_<thời điểm>/, kèm deleted_job.json
  chứa bản chụp dữ liệu công việc. Không xoá file nào.
- Dòng trong SQLite được giữ (đánh dấu deleted_at) để sổ credit và nhật ký vẫn đầy đủ.
- Không đụng tới file tải lên (data/uploads), Sheet nguồn hay dự án trên Flow.
- Từ chối khi công việc đang chạy hoặc còn lần tạo trên Flow chưa xong (có thể đang tiêu credit).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import jobs
from .db import OPEN_ATTEMPT_STATUSES as OPEN_ATTEMPTS, log_event, now, transaction
from .flow import runner


class TrashError(Exception):
    pass


def is_deleted(job) -> bool:
    try:
        return bool(job["deleted_at"])
    except (KeyError, IndexError):
        return False


def blockers(conn, job) -> list[str]:
    """Lý do chưa xoá được (rỗng = xoá được)."""
    job_id = job["job_id"]
    out = []
    if job["status"] == "RUNNING":
        out.append("Công việc đang chạy. Bấm Tạm dừng, chờ dừng hẳn rồi mới xoá.")
    if conn.execute("SELECT 1 FROM tasks WHERE job_id=? AND status='RUNNING'", (job_id,)).fetchone():
        out.append("Có tác vụ của công việc này đang chạy.")
    marks = ",".join("?" * len(OPEN_ATTEMPTS))
    open_scenes = [r["scene_id"] for r in conn.execute(
        f"SELECT scene_id FROM generation_attempts WHERE job_id=? AND status IN ({marks}) ORDER BY scene_id",
        (job_id, *OPEN_ATTEMPTS))]
    if open_scenes:
        out.append("Cảnh " + ", ".join(sorted(set(open_scenes))) + " còn lần tạo trên Flow chưa xong (có thể đã tiêu "
                   "credit). Chờ tải xong hoặc xử lý trong trang chi tiết rồi mới xoá.")
    return out


def _rows(conn, sql: str, job_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, (job_id,))]


def delete_job(cfg, conn, job_id: str) -> dict:
    trash_root = cfg.data_dir / "trash"
    trash_root.mkdir(parents=True, exist_ok=True)
    with transaction(conn):
        job = jobs.get_job(conn, job_id)
        if not job["auto"]:
            raise TrashError("Chỉ xoá được mục sản xuất video.")
        if is_deleted(job):
            raise TrashError("Mục này đã ở trong thùng rác.")
        problems = blockers(conn, job)
        if problems:
            raise TrashError("Chưa xoá được: " + " ".join(problems))
        stamp = now().replace(":", "").replace("-", "").replace("+", "_")[:15]
        target = trash_root / f"{job_id}_{stamp}"
        folder = runner.job_dir(cfg, job_id)
        moved = False
        if folder.exists():
            try:
                os.rename(folder, target)   # đổi tên cùng ổ: hoặc chuyển trọn, hoặc không đổi gì
            except OSError as exc:
                raise TrashError(f"Không chuyển được thư mục vào thùng rác (có thể đang mở file trong đó): {exc}. "
                                 "Không có gì bị thay đổi.") from exc
            moved = True
        else:
            target.mkdir(parents=True)
        try:
            snapshot = {
                "deleted_at": now(), "original_folder": str(folder), "note":
                    "Bản chụp lúc xoá khỏi danh sách. Dữ liệu gốc vẫn còn trong data/app.db (cột deleted_at).",
                "job": dict(job),
                "scenes": _rows(conn, "SELECT * FROM scenes WHERE job_id=?", job_id),
                "attempts": _rows(conn, "SELECT * FROM generation_attempts WHERE job_id=?", job_id),
                "tasks": _rows(conn, "SELECT task_id, kind, status, created_at, finished_at FROM tasks WHERE job_id=?",
                               job_id),
            }
            (target / "deleted_job.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2, default=str),
                                                     encoding="utf-8")
            cancelled = conn.execute("UPDATE tasks SET status='CANCELLED', finished_at=? "
                                     "WHERE job_id=? AND status='QUEUED'", (now(), job_id)).rowcount
            conn.execute("UPDATE jobs SET deleted_at=?, updated_at=? WHERE job_id=?", (now(), now(), job_id))
            log_event(conn, "job_deleted", job_id=job_id, from_status=job["status"],
                      detail=f"chuyển vào thùng rác: {target}")
        except BaseException:
            if moved:
                try:
                    os.rename(target, folder)
                except OSError:
                    pass
            raise
    return {"ok": True, "job_id": job_id, "trash_folder": str(target), "cancelled_tasks": cancelled}


def trash_folder_of(cfg, job_id: str) -> Path | None:
    hits = sorted((cfg.data_dir / "trash").glob(f"{job_id}_*"))
    return hits[-1] if hits else None
