"""Ảnh gương mặt anh tải lên làm ảnh người tham chiếu cho hồ sơ 'có thêm góc mặt'.

Mô hình viết kịch bản là GIẢ LẬP; không mở trình duyệt, không gọi Flow, không tốn credit.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db, jobs, production, scenes
from app.flow import runner

from .conftest import make_config, needs_ffmpeg
from .test_flow_mock import quiet
from .test_production import FakeModel, file_job, hooks
from .test_proof_delete import app_client, png_bytes, upload
from .test_web import post


def face_file(tmp_path, data=None, name="mat_anh.png") -> Path:
    p = tmp_path / name
    p.write_bytes(png_bytes(rgb=(180, 140, 120)) if data is None else data)
    return p


@needs_ffmpeg
def test_uploaded_face_needs_consent_and_real_image(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path, profile_id="hands_face_ref")
    with pytest.raises(jobs.JobError):
        production.upload_reference(cfg, conn, job_id, face_file(tmp_path), "mat_anh.png", consent=False)
    with pytest.raises(jobs.JobError):
        production.upload_reference(cfg, conn, job_id, face_file(tmp_path, b"<svg xmlns=...>", "gia.png"),
                                    "gia.png", consent=True)
    (tmp_path / "b").mkdir()
    plain = file_job(conn, cfg, tmp_path / "b", profile_id="hands_30s")
    with pytest.raises(jobs.JobError):                                     # hồ sơ chỉ thấy tay: không nhận ảnh mặt
        production.upload_reference(cfg, conn, plain, face_file(tmp_path), "mat_anh.png", consent=True)


@needs_ffmpeg
def test_uploaded_face_attaches_only_to_face_scenes(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path, profile_id="hands_face_ref")
    src = face_file(tmp_path)
    chosen = production.upload_reference(cfg, conn, job_id, src, "mat_anh.png", consent=True)
    stored = Path(chosen["file"])
    assert stored.is_file() and stored != src and stored.read_bytes() == src.read_bytes()
    assert src.is_file()                                                   # ảnh gốc của anh vẫn giữ
    assert chosen["source"] == "upload" and chosen["frame_index"] is None and chosen["consent_at"]

    model = FakeModel()
    out = production.run(cfg, conn, job_id, log=quiet, hooks=hooks(model))   # không có trình duyệt
    assert out.get("code") != "REFERENCE_NEEDED", out
    s1, s2, s3 = (scenes.get_scene(conn, job_id, sid) for sid in ("S01", "S02", "S03"))
    assert s1["reference_image"] == str(stored) == s3["reference_image"] and s2["reference_image"] is None

    view = production.view(cfg, conn, jobs.get_job(conn, job_id), lambda j, p: p)
    ref = view["reference"]
    assert ref["chosen"]["source"] == "upload" and "ảnh gương mặt anh tải lên" in ref["chosen"]["label"]
    stages = {s["id"]: s for s in view["stages"]}
    assert stages["references"]["status"] == "done"
    assert "ảnh gương mặt anh tải lên" in stages["references"]["detail"]


@needs_ffmpeg
def test_uploaded_face_missing_file_halts_without_credit(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path, profile_id="hands_face_ref")
    chosen = production.upload_reference(cfg, conn, job_id, face_file(tmp_path), "mat_anh.png", consent=True)
    Path(chosen["file"]).unlink()
    out = production.run(cfg, conn, job_id, log=quiet, hooks=hooks())
    assert out["status"] == "NEEDS_USER" and out["code"] == "REFERENCE_MISSING", out


def start_body(c, tmp_path, profile_id, reference_image=None):
    from .conftest import make_clip
    clip = make_clip(tmp_path / "goc.mp4", seconds=2)
    with open(clip, "rb") as fh:
        up = upload(c, "/api/uploads", "goc.mp4", fh, "video/mp4")
    assert up.status_code == 200, up.text
    body = {"source": {"kind": "file", "file_id": up.json()["file_id"]}, "request": "Bản ngắn",
            "profile_id": profile_id}
    if reference_image is not None:
        body["reference_image"] = reference_image
    return body


@needs_ffmpeg
def test_create_dialog_face_image_becomes_reference(tmp_path):
    cfg, app = app_client(tmp_path)
    with TestClient(app) as c:
        face = upload(c, "/api/uploads/image", "mat anh.png", png_bytes(), "image/png")
        assert face.status_code == 200, face.text
        fid = face.json()["file_id"]
        jobs_before = lambda: db.connect(cfg.db_path).execute("SELECT COUNT(*) FROM jobs").fetchone()[0]  # noqa: E731

        # hồ sơ chỉ thấy tay + ảnh mặt → từ chối, không tạo công việc dở dang
        bad = post(c, "/api/production/start",
                   start_body(c, tmp_path, "hands_15s", {"file_id": fid, "consent": True}))
        assert bad.status_code == 400 and jobs_before() == 0
        no_ok = post(c, "/api/production/start",
                     start_body(c, tmp_path, "hands_face_ref", {"file_id": fid, "consent": False}))
        assert no_ok.status_code == 400 and jobs_before() == 0

        out = post(c, "/api/production/start",
                   start_body(c, tmp_path, "hands_face_ref", {"file_id": fid, "consent": True}))
        assert out.status_code == 200, out.text
        job_id = out.json()["job_id"]
        ref = c.get(f"/api/jobs/{job_id}").json()["production"]["reference"]
        assert ref["chosen"]["source"] == "upload" and ref["chosen"]["name"] == "mat anh.png"
        assert ref["chosen"]["url"]
        assert Path(runner.job_dir(cfg, job_id), "references").is_dir()

        last = c.get("/api/production/form").json()["last"]
        assert last and last.get("profile_id") == "hands_face_ref" and "reference_image" not in last


@needs_ffmpeg
def test_job_page_face_upload_endpoint(tmp_path):
    cfg, app = app_client(tmp_path)
    with TestClient(app) as c:
        out = post(c, "/api/production/start", start_body(c, tmp_path, "hands_face_ref"))
        assert out.status_code == 200, out.text
        job_id = out.json()["job_id"]
        assert c.get(f"/api/jobs/{job_id}").json()["production"]["reference"]["chosen"] is None
        fid = upload(c, "/api/uploads/image", "toi.png", png_bytes(), "image/png").json()["file_id"]
        url = f"/api/jobs/{job_id}/reference/image"
        assert post(c, url, {"file_id": fid, "consent": False}).status_code == 400
        assert post(c, url, {"file_id": fid, "consent": "yes"}).status_code == 422
        ok = post(c, url, {"file_id": fid, "consent": True})
        assert ok.status_code == 200 and ok.json()["name"] == "toi.png", ok.text
        ref = c.get(f"/api/jobs/{job_id}").json()["production"]["reference"]
        assert ref["chosen"]["source"] == "upload" and "toi.png" in ref["chosen"]["label"]
