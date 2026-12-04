"""Hàng đợi chạy local, độc lập với phiên trò chuyện Claude Code.

- Trạng thái nằm trong SQLite; tắt máy/ứng dụng không mất tiến độ.
- Một bộ xử lý (một luồng) và khóa điều khiển Flow: mỗi lúc chỉ một tác vụ điều khiển trình duyệt.
- Không có tác vụ nào tự gửi lại yêu cầu có thể đã tiêu credit. Khi phát hiện bị gián đoạn,
  hàng đợi tự TẠM DỪNG và chỉ xếp tác vụ "tiếp tục" (không bao giờ bấm tạo).
"""
from __future__ import annotations

import json
import threading
import time
import traceback
import uuid
from contextlib import contextmanager

from . import attempts, db, jobs
from .db import get_state, log_event, now, set_state, transaction
from .lock import LockBusy, controller_lock
from .flow.errors import MonitorPaused
from .redact import redact

KINDS = {
    "flow_login": "Mở cửa sổ đăng nhập Flow",
    "flow_check": "Kiểm tra tới trước nút tạo (không tốn credit)",
    "flow_generate": "Tạo cảnh trên Flow (TỐN CREDIT)",
    "flow_resume": "Theo dõi/tải lần tạo đã gửi (không gửi lại)",
    "flow_sync_options": "Đồng bộ lựa chọn từ Flow (không tạo)",
    "flow_config_check": "Kiểm tra cấu hình trên Flow (không tạo)",
    "production_run": "Sản xuất tự động (nguồn → kịch bản → Flow → dựng)",
}
# Tác vụ chỉ đọc/thiết lập giao diện: không điền prompt, không bấm tạo.
NO_GENERATE_KINDS = ("flow_sync_options", "flow_config_check")
OPEN_STATUSES = ("QUEUED", "RUNNING")
RESUMABLE_ATTEMPTS = ("SUBMITTED", "GENERATING", "READY", "UNKNOWN", "DOWNLOADED")


class QueueError(Exception):
    pass


# ---------- trạng thái hàng đợi ----------
def is_paused(conn) -> bool:
    return get_state(conn, "queue_paused", "0") == "1"


def pause_reason(conn) -> str:
    return get_state(conn, "queue_pause_reason", "") or ""


def set_paused(conn, paused: bool, reason: str = ""):
    with transaction(conn):
        set_state(conn, "queue_paused", "1" if paused else "0")
        set_state(conn, "queue_pause_reason", reason if paused else "")
        log_event(conn, "queue_paused" if paused else "queue_resumed", detail=reason or None)


# ---------- tác vụ ----------
def get_task(conn, task_id: str) -> dict:
    row = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
    if row is None:
        raise QueueError(f"Không có tác vụ {task_id}")
    return _task_dict(row)


def _task_dict(row) -> dict:
    data = dict(row)
    data["params"] = json.loads(data.pop("params_json") or "{}")
    data["result"] = json.loads(data.pop("result_json")) if data.get("result_json") else None
    data["label"] = KINDS.get(data["kind"], data["kind"])
    return data


def list_tasks(conn, limit: int = 50, job_id: str | None = None) -> list[dict]:
    sql, args = "SELECT * FROM tasks", []
    if job_id:
        sql, args = sql + " WHERE job_id=?", [job_id]
    rows = conn.execute(sql + " ORDER BY created_at DESC, rowid DESC LIMIT ?", (*args, limit)).fetchall()
    return [_task_dict(r) for r in rows]


def _open_conflict(conn, kind: str, job_id, scene_id, attempt_id):
    marks = ",".join("?" * len(OPEN_STATUSES))
    base = f"SELECT * FROM tasks WHERE status IN ({marks})"
    if kind in ("flow_login",) + NO_GENERATE_KINDS:
        return conn.execute(base + " AND kind=?", (*OPEN_STATUSES, kind)).fetchone()
    if kind == "flow_resume":
        return conn.execute(base + " AND kind='flow_resume' AND attempt_id=?", (*OPEN_STATUSES, attempt_id)).fetchone()
    if kind == "production_run":   # một luồng sản xuất mỗi công việc; không chen với kiểm tra/tạo thủ công
        return conn.execute(base + " AND kind IN ('production_run','flow_check','flow_generate') AND job_id=?",
                            (*OPEN_STATUSES, job_id)).fetchone()
    clash = conn.execute(base + " AND kind='production_run' AND job_id=?", (*OPEN_STATUSES, job_id)).fetchone()
    if clash:
        return clash
    # kiểm tra/tạo: mỗi cảnh chỉ một tác vụ đang chờ hoặc đang chạy.
    return conn.execute(base + " AND kind IN ('flow_check','flow_generate') AND job_id=? AND scene_id=?",
                        (*OPEN_STATUSES, job_id, scene_id)).fetchone()


def enqueue(conn, kind: str, *, job_id=None, scene_id=None, attempt_id=None, params=None) -> str:
    if kind not in KINDS:
        raise QueueError(f"Loại tác vụ không hợp lệ: {kind}")
    params = dict(params or {})
    if kind in ("flow_check", "flow_generate") and not (job_id and scene_id):
        raise QueueError("Cần chọn công việc và cảnh.")
    if kind == "flow_config_check" and not isinstance(params.get("values"), dict):
        raise QueueError("Cần cấu hình cần kiểm tra.")
    if kind == "flow_resume" and not attempt_id:
        raise QueueError("Cần mã lần tạo.")
    if kind == "production_run" and not job_id:
        raise QueueError("Cần chọn công việc.")
    if kind == "flow_generate":
        allow = params.get("allow_credits")
        if not isinstance(allow, int) or isinstance(allow, bool) or allow < 1:
            raise QueueError("Cần mức credit tối đa bạn cho phép (số nguyên ≥ 1).")
        if not params.get("approved_check_id"):
            raise QueueError("Cần chỉ rõ lần kiểm tra bạn đã xem khi cho phép dùng credit.")
    task_id = f"tsk_{uuid.uuid4().hex[:12]}"
    with transaction(conn):
        if job_id and conn.execute("SELECT 1 FROM jobs WHERE job_id=? AND deleted_at IS NOT NULL",
                                   (job_id,)).fetchone():
            raise QueueError("Mục này đã chuyển vào thùng rác; không xếp tác vụ.")
        clash = _open_conflict(conn, kind, job_id, scene_id, attempt_id)
        if clash:
            raise QueueError(f"Đã có tác vụ {clash['task_id']} ({KINDS[clash['kind']]}) đang chờ/chạy cho mục này.")
        conn.execute(
            "INSERT INTO tasks(task_id, kind, job_id, scene_id, attempt_id, params_json, status, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (task_id, kind, job_id, scene_id, attempt_id, json.dumps(params, ensure_ascii=False), "QUEUED", now()))
        log_event(conn, "task_queued", job_id=job_id, attempt_id=attempt_id, detail=f"{task_id} {kind}")
    return task_id


def cancel(conn, task_id: str):
    """Chỉ hủy tác vụ CHƯA chạy. Tác vụ đang chạy dừng an toàn bằng nút tạm dừng/tắt."""
    with transaction(conn):
        task = get_task(conn, task_id)
        if task["status"] != "QUEUED":
            raise QueueError("Chỉ hủy được tác vụ đang chờ.")
        conn.execute("UPDATE tasks SET status='CANCELLED', finished_at=? WHERE task_id=?", (now(), task_id))


def _append_log(conn, task_id: str, line: str):
    conn.execute("UPDATE tasks SET log = log || ? WHERE task_id=?", (redact(line) + "\n", task_id))


def browser_closed(exc: BaseException) -> bool:
    """Playwright báo trang/cửa sổ/trình duyệt đã đóng (không import playwright ở đây)."""
    return type(exc).__name__ == "TargetClosedError" or "has been closed" in str(exc)


def _finish_task(conn, task_id: str, status: str, *, result=None, error=None):
    conn.execute("UPDATE tasks SET status=?, result_json=?, error_message=?, finished_at=? WHERE task_id=?",
                 (status, json.dumps(result, ensure_ascii=False, default=str) if result is not None else None,
                  redact(error) if error else None, now(), task_id))


# ---------- khôi phục ----------
def startup_recovery(conn) -> dict:
    """Gọi một lần khi web app khởi động (đang giữ khóa bản chạy duy nhất).

    Tác vụ còn RUNNING nghĩa là lần trước ứng dụng tắt đột ngột.
    """
    stamp = now()
    interrupted = [r["task_id"] for r in conn.execute("SELECT task_id FROM tasks WHERE status='RUNNING'")]
    for task_id in interrupted:
        conn.execute("UPDATE tasks SET status='INTERRUPTED', finished_at=?, error_message=? WHERE task_id=?",
                     (stamp, "Ứng dụng tắt khi tác vụ đang chạy.", task_id))
    if interrupted:
        set_paused(conn, True, "Lần trước ứng dụng tắt khi đang chạy tác vụ. Xem các lần tạo đang mở rồi bấm "
                               "'Chạy tiếp hàng đợi'. Ứng dụng không tự gửi lại yêu cầu tạo.")
    return {"interrupted_tasks": interrupted, "resume_tasks": queue_resumes(conn)}


def queue_resumes(conn) -> list[str]:
    """Xếp tác vụ 'tiếp tục' cho lần tạo đã gửi mà chưa có file đạt. Không bao giờ bấm tạo."""
    marks = ",".join("?" * len(RESUMABLE_ATTEMPTS))
    rows = conn.execute(f"SELECT generation_attempt_id, job_id, scene_id FROM generation_attempts "
                        f"WHERE status IN ({marks}) AND job_id NOT IN "
                        f"(SELECT job_id FROM jobs WHERE deleted_at IS NOT NULL)", RESUMABLE_ATTEMPTS).fetchall()
    added = []
    for row in rows:
        try:
            added.append(enqueue(conn, "flow_resume", job_id=row["job_id"], scene_id=row["scene_id"],
                                 attempt_id=row["generation_attempt_id"]))
        except QueueError:
            pass   # đã có tác vụ tiếp tục
    return added


def recover_under_lock(conn) -> list[str]:
    """Chỉ gọi khi đang giữ khóa điều khiển Flow."""
    notes = [f"{a} -> {s}" for a, s in attempts.recover_interrupted(conn)]
    notes += [f"{j} -> NEEDS_USER" for j in jobs.recover_running_jobs(conn)]
    return notes


# ---------- bộ xử lý ----------
@contextmanager
def default_browser(cfg):
    from .flow import window
    from .flow.browser import first_page, flow_context
    hidden = window.mode_for(cfg) == "hidden"
    with flow_context(cfg.profile_dir, cfg.flow["browser_channel"], downloads_path=cfg.downloads_tmp,
                      hidden=hidden) as context:
        yield first_page(context)


def default_login(cfg, *, timeout_minutes, log, stop, mode="plain"):
    from .flow.browser import run_plain_login, run_session, run_verify_only
    from .flow.selectors import Selectors
    selectors = Selectors(cfg.path(cfg.flow["selectors_file"]))
    if mode == "verify":
        return run_verify_only(cfg, selectors, log=log)
    if mode == "plain":
        return run_plain_login(cfg, selectors, timeout_minutes=timeout_minutes, log=log, stop=stop)
    return run_session(cfg, selectors, timeout_minutes=timeout_minutes, log=log, stop=stop)


class Worker:
    def __init__(self, cfg, *, browser_factory=default_browser, login_runner=default_login, poll_seconds=1.0,
                 production_hooks: dict | None = None):
        self.cfg = cfg
        self.production_hooks = production_hooks or {}
        self.browser_factory = browser_factory
        self.login_runner = login_runner
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._stop_login = threading.Event()
        self._thread: threading.Thread | None = None
        self.current_task: str | None = None
        self.lock_busy: str | None = None
        self.last_error: str | None = None

    # điều khiển
    def start(self):
        self._thread = threading.Thread(target=self._loop, name="queue-worker", daemon=True)
        self._thread.start()

    def request_stop(self):
        """Không nhận tác vụ mới; tác vụ đang chạy được chạy xong (cửa sổ đăng nhập thì đóng)."""
        self._stop.set()
        self._stop_login.set()

    def stop_login(self):
        self._stop_login.set()

    def join(self, timeout=None) -> bool:
        if self._thread:
            self._thread.join(timeout)
            return not self._thread.is_alive()
        return True

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    @property
    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def state(self) -> dict:
        return {"alive": self.alive, "stopping": self.stopping, "current_task": self.current_task,
                "lock_busy": self.lock_busy, "last_error": self.last_error}

    # vòng lặp
    def _loop(self):
        conn = db.connect(self.cfg.db_path)
        try:
            while not self._stop.is_set():
                try:
                    worked = self.run_once(conn)
                except Exception as exc:   # không để luồng chết vì một lỗi bất ngờ
                    self.last_error = redact(f"{type(exc).__name__}: {exc}")
                    worked = False
                if not worked:
                    self._stop.wait(self.poll_seconds)
        finally:
            conn.close()

    def _next(self, conn):
        return conn.execute("SELECT * FROM tasks WHERE status='QUEUED' ORDER BY created_at, rowid LIMIT 1").fetchone()

    def run_once(self, conn) -> bool:
        """Chạy tối đa một tác vụ. Trả True nếu đã chạy."""
        if is_paused(conn) or self._stop.is_set():
            return False
        row = self._next(conn)
        if row is None:
            return False
        try:
            with controller_lock(self.cfg.data_dir):
                self.lock_busy = None
                notes = recover_under_lock(conn)
                if notes:
                    queue_resumes(conn)
                    set_paused(conn, True, "Phát hiện lần tạo/công việc bị gián đoạn: " + "; ".join(notes)
                               + ". Đã xếp tác vụ 'tiếp tục' (không gửi lại). Bấm 'Chạy tiếp hàng đợi' khi sẵn sàng.")
                    return False
                self._run(conn, _task_dict(row))
        except LockBusy as exc:
            self.lock_busy = str(exc)
            self._stop.wait(5)
            return False
        return True

    def _run(self, conn, task: dict):
        task_id = task["task_id"]
        claimed = conn.execute("UPDATE tasks SET status='RUNNING', started_at=? WHERE task_id=? AND status='QUEUED'",
                               (now(), task_id)).rowcount
        if not claimed:
            return
        self.current_task = task_id
        lines: list[str] = []

        def log(*parts):
            text = " ".join(str(p) for p in parts)
            for line in text.splitlines() or [""]:
                lines.append(line)
                _append_log(conn, task_id, line)

        try:
            status, result, error = self._execute(conn, task, log)
        except Exception as exc:
            status, result = "FAILED", None
            error = f"{type(exc).__name__}: {exc}"
            log("LỖI: " + error)
            log(traceback.format_exc(limit=3))
            if browser_closed(exc):
                self._after_browser_closed(conn, log)
            else:
                # Có thể đã dừng giữa lúc gửi: đối chiếu ngay (vẫn đang giữ khóa, trình duyệt đã đóng).
                notes = recover_under_lock(conn)
                if notes:
                    queue_resumes(conn)
                    set_paused(conn, True, "Tác vụ lỗi giữa chừng: " + "; ".join(notes) + ". Không tự gửi lại.")
        if status == "NEEDS_USER" and not error:
            error = next((l for l in reversed(lines) if l.strip()), "Cần người dùng xem.")
        _finish_task(conn, task_id, status, result=result, error=error)
        self.current_task = None

    def _after_browser_closed(self, conn, log):
        """Cửa sổ Chrome của Flow bị đóng (anh đóng, hoặc Chrome tự tắt).

        Chỉ khoá cả hàng đợi khi có lần tạo đang ở đúng lúc bấm gửi (chưa rõ Flow đã nhận chưa). Còn lại chỉ dừng
        công việc đó: lần tạo đã gửi được giữ để theo dõi tiếp khi anh bấm 'Chạy tiếp'; không tự mở lại cửa sổ."""
        changed = [f"{a} -> {s}" for a, s in attempts.recover_interrupted(conn)]
        for job_id in [r["job_id"] for r in conn.execute("SELECT job_id, pause_requested FROM jobs "
                                                          "WHERE status='RUNNING'")]:
            job = jobs.get_job(conn, job_id)
            if job["pause_requested"]:
                jobs.set_status(conn, job_id, "PAUSED", step="Đã tạm dừng (cửa sổ Flow đã đóng)")
            else:
                from .flow.errors import USER_ACTIONS
                jobs.set_status(conn, job_id, "NEEDS_USER", step=job["current_step"], error_code="BROWSER_CLOSED",
                                error_message=USER_ACTIONS["BROWSER_CLOSED"])
        log("Cửa sổ Flow đã đóng. Lần tạo đã gửi được giữ; không gửi lại.")
        if changed:
            queue_resumes(conn)
            set_paused(conn, True, "Cửa sổ Flow bị đóng đúng lúc đang gửi yêu cầu tạo (" + "; ".join(changed)
                       + "). Mở công việc, xem trên Flow đã nhận chưa rồi bấm 'Chạy tiếp hàng đợi'. Không tự gửi lại.")

    def _job_pause(self, conn, job_id):
        from .flow.errors import USER_ACTIONS
        job = jobs.get_job(conn, job_id)
        if job["status"] != "NEEDS_USER":
            return None
        return {"code": job["error_code"], "message": job["error_message"],
                "user_action": USER_ACTIONS.get(job["error_code"] or "", "")}

    def _execute(self, conn, task: dict, log):
        from .flow import runner
        kind, p = task["kind"], task["params"]
        if kind == "flow_login":
            self._stop_login.clear()
            state = self.login_runner(self.cfg, timeout_minutes=int(p.get("timeout_minutes", 30)), log=log,
                                      stop=self._stop_login.is_set, mode=p.get("mode", "plain"))
            if state == "LOGGED_IN":
                return "DONE", {"login_state": state}, None
            return "NEEDS_USER", {"login_state": state}, f"Trạng thái cuối của cửa sổ đăng nhập: {state}"
        if kind == "production_run":
            from . import production
            out = production.run(self.cfg, conn, task["job_id"], log=log,
                                 browser=lambda: self.browser_factory(self.cfg), hooks=self.production_hooks)
            if out["status"] == "NEEDS_USER":
                return "NEEDS_USER", out, out.get("message") or out.get("code")
            return "DONE", out, None
        with self.browser_factory(self.cfg) as page:
            if kind == "flow_sync_options":
                out = runner.sync_options(self.cfg, conn, page, log=log)
            elif kind == "flow_config_check":
                out = runner.config_check(self.cfg, conn, page, p["values"], log=log)
            elif kind == "flow_check":
                out = runner.check_scene(self.cfg, conn, page, task["job_id"], task["scene_id"], log=log)
            elif kind == "flow_generate":
                out = runner.generate_scene(self.cfg, conn, page, task["job_id"], task["scene_id"],
                                            allow_credits=p["allow_credits"], assume_cost=p.get("assume_cost"),
                                            approved_check_id=p.get("approved_check_id"), log=log)
            else:
                try:
                    out = runner.flow_resume(self.cfg, conn, page, task["attempt_id"], log=log)
                except MonitorPaused:
                    from .production import PAUSED_WHILE_WAITING
                    job_id = attempts.get_attempt(conn, task["attempt_id"])["job_id"]
                    jobs.set_status(conn, job_id, "PAUSED", step=PAUSED_WHILE_WAITING)
                    return "DONE", {"status": "PAUSED"}, None
        if kind in NO_GENERATE_KINDS:
            if out.get("ok"):
                return "DONE", out, None
            return "NEEDS_USER", out, out.get("message") or out.get("code")
        job_id = task["job_id"] or (attempts.get_attempt(conn, task["attempt_id"])["job_id"]
                                    if task["attempt_id"] else None)
        if out is None:
            pause = self._job_pause(conn, job_id) if job_id else None
            return "NEEDS_USER", pause, (pause or {}).get("message")
        if kind != "flow_check" and not out.get("passed_automatic_checks"):
            return "NEEDS_USER", out, "File tải về không đạt kiểm tra tự động."
        if kind == "flow_resume" and job_id:
            self._continue_production(conn, job_id, log)
        return "DONE", out, None

    def _continue_production(self, conn, job_id, log):
        """Lần tạo của công việc tự động vừa được tải về sau gián đoạn: chạy tiếp chuỗi sản xuất."""
        job = jobs.get_job(conn, job_id)
        if not job["auto"] or job["pause_requested"] or job["status"] in ("REVIEW", "APPROVED", "REJECTED",
                                                                           "CANCELLED"):
            return
        try:
            enqueue(conn, "production_run", job_id=job_id)
            log("Đã xếp chạy tiếp chuỗi sản xuất.")
        except QueueError:
            pass


def wait_until_idle(worker: Worker, timeout: float = 30) -> bool:
    """Dùng trong kiểm thử."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if worker.current_task is None:
            return True
        time.sleep(0.1)
    return False
