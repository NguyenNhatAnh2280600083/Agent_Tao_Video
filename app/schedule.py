"""Lịch tự động tạo video.

Tới giờ đã đặt, ứng dụng tự lấy video nguồn kế tiếp (các dòng Sheet chưa làm, hoặc danh sách STT anh nhập) và tạo
công việc sản xuất giống hệt khi anh bấm "Tạo video". Mọi công việc vẫn dừng ở bước CHỜ DUYỆT; lịch không duyệt và
không đăng bài.

Credit:
- "prepare" (mặc định): công việc chỉ chạy tới lần kiểm tra trên Flow (không tốn credit) rồi dừng chờ anh cấp ngân sách.
- "budget": anh đã cho phép trước: mỗi video được tiêu tối đa `credit_per_video`, cả ngày (theo các công việc lịch tạo)
  tối đa `daily_credit_cap`. Tổng ngân sách lịch đã cấp trong ngày không bao giờ vượt trần.

Lịch chỉ chạy khi ứng dụng đang mở và máy đang bật. Giờ bị lỡ (ứng dụng tắt) quá GRACE_MINUTES thì ghi "bỏ lỡ",
không chạy bù hàng loạt.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta

from .db import get_state, set_state

KEY = "auto_schedule"
FIRED_KEY = "auto_schedule_fired"        # mốc giờ gần nhất đã xử lý (chạy hoặc ghi bỏ lỡ)
HIST_KEY = "auto_schedule_history"
HISTORY_MAX = 100
GRACE_MINUTES = 30
MAX_PER_RUN = 5
MAX_TIMES = 12
WEEKDAY_TEXT = ["T2", "T3", "T4", "T5", "T6", "T7", "CN"]
ACTIVE = ("QUEUED", "RUNNING")

DEFAULTS = {
    "enabled": False,
    "times": ["08:00"],
    "weekdays": [0, 1, 2, 3, 4, 5, 6],
    "per_run": 1,
    "source_mode": "sheet_next",          # sheet_next | stt_list
    "category": "",
    "stt_list": [],
    "sync_sheet": True,
    "request": "",
    "profile_id": None,                   # None = hồ sơ trong biểu mẫu tạo video gần nhất
    "dialogue": None,
    "voice": None,
    "voice_profile_id": None,             # hồ sơ giọng cho chế độ "voiceover"; None = giọng mặc định lúc tạo
    "reference_image": None,             # {"file_id", "name", "consent": True} cho hồ sơ có góc mặt
    "credit_mode": "prepare",             # prepare | budget
    "credit_per_video": None,
    "daily_credit_cap": None,
    "credit_confirmed_at": None,
}

_run_lock = threading.Lock()


class ScheduleError(Exception):
    pass


# ---------- cài đặt ----------
def _time(value) -> str:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(value or ""))
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise ScheduleError(f"Giờ '{value}' không hợp lệ (dạng HH:MM, ví dụ 08:30).")
    return f"{int(m[1]):02d}:{m[2]}"


def _int(value, name, lo, hi):
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ScheduleError(f"{name} phải là số nguyên.")
    if not lo <= value <= hi:
        raise ScheduleError(f"{name} phải từ {lo} tới {hi}.")
    return value


def normalize(values: dict, previous: dict | None = None) -> dict:
    """Kiểm tra cài đặt anh gửi lên. Bật chế độ tiêu credit cần `confirm_credit` = True."""
    prev = previous or DEFAULTS
    out = dict(DEFAULTS)
    out["enabled"] = values.get("enabled") is True
    times = sorted({_time(t) for t in (values.get("times") or [])})
    if not times:
        raise ScheduleError("Cần ít nhất một giờ chạy.")
    if len(times) > MAX_TIMES:
        raise ScheduleError(f"Tối đa {MAX_TIMES} giờ chạy mỗi ngày.")
    out["times"] = times
    days = values.get("weekdays")
    if not isinstance(days, list) or not days or any(isinstance(d, bool) or d not in range(7) for d in days):
        raise ScheduleError("Chọn ít nhất một ngày trong tuần.")
    out["weekdays"] = sorted(set(days))
    out["per_run"] = _int(values.get("per_run", 1), "Số video mỗi lần", 1, MAX_PER_RUN) or 1
    mode = values.get("source_mode", "sheet_next")
    if mode not in ("sheet_next", "stt_list"):
        raise ScheduleError("Nguồn video không hợp lệ.")
    out["source_mode"] = mode
    out["category"] = str(values.get("category") or "").strip()[:100]
    raw = values.get("stt_list") or []
    if isinstance(raw, str):
        raw = re.split(r"[\s,;]+", raw)
    stts = []
    for s in raw:
        s = str(s).strip()
        if s and s not in stts:
            if len(s) > 20:
                raise ScheduleError(f"STT '{s[:20]}…' quá dài.")
            stts.append(s)
    if mode == "stt_list" and not stts:
        raise ScheduleError("Nhập ít nhất một STT cho danh sách.")
    out["stt_list"] = stts[:500]
    out["sync_sheet"] = values.get("sync_sheet", True) is not False
    out["request"] = str(values.get("request") or "").strip()[:4000]
    for k in ("profile_id", "dialogue", "voice", "voice_profile_id"):
        v = values.get(k)
        out[k] = str(v)[:40] if v else None
    ref = values.get("reference_image")
    if ref:
        if not isinstance(ref, dict) or not ref.get("file_id"):
            raise ScheduleError("Ảnh gương mặt không hợp lệ.")
        if ref.get("consent") is not True:
            raise ScheduleError("Cần xác nhận anh có quyền dùng hình ảnh người trong ảnh gương mặt.")
        out["reference_image"] = {"file_id": str(ref["file_id"])[:40], "name": str(ref.get("name") or "")[:200],
                                  "consent": True}
    cmode = values.get("credit_mode", "prepare")
    if cmode not in ("prepare", "budget"):
        raise ScheduleError("Chế độ credit không hợp lệ.")
    out["credit_mode"] = cmode
    if cmode == "budget":
        per = _int(values.get("credit_per_video"), "Credit tối đa mỗi video", 1, 100000)
        cap = _int(values.get("daily_credit_cap"), "Trần credit mỗi ngày", 1, 1000000)
        if per is None or cap is None:
            raise ScheduleError("Chế độ tự tạo trên Flow cần nhập credit tối đa mỗi video và trần credit mỗi ngày.")
        if cap < per:
            raise ScheduleError("Trần credit mỗi ngày phải lớn hơn hoặc bằng credit tối đa mỗi video.")
        out["credit_per_video"], out["daily_credit_cap"] = per, cap
        same = (prev.get("credit_mode") == "budget" and prev.get("credit_per_video") == per
                and prev.get("daily_credit_cap") == cap and prev.get("credit_confirmed_at"))
        if values.get("confirm_credit") is True:
            out["credit_confirmed_at"] = datetime.now().isoformat(timespec="seconds")
        elif same:
            out["credit_confirmed_at"] = prev["credit_confirmed_at"]
        else:
            raise ScheduleError("Cần tích xác nhận cho phép lịch tự tiêu credit trong mức anh đặt.")
    return out


def get(conn) -> dict:
    try:
        saved = json.loads(get_state(conn, KEY) or "{}")
    except ValueError:
        saved = {}
    return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}


def save(conn, values: dict, now: datetime | None = None) -> dict:
    settings = normalize(values, get(conn))
    set_state(conn, KEY, json.dumps(settings, ensure_ascii=False))
    # Chỉ tính các giờ từ lúc lưu trở đi: giờ đã qua hôm nay không chạy ngay.
    set_state(conn, FIRED_KEY, (now or datetime.now()).isoformat(timespec="minutes"))
    return settings


# ---------- giờ chạy ----------
def _slots(settings: dict, day) -> list[datetime]:
    if day.weekday() not in settings["weekdays"]:
        return []
    out = []
    for t in settings["times"]:
        h, m = map(int, t.split(":"))
        out.append(datetime(day.year, day.month, day.day, h, m))
    return out


def next_run(settings: dict, now: datetime) -> datetime | None:
    if not settings["enabled"]:
        return None
    for i in range(8):
        for slot in _slots(settings, (now + timedelta(days=i)).date()):
            if slot > now:
                return slot
    return None


def _last_slot(settings: dict, now: datetime) -> datetime | None:
    found = None
    for i in (1, 0):
        for slot in _slots(settings, (now - timedelta(days=i)).date()):
            if slot <= now:
                found = slot
    return found


# ---------- lịch sử ----------
def history(conn) -> list[dict]:
    try:
        return json.loads(get_state(conn, HIST_KEY) or "[]")
    except ValueError:
        return []


def _record(conn, entry: dict) -> dict:
    items = [entry] + history(conn)
    set_state(conn, HIST_KEY, json.dumps(items[:HISTORY_MAX], ensure_ascii=False))
    return entry


def credits_granted_on(conn, day) -> int:
    """Tổng ngân sách credit lịch đã cấp cho các công việc tạo trong ngày (mức trần, không phải số đã tiêu)."""
    key = day.isoformat()
    return sum(int(j.get("credit_budget") or 0) for e in history(conn) if str(e.get("at", "")).startswith(key)
               for j in e.get("jobs", []))


# ---------- chọn video nguồn ----------
def _made_stts(conn) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT DISTINCT source_stt FROM jobs WHERE source_stt IS NOT NULL AND deleted_at IS NULL")}


def pick_sources(conn, settings: dict, n: int) -> list[dict]:
    made = _made_stts(conn)
    rows = {r["stt"]: dict(r) for r in conn.execute(
        "SELECT row_number, stt, category, recipe_name, video_url, duplicate_of_row FROM source_videos "
        "ORDER BY row_number")}
    if settings["source_mode"] == "stt_list":
        order = [rows[s] for s in settings["stt_list"] if s in rows]
    else:
        order = [r for r in rows.values() if not settings["category"] or r["category"] == settings["category"]]
    out = []
    for r in order:
        if r["stt"] in made or r["duplicate_of_row"] or not r["video_url"]:
            continue
        out.append(r)
        if len(out) >= n:
            break
    return out


def remaining_count(conn, settings: dict) -> int:
    return len(pick_sources(conn, settings, 10 ** 6))


# ---------- chạy ----------
def _busy(conn) -> bool:
    return conn.execute("SELECT 1 FROM tasks WHERE kind='production_run' AND status IN ('QUEUED','RUNNING') "
                        "LIMIT 1").fetchone() is not None


def _paused(conn) -> bool:
    from . import taskqueue
    return taskqueue.is_paused(conn)


def run(conn, create_fn, *, now: datetime | None = None, trigger: str = "schedule", slot: datetime | None = None,
        sync_fn=None) -> dict:
    """Tạo các công việc cho một lần chạy. create_fn(source, settings, credit_budget) -> {"job_id", ...}."""
    now = now or datetime.now()
    with _run_lock:
        settings = get(conn)
        entry = {"at": now.isoformat(timespec="seconds"), "trigger": trigger,
                 "slot": slot.isoformat(timespec="minutes") if slot else None,
                 "status": "skipped", "note": "", "jobs": [], "errors": []}
        if _paused(conn):
            entry["note"] = "Hàng đợi đang tạm dừng: không tạo công việc mới."
            return _record(conn, entry)
        if _busy(conn):
            entry["note"] = "Công việc lần trước vẫn đang chạy hoặc chờ tới lượt: bỏ qua lần này để không dồn việc."
            return _record(conn, entry)
        notes = []
        if settings["sync_sheet"] and sync_fn is not None:
            try:
                sync_fn()
            except Exception as exc:   # noqa: BLE001 - lỗi mạng: dùng bản sao Sheet đang có
                notes.append(f"Không đồng bộ được Sheet ({type(exc).__name__}); dùng bản sao đang có.")
        n = settings["per_run"]
        budget = None
        if settings["credit_mode"] == "budget":
            per, cap = settings["credit_per_video"], settings["daily_credit_cap"]
            left = cap - credits_granted_on(conn, now.date())
            n = min(n, max(0, left // per))
            budget = per
            if n == 0:
                entry["note"] = " ".join(notes + [f"Đã cấp đủ trần {cap} credit cho hôm nay: không tạo thêm."])
                return _record(conn, entry)
        picked = pick_sources(conn, settings, n)
        if not picked:
            entry["note"] = " ".join(notes + ["Hết video nguồn chưa làm theo cài đặt lịch."])
            return _record(conn, entry)
        for row in picked:
            try:
                out = create_fn({"kind": "sheet", "stt": row["stt"]}, settings, budget)
                entry["jobs"].append({"job_id": out["job_id"], "stt": row["stt"], "name": row["recipe_name"],
                                      "credit_budget": budget})
            except Exception as exc:   # noqa: BLE001 - ghi lại, làm tiếp video khác
                entry["errors"].append({"stt": row["stt"], "error": str(exc)[:300]})
        if entry["jobs"] and not entry["errors"]:
            entry["status"] = "created"
        elif entry["jobs"]:
            entry["status"] = "partial"
        else:
            entry["status"] = "failed"
        if entry["jobs"]:
            notes.append(f"Đã tạo {len(entry['jobs'])} công việc; tất cả dừng ở bước chờ anh duyệt.")
            if budget is None:
                notes.append("Chế độ chỉ chuẩn bị: mỗi công việc dừng trước khi tốn credit, chờ anh cấp ngân sách.")
        entry["note"] = " ".join(notes)
        return _record(conn, entry)


def tick(conn, create_fn, *, now: datetime | None = None, sync_fn=None) -> dict | None:
    """Gọi định kỳ. Chạy khi tới giờ; giờ bị lỡ quá GRACE_MINUTES chỉ ghi 'bỏ lỡ'."""
    now = now or datetime.now()
    settings = get(conn)
    if not settings["enabled"]:
        return None
    slot = _last_slot(settings, now)
    if slot is None:
        return None
    fired = get_state(conn, FIRED_KEY)
    if fired and slot.isoformat(timespec="minutes") <= fired:
        return None
    set_state(conn, FIRED_KEY, slot.isoformat(timespec="minutes"))
    if now - slot > timedelta(minutes=GRACE_MINUTES):
        return _record(conn, {"at": now.isoformat(timespec="seconds"), "trigger": "schedule",
                              "slot": slot.isoformat(timespec="minutes"), "status": "missed",
                              "note": "Ứng dụng không mở đúng giờ này nên bỏ lỡ; không chạy bù.",
                              "jobs": [], "errors": []})
    return run(conn, create_fn, now=now, slot=slot, sync_fn=sync_fn)


def view(conn, now: datetime | None = None) -> dict:
    now = now or datetime.now()
    settings = get(conn)
    nxt = next_run(settings, now)
    preview = pick_sources(conn, settings, settings["per_run"])
    return {"settings": settings, "now": now.isoformat(timespec="seconds"),
            "next_run": nxt.isoformat(timespec="minutes") if nxt else None,
            "history": history(conn)[:30], "weekday_text": WEEKDAY_TEXT,
            "credits_granted_today": credits_granted_on(conn, now.date()),
            "preview": [{"stt": r["stt"], "name": r["recipe_name"], "category": r["category"]} for r in preview],
            "remaining": remaining_count(conn, settings), "grace_minutes": GRACE_MINUTES,
            "categories": [r[0] for r in conn.execute(
                "SELECT DISTINCT category FROM source_videos WHERE category IS NOT NULL AND category<>'' "
                "ORDER BY category")],
            "sheet_rows": conn.execute("SELECT COUNT(*) FROM source_videos").fetchone()[0],
            "max_per_run": MAX_PER_RUN}


class Scheduler(threading.Thread):
    """Luồng nền: mỗi `interval` giây xem đã tới giờ chưa."""

    def __init__(self, open_db, create_fn, sync_fn=None, interval: float = 20.0, log=print):
        super().__init__(name="auto-schedule", daemon=True)
        self.open_db, self.create_fn, self.sync_fn = open_db, create_fn, sync_fn
        self.interval, self.log = interval, log
        self._halt = threading.Event()

    def run(self):
        while not self._halt.wait(self.interval):
            try:
                with self.open_db() as conn:
                    entry = tick(conn, self.create_fn, sync_fn=self.sync_fn)
                if entry:
                    self.log(f"[Lịch] {entry['status']}: {entry['note']}")
            except Exception as exc:   # noqa: BLE001 - lịch không được làm sập ứng dụng
                self.log(f"[Lịch] lỗi: {type(exc).__name__}: {exc}")

    def request_stop(self):
        self._halt.set()
