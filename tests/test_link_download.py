"""Tự tải video gốc từ link TikTok trong Sheet. Bộ tải trong các test này là GIẢ LẬP: không gọi TikTok thật."""
from __future__ import annotations

import shutil
import subprocess
from types import SimpleNamespace

import pytest

from app import jobs, link_download, production, sheets
from app.link_download import download as real_download   # lấy trước khi conftest chặn tải thật

from .conftest import LIMITS, make_clip, make_config, needs_ffmpeg
from .test_flow_mock import quiet
from .test_production import FakeModel, hooks

URL = "https://www.tiktok.com/@kenh/video/7400000000000000001"


def link_job(conn, cfg=None, url=URL, profile_id="hands_15s"):
    snapshot = {}
    if cfg is not None:   # cấu hình tạo video giống test_production.file_job
        snapshot = dict(cfg.test_scene) | {"provider": "google_flow", "compose": None, "fallback_model": None,
                                           "credit_limit": None, "retries": 0}
        snapshot.pop("scene_id", None)
        snapshot.pop("prompt", None)
    return jobs.create_production_job(conn, LIMITS, source={"kind": "link", "url": url}, request="",
                                      profile=production.profile(profile_id), gen_config=snapshot, custom=False,
                                      credit_budget=None, retries=1)


def fake_downloader(clip, calls):
    def run(url, dest_dir, log=print):
        calls.append(url)
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = dest_dir / "original.mp4"
        shutil.copy(clip, target)
        return target
    return run


@needs_ffmpeg
def test_link_job_downloads_source_then_continues(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    clip = make_clip(tmp_path / "tai_ve.mp4", seconds=10)
    job_id = link_job(conn, cfg, profile_id="hands_30s")
    calls = []
    model = FakeModel()
    h = hooks(model) | {"download_video": fake_downloader(clip, calls)}
    out = production.run(cfg, conn, job_id, log=quiet, hooks=h)
    assert out["code"] == "GENERATE_BLOCKED"            # qua bước nguồn, dừng ở chỗ cần Flow
    job = jobs.get_job(conn, job_id)
    state = production.load_state(job)
    assert calls == [URL]
    assert state["source_download"]["status"] == "done"
    assert job["source_file"].endswith("original.mp4") and state["stages"]["source"]["status"] == "done"
    assert state["duration_plan"]["reference"]["source"] == "ffprobe"
    # chạy lại: dùng file đã tải, không tải lại
    production.run(cfg, conn, job_id, log=quiet, hooks=h)
    assert calls == [URL]


def test_download_failure_stops_with_reason_and_upload_fallback(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id = link_job(conn)

    def blocked(url, dest_dir, log=print):
        raise link_download.LinkDownloadError("TikTok yêu cầu xác minh (CAPTCHA) — ứng dụng không vượt qua")
    model = FakeModel()
    out = production.run(cfg, conn, job_id, log=quiet, hooks=hooks(model) | {"download_video": blocked})
    assert out["code"] == "NEED_SOURCE_VIDEO" and "CAPTCHA" in out["message"]
    assert model.calls == []
    job = jobs.get_job(conn, job_id)
    assert not job["source_file"]
    assert production.load_state(job)["source_download"]["status"] == "failed"
    ready = production.readiness(cfg, conn, job, model.status(), None)
    item = next(m for m in ready["missing"] if m["field"] == "source_file")
    assert item["action"] == "upload" and "CAPTCHA" in item["label"]


def test_sheet_row_link_is_used(conn):
    header = "STT,Nhóm,Tên công thức,Kênh TikTok,Link video TikTok\n"
    sheets.store(conn, sheets.parse_csv(header + f"7,Sinh tố,Sinh tố bơ,@k,{URL}\n"))
    assert production.source_link(conn, {"source_stt": "7"}) == URL
    assert production.source_link(conn, {"source_video_url": "https://example.com/v.mp4"}) is None


def test_uploaded_file_is_not_replaced_by_download(tmp_path, conn):
    existing = tmp_path / "goc.mp4"
    existing.write_bytes(b"x")
    job = {"job_id": "j", "source_file": str(existing), "source_video_url": URL}
    out = production._ensure_source_file(conn, job, {"stages": {}}, tmp_path, quiet,
                                         {"download_video": lambda *a, **k: pytest.fail("không được tải")})
    assert out["source_file"] == str(existing)


# ---------- link_download.download (subprocess giả lập) ----------
def test_download_rejects_non_tiktok(tmp_path):
    with pytest.raises(link_download.LinkDownloadError):
        real_download("https://example.com/a.mp4", tmp_path, log=quiet)


def test_download_reuses_existing_file(tmp_path, monkeypatch):
    (tmp_path / "original.mp4").write_bytes(b"data")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("không được gọi yt-dlp"))
    assert real_download(URL, tmp_path, log=quiet).name == "original.mp4"


def test_download_builds_safe_command_and_explains_errors(tmp_path, monkeypatch):
    seen = {}

    def fake_run(args, **kw):
        seen["args"], seen["kw"] = args, kw
        return SimpleNamespace(returncode=1, stdout="", stderr="ERROR: [TikTok] 1: This video is private")
    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(link_download.LinkDownloadError, match="riêng tư"):
        real_download(URL, tmp_path, log=quiet)
    args = seen["args"]
    assert seen["kw"]["shell"] is False and args[-1] == URL and "--ignore-config" in args
    assert not any(a.startswith(("--cookies", "--impersonate", "--username", "--password")) for a in args)


def test_download_success_returns_printed_path(tmp_path, monkeypatch):
    target = tmp_path / "original.mp4"

    def fake_run(args, **kw):
        target.write_bytes(b"video")
        return SimpleNamespace(returncode=0, stdout=f"{target}\n", stderr="")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert real_download(URL, tmp_path, log=quiet) == target
