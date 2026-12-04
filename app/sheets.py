"""Đọc nguồn Google Sheet (CHỈ ĐỌC).

Bản hiện tại đọc qua đường dẫn xuất CSV, dùng được khi Sheet đang chia sẻ "ai có liên kết đều xem".
Không cần khóa API và không có khả năng ghi vào Sheet.
"""
from __future__ import annotations

import csv
import io
import re
import time
import unicodedata
import urllib.error
import urllib.request

from .db import log_event, now, transaction

MAX_BYTES = 5 * 1024 * 1024
BATCH_SIZE = 200

COLUMNS = {
    "stt": "stt",
    "category": "nhóm",
    "recipe_name": "tên công thức",
    "channel": "kênh tiktok",
    "video_url": "link video tiktok",
}
OPTIONAL_COLUMNS = {"posted_date": "ngày đăng", "reference_url": "nguồn đối chiếu"}
VIEWS_PREFIX = "lượt xem"


class SheetError(Exception):
    pass


def normalize_header(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split()).casefold()


def video_id_from_url(url: str) -> str | None:
    match = re.search(r"/video/(\d+)", url or "")
    return match.group(1) if match else None


def _url_key(url: str) -> str:
    return video_id_from_url(url) or url.split("?")[0].split("#")[0].rstrip("/").casefold()


def parse_views(raw: str) -> int | None:
    """'412.500' và '3.300.000' dùng dấu chấm ngăn hàng nghìn. Giá trị lạ trả về None."""
    raw = raw.strip()
    if re.fullmatch(r"\d{1,3}([.,]\d{3})*|\d+", raw):
        return int(re.sub(r"[.,]", "", raw))
    return None


def parse_csv(text: str) -> list[dict]:
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    if not rows:
        raise SheetError("Sheet rỗng.")
    headers = [normalize_header(h) for h in rows[0]]
    index: dict[str, int] = {}
    for key, name in {**COLUMNS, **OPTIONAL_COLUMNS}.items():
        if name in headers:
            index[key] = headers.index(name)
    missing = [name for key, name in COLUMNS.items() if key not in index]
    if missing:
        raise SheetError(f"Thiếu cột bắt buộc: {', '.join(missing)}. Header đọc được: {headers}")
    views_col = next((i for i, h in enumerate(headers) if h.startswith(VIEWS_PREFIX)), None)
    views_label = " ".join(rows[0][views_col].split()) if views_col is not None else None

    def cell(row, i):
        return row[i].strip() if i is not None and i < len(row) else ""

    records, seen = [], {}
    for row_number, row in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in row):
            continue
        rec = {key: cell(row, index.get(key)) for key in {**COLUMNS, **OPTIONAL_COLUMNS}}
        if not (rec["stt"] or rec["recipe_name"] or rec["video_url"]):
            continue
        views_raw = cell(row, views_col)
        rec.update(
            row_number=row_number,
            views_raw=views_raw,
            views_snapshot=parse_views(views_raw),
            views_label=views_label,
            platform_video_id=video_id_from_url(rec["video_url"]),
            duplicate_of_row=None,
        )
        if rec["video_url"]:
            key = _url_key(rec["video_url"])
            if key in seen:
                rec["duplicate_of_row"] = seen[key]
            else:
                seen[key] = row_number
        records.append(rec)
    return records


def fetch_csv(spreadsheet_id: str, gid: str, *, retries: int = 3, timeout: int = 30, opener=None) -> str:
    url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/export?format=csv&gid={gid}"
    opener = opener or urllib.request.urlopen
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            with opener(url, timeout=timeout) as response:
                content_type = response.headers.get("Content-Type", "")
                body = response.read(MAX_BYTES + 1)
            if "text/csv" not in content_type:
                raise SheetError("Google không trả về CSV. Sheet có thể không còn chia sẻ bằng liên kết.")
            if len(body) > MAX_BYTES:
                raise SheetError("Sheet lớn hơn giới hạn 5 MB.")
            return body.decode("utf-8")
        except urllib.error.HTTPError as exc:
            if exc.code != 429 and exc.code < 500:
                raise SheetError(f"Không đọc được Sheet (HTTP {exc.code}). Kiểm tra quyền chia sẻ.") from exc
            last_error = exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
        if attempt < retries - 1:
            time.sleep(2 ** attempt)
    raise SheetError(f"Không đọc được Sheet sau {retries} lần thử: {last_error}")


def store(conn, records: list[dict]) -> int:
    """Thay toàn bộ bản sao nguồn. Không đụng tới bảng jobs và không tự tạo công việc."""
    stamp = now()
    cols = ["row_number", "stt", "category", "recipe_name", "channel", "views_raw", "views_snapshot",
            "views_label", "posted_date", "video_url", "platform_video_id", "reference_url", "duplicate_of_row"]
    sql = (f"INSERT INTO source_videos({','.join(cols)}, synced_at) "
           f"VALUES ({','.join('?' * (len(cols) + 1))})")
    if not records:
        raise SheetError("Không có dòng dữ liệu nào; giữ nguyên bản sao cũ.")
    with transaction(conn):
        conn.execute("DELETE FROM source_videos")
        for start in range(0, len(records), BATCH_SIZE):
            batch = records[start:start + BATCH_SIZE]
            conn.executemany(sql, [tuple(r[c] for c in cols) + (stamp,) for r in batch])
        log_event(conn, "sheet_sync", detail=f"{len(records)} dòng")
    return len(records)
