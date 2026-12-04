from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

# Trạng thái lần tạo còn "mở": chặn việc gửi thêm yêu cầu cho cùng cảnh.
OPEN_ATTEMPT_STATUSES = (
    "PREPARED", "SUBMITTING", "SUBMITTED", "GENERATING", "UNKNOWN", "READY", "DOWNLOADED",
)

_OPEN_SQL = ",".join(f"'{s}'" for s in OPEN_ATTEMPT_STATUSES)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS source_videos (
    row_number INTEGER PRIMARY KEY,
    stt TEXT NOT NULL,
    category TEXT NOT NULL,
    recipe_name TEXT NOT NULL,
    channel TEXT NOT NULL,
    views_raw TEXT,
    views_snapshot INTEGER,
    views_label TEXT,
    posted_date TEXT,
    video_url TEXT,
    platform_video_id TEXT,
    reference_url TEXT,
    duplicate_of_row INTEGER,
    synced_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    job_kind TEXT NOT NULL DEFAULT 'production',
    source_stt TEXT,
    source_video_url TEXT,
    source_platform_video_id TEXT,
    recipe_name TEXT,
    category TEXT,
    transformation_request TEXT,
    production_profile_id TEXT,
    script_version INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    current_step TEXT,
    script_path TEXT,
    scene_manifest_path TEXT,
    final_video_path TEXT,
    final_video_url TEXT,
    flow_project_url TEXT,
    credit_budget INTEGER NOT NULL,
    max_attempts_per_scene INTEGER NOT NULL,
    max_attempts_per_job INTEGER NOT NULL,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS generation_attempts (
    generation_attempt_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id),
    scene_id TEXT NOT NULL,
    prompt_hash TEXT NOT NULL,
    prompt_text TEXT NOT NULL,
    settings_json TEXT NOT NULL,
    status TEXT NOT NULL,
    estimated_credits INTEGER NOT NULL,
    credit_source TEXT NOT NULL,
    credit_text TEXT,
    flow_project_url TEXT,
    flow_result_ref TEXT,
    baseline_refs_json TEXT,
    output_file TEXT,
    qc_report_path TEXT,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    submitted_at TEXT,
    updated_at TEXT NOT NULL
);

-- Chống tạo trùng ở tầng cơ sở dữ liệu: mỗi cảnh chỉ có tối đa 1 lần tạo đang mở.
CREATE UNIQUE INDEX IF NOT EXISTS ux_one_open_attempt
    ON generation_attempts(job_id, scene_id) WHERE status IN ({_OPEN_SQL});

-- Cảnh của một công việc. Prompt/thiết lập là nội dung sẽ gửi lên Flow.
CREATE TABLE IF NOT EXISTS scenes (
    job_id TEXT NOT NULL REFERENCES jobs(job_id),
    scene_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    prompt TEXT NOT NULL,
    settings_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (job_id, scene_id)
);

-- Kết quả kiểm tra tới trước nút tạo (không tốn credit). Lần tạo thật chỉ được phép khi có
-- một lần kiểm tra khớp đúng selector + thiết lập + prompt hiện tại.
CREATE TABLE IF NOT EXISTS flow_checks (
    check_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    scene_id TEXT NOT NULL,
    at TEXT NOT NULL,
    selectors_digest TEXT NOT NULL,
    prompt_hash TEXT NOT NULL,
    settings_json TEXT NOT NULL,
    credit_cost INTEGER,
    credit_text TEXT,
    passed_steps_json TEXT NOT NULL,
    screenshot TEXT,
    used_by_attempt TEXT
);

-- Hàng đợi tác vụ chạy local.
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    job_id TEXT,
    scene_id TEXT,
    attempt_id TEXT,
    params_json TEXT NOT NULL DEFAULT '{{}}',
    status TEXT NOT NULL,
    result_json TEXT,
    log TEXT NOT NULL DEFAULT '',
    error_message TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Danh mục model đọc từ giao diện Flow (không viết cứng). capabilities_json:
-- trường → values (giá trị → supported | unsupported) và complete (đã đọc đủ nhóm lựa chọn hay chưa).
CREATE TABLE IF NOT EXISTS model_catalog (
    model_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    display_name TEXT NOT NULL,
    label_text TEXT,
    note TEXT,
    capabilities_json TEXT NOT NULL DEFAULT '{{}}',
    available INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    verified_at TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT,
    attempt_id TEXT,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT,
    detail TEXT
);

-- Hồ sơ giọng cá nhân. Định danh là voice_profile_id, không phải tên hiển thị.
-- Không lưu khóa hay mật khẩu của nhà cung cấp ở đây.
CREATE TABLE IF NOT EXISTS voice_profiles (
    voice_profile_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'vi',
    status TEXT NOT NULL,                     -- draft | ready | approved
    provider TEXT,
    provider_kind TEXT,                       -- local | api
    provider_voice_id TEXT,
    model TEXT,
    model_version TEXT,
    params_json TEXT NOT NULL DEFAULT '{{}}',
    sample_json TEXT NOT NULL,                -- file gốc, bản xử lý, kết quả kiểm tra
    transcript TEXT,                          -- lời đọc trong bản thu mẫu (một số công cụ cần)
    consent_json TEXT NOT NULL,               -- xác nhận quyền sử dụng giọng
    verification_json TEXT NOT NULL DEFAULT '{{}}',
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    approved_at TEXT,
    archived_at TEXT,
    deleted_at TEXT
);

-- Âm thanh đã tạo bằng một hồ sơ (nghe thử).
CREATE TABLE IF NOT EXISTS voice_syntheses (
    synthesis_id TEXT PRIMARY KEY,
    voice_profile_id TEXT NOT NULL REFERENCES voice_profiles(voice_profile_id),
    text TEXT NOT NULL,
    file TEXT NOT NULL,
    seconds REAL,
    provider TEXT,
    model TEXT,
    cost_text TEXT,
    check_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS voice_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    voice_profile_id TEXT NOT NULL,
    at TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    # FULL: trạng thái phải nằm trên đĩa trước khi bấm nút tốn credit.
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


# Cột thêm sau khi bảng đã có trong cơ sở dữ liệu cũ: (bảng, cột, kiểu).
_ADDED_COLUMNS = [
    ("flow_checks", "used_by_attempt", "TEXT"),
    # Cấu hình tạo video: bản chụp theo công việc, ghi đè theo cảnh, cấu hình yêu cầu/đọc lại ở mỗi lần kiểm tra/tạo.
    ("jobs", "gen_config_json", "TEXT"),
    ("jobs", "gen_config_custom", "INTEGER NOT NULL DEFAULT 0"),
    ("scenes", "override_json", "TEXT NOT NULL DEFAULT '{}'"),
    # Ảnh người tham chiếu gắn vào ô prompt Flow làm thành phần (chỉ cảnh có mặt người của hồ sơ tương ứng).
    ("scenes", "reference_image", "TEXT"),
    ("flow_checks", "config_json", "TEXT"),
    ("flow_checks", "actual_json", "TEXT"),
    ("flow_checks", "session_note", "TEXT"),
    ("flow_checks", "flow_project_url", "TEXT"),
    ("generation_attempts", "requested_config_json", "TEXT"),
    ("generation_attempts", "actual_config_json", "TEXT"),
    ("generation_attempts", "check_id", "TEXT"),
    # Sản xuất tự động: nguồn, hồ sơ, tiến độ từng bước, duyệt cuối.
    ("jobs", "auto", "INTEGER NOT NULL DEFAULT 0"),
    ("jobs", "source_kind", "TEXT"),
    ("jobs", "source_file", "TEXT"),
    ("jobs", "profile_json", "TEXT"),
    ("jobs", "production_json", "TEXT"),
    ("jobs", "pause_requested", "INTEGER NOT NULL DEFAULT 0"),
    ("jobs", "review_status", "TEXT"),
    ("jobs", "review_note", "TEXT"),
    ("jobs", "parent_job_id", "TEXT"),
    ("jobs", "deleted_at", "TEXT"),   # đã chuyển vào thùng rác (ẩn khỏi danh sách, dữ liệu vẫn giữ)
]


def _migrate(conn):
    for table, column, kind in _ADDED_COLUMNS:
        names = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in names:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


@contextmanager
def transaction(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def log_event(conn, kind, *, job_id=None, attempt_id=None, from_status=None, to_status=None, detail=None):
    from .redact import redact
    conn.execute(
        "INSERT INTO events(job_id, attempt_id, at, kind, from_status, to_status, detail) VALUES (?,?,?,?,?,?,?)",
        (job_id, attempt_id, now(), kind, from_status, to_status, redact(detail) if detail else detail),
    )


def get_state(conn, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM app_state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_state(conn, key: str, value: str):
    conn.execute("INSERT INTO app_state(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, value))
