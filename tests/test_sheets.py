"""Ánh xạ Google Sheet (dữ liệu CSV giả lập theo đúng cấu trúc đã đọc từ Sheet thật)."""
from __future__ import annotations

import io
import urllib.error

import pytest

from app import sheets

HEADER = ('﻿STT,Nhóm,Tên công thức,Kênh TikTok,"Lượt xem TTAnon\n29/11/2026",Ngày đăng,'
          'Link video TikTok,Nguồn đối chiếu\n')


def csv_text(*rows: str) -> str:
    return HEADER + "\n".join(rows) + "\n"


def test_maps_columns_and_header_with_newline():
    text = csv_text(
        '34,Sinh tố,Sinh tố dâu chuối sữa,@drinkswithleelee,774.000,23/09/2026,'
        'https://www.tiktok.com/@drinkswithleelee/video/7688541856522702110,https://ttanon.com/x',
    )
    [rec] = sheets.parse_csv(text)
    assert rec["stt"] == "34"
    assert rec["category"] == "Sinh tố"
    assert rec["recipe_name"] == "Sinh tố dâu chuối sữa"
    assert rec["platform_video_id"] == "7688541856522702110"
    assert rec["views_snapshot"] == 774000
    assert rec["views_label"] == "Lượt xem TTAnon 29/11/2026"   # nhãn giữ ngày chụp số liệu
    assert rec["row_number"] == 2


def test_header_whitespace_and_case_are_normalized():
    text = "  stt , NHÓM ,Tên  công thức,Kênh tiktok,Link video TikTok\n1,Nước ép,Cam,@a,https://x/video/1\n"
    [rec] = sheets.parse_csv(text)
    assert rec["recipe_name"] == "Cam"
    assert rec["views_snapshot"] is None and rec["views_label"] is None


def test_not_fixed_to_100_rows_and_skips_blank_rows():
    rows = [f"{i},Món ăn,Món {i},@k,,,https://www.tiktok.com/@k/video/{1000 + i}," for i in range(1, 138)]
    rows.insert(5, ",,,,,,,")
    records = sheets.parse_csv(csv_text(*rows))
    assert len(records) == 137
    assert records[5]["row_number"] == 8   # số dòng thật trong Sheet vẫn đúng sau dòng trống


def test_duplicate_links_are_flagged_not_dropped():
    records = sheets.parse_csv(csv_text(
        "1,A,X,@a,1,,https://www.tiktok.com/@a/video/555?lang=vi,",
        "2,A,Y,@a,1,,https://www.tiktok.com/@a/video/555,",
        "3,A,Z,@a,1,,,",
    ))
    assert [r["duplicate_of_row"] for r in records] == [None, 2, None]
    assert records[2]["video_url"] == ""


def test_missing_required_column_is_an_error():
    with pytest.raises(sheets.SheetError, match="link video tiktok"):
        sheets.parse_csv("STT,Nhóm,Tên công thức,Kênh TikTok\n1,a,b,c\n")


@pytest.mark.parametrize("raw,expected", [("3.300.000", 3300000), ("412.500", 412500), ("98", 98),
                                          ("1,2 triệu", None), ("", None)])
def test_parse_views(raw, expected):
    assert sheets.parse_views(raw) == expected


class FakeResponse(io.BytesIO):
    def __init__(self, body: bytes, content_type: str):
        super().__init__(body)
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fetch_rejects_html_login_page():
    opener = lambda url, timeout: FakeResponse(b"<html>sign in</html>", "text/html; charset=utf-8")
    with pytest.raises(sheets.SheetError, match="không trả về CSV"):
        sheets.fetch_csv("id", "0", opener=opener)


def test_fetch_retries_on_rate_limit(monkeypatch):
    monkeypatch.setattr(sheets.time, "sleep", lambda s: None)
    calls = []

    def opener(url, timeout):
        calls.append(url)
        if len(calls) == 1:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
        return FakeResponse("STT\n1\n".encode(), "text/csv")

    assert sheets.fetch_csv("id", "0", opener=opener) == "STT\n1\n"
    assert len(calls) == 2
    assert "export?format=csv&gid=0" in calls[0]


def test_fetch_does_not_retry_forbidden():
    calls = []

    def opener(url, timeout):
        calls.append(url)
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)

    with pytest.raises(sheets.SheetError, match="403"):
        sheets.fetch_csv("id", "0", opener=opener)
    assert len(calls) == 1


def test_store_replaces_snapshot_and_refuses_empty(conn):
    records = sheets.parse_csv(csv_text("1,A,X,@a,1,,https://x/video/1,", "2,B,Y,@b,2,,https://x/video/2,"))
    assert sheets.store(conn, records) == 2
    sheets.store(conn, records[:1])
    assert conn.execute("SELECT COUNT(*) FROM source_videos").fetchone()[0] == 1
    with pytest.raises(sheets.SheetError):
        sheets.store(conn, [])
    assert conn.execute("SELECT COUNT(*) FROM source_videos").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0   # đồng bộ không tự tạo việc
