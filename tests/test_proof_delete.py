"""Xoá mục sản xuất (vào thùng rác) và ảnh minh chứng. Mọi thứ ở đây là GIẢ LẬP, không chạm Flow hay Sheet thật."""
from __future__ import annotations

import json
import struct
import subprocess
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import attempts, db, jobs, production, proof, taskqueue, trash
from app.flow import runner
from app.web import create_app

from .conftest import make_clip, make_config, needs_ffmpeg
from .test_production import file_job
from .test_web import TOKEN, post


def png_bytes(w=8, h=6, rgb=(200, 30, 30)) -> bytes:
    """PNG nhỏ tự dựng (không cần PIL)."""
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def app_client(tmp_path):
    cfg = make_config(tmp_path / "data")
    app = create_app(cfg, start_worker=False, token=TOKEN, allowed_hosts={"testserver"},
                     local_settings_path=tmp_path / "local_settings.json")
    return cfg, app


def upload(c, path, name, data, mime):
    return c.post(path, files={"file": (name, data, mime)}, headers={"X-App-Token": TOKEN})


def start_job(c, tmp_path, proof_images=None):
    clip = make_clip(tmp_path / "goc.mp4", seconds=2)
    with open(clip, "rb") as fh:
        up = upload(c, "/api/uploads", "goc.mp4", fh, "video/mp4")
    assert up.status_code == 200, up.text
    body = {"source": {"kind": "file", "file_id": up.json()["file_id"]}, "request": "Bản ngắn",
            "profile_id": "hands_15s"}
    if proof_images is not None:
        body["proof_images"] = proof_images
    out = post(c, "/api/production/start", body)
    assert out.status_code == 200, out.text
    return out.json()["job_id"]


# ---------- ảnh minh chứng: hàm thuần ----------
def test_sniff_checks_content_not_name():
    assert proof.sniff(png_bytes()[:16]) == ".png"
    assert proof.sniff(b"\xff\xd8\xff\xe0" + b"0" * 12) == ".jpg"
    assert proof.sniff(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == ".webp"
    assert proof.sniff(b"<svg xmlns=") is None and proof.sniff(b"GIF89a") is None


def test_place_manual_script_auto_and_short_scene(tmp_path):
    state = {"script": {"scenes": [{"scene_id": "S01", "proof": ["P2"]}, {"scene_id": "S02"}, {"scene_id": "S03"},
                                   {"scene_id": "S04"}]},
             "proof_images": [{"id": "P1", "file": "a.png", "name": "a", "note": "", "scene_id": "S04"},
                              {"id": "P2", "file": "b.png", "name": "b", "note": "", "scene_id": None},
                              {"id": "P3", "file": "c.png", "name": "c", "note": "", "scene_id": None}]}
    out = proof.place(state, ["S01", "S02", "S03", "S04"], [4.0, 4.0, 4.0, 1.0])
    by = {p["id"]: p for p in out["placements"]}
    assert by["P1"]["scene_id"] == "S04" and by["P1"]["source"] == "manual" and "không đủ chỗ" in by["P1"]["skipped"]
    assert by["P2"]["scene_id"] == "S01" and by["P2"]["source"] == "script"
    assert by["P3"]["source"] == "auto" and by["P3"]["scene_id"] in ("S02", "S03")     # cảnh giữa, không đầu/cuối
    assert out["overlays"][0] == [{"image": "b.png", "start": 0.3, "end": 3.3}]        # tối đa 3 giây
    assert out["overlays"][3] == []
    assert by["P2"]["at_seconds"] == 0.3 and len(out["overlays"]) == 4
    # hai ảnh cùng cảnh 2 giây: chia đều thời gian, không vượt cảnh
    two = {"proof_images": [{"id": "P1", "file": "a", "scene_id": "S01"}, {"id": "P2", "file": "b", "scene_id": "S01"}]}
    cards = proof.place(two, ["S01"], [2.0])["overlays"][0]
    assert len(cards) == 2 and cards[-1]["end"] <= 2.0 - proof.TAIL + 1e-6


def test_clean_script_keeps_only_valid_unique_proof_ids():
    raw = {"scenes": [{"prompt_en": "a", "proof": ["p1", "P9"]}, {"prompt_en": "b", "proof": ["P1", "P2"]},
                      {"prompt_en": "c", "proof": "P2"}]}
    out = production.clean_script(raw, 3, {"P1", "P2"})
    assert out["scenes"][0]["proof"] == ["P1"] and out["scenes"][1]["proof"] == ["P2"]
    assert "proof" not in out["scenes"][2]
    assert "proof" not in production.clean_script(raw, 3)["scenes"][0]       # không có ảnh thì bỏ khoá


def test_set_images_copies_keeps_and_numbers(tmp_path):
    src = tmp_path / "upl.png"
    src.write_bytes(png_bytes())
    resolve = lambda fid: {"path": src, "name": f"{fid}.png"}   # noqa: E731
    state = {}
    proof.set_images(state, tmp_path / "job", [{"file_id": "u1", "note": "hoá đơn"}, {"file_id": "u2"}], resolve)
    assert [i["id"] for i in proof.images(state)] == ["P1", "P2"]
    first = Path(proof.images(state)[0]["file"])
    assert first.parent == (tmp_path / "job" / "images").resolve() and first.read_bytes() == src.read_bytes()
    assert "P1: hoá đơn" in proof.prompt_block(state)
    sig = proof.signature(state)
    proof.set_images(state, tmp_path / "job", [{"id": "P1", "note": "ghi chú mới"}, {"file_id": "u3"}], resolve)
    assert [i["id"] for i in proof.images(state)] == ["P1", "P3"] and proof.images(state)[0]["note"] == "ghi chú mới"
    assert first.is_file() and (tmp_path / "job" / "images" / "proof_02.png").is_file()   # gỡ ảnh không xoá file
    assert proof.signature(state) != sig
    with pytest.raises(proof.ProofError):
        proof.set_images(state, tmp_path / "job", [{"id": "P7"}], resolve)
    with pytest.raises(proof.ProofError):
        proof.set_images(state, tmp_path / "job", [{"file_id": "u"}] * 6, resolve)


@needs_ffmpeg
def test_stage_assemble_inserts_proof_image(tmp_path, conn, monkeypatch):
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path, seconds=2)
    folder = runner.job_dir(cfg, job_id)
    clips = {sid: make_clip(tmp_path / f"{sid}.mp4", seconds=2) for sid in ("S01", "S02", "S03")}
    monkeypatch.setattr(attempts, "verified_attempt", lambda c, j, sid: {"output_file": str(clips[sid])})
    img = tmp_path / "bill.png"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=320x200", "-frames:v", "1",
                    str(img)], check=True, capture_output=True)
    state = production.load_state(jobs.get_job(conn, job_id))
    state["scene_ids"] = ["S01", "S02", "S03"]
    state["script"] = {"scenes": [{"scene_id": s} for s in state["scene_ids"]]}
    proof.set_images(state, folder, [{"file_id": "x", "note": "hoá đơn"}], lambda fid: {"path": img, "name": "bill.png"})
    report = production._stage_assemble(cfg, conn, jobs.get_job(conn, job_id), state, folder, print)
    assert report["overlays"]["evidence_images"] == 1 and report["overlays"]["subtitles"] is False
    placed = report["proof_images"][0]
    assert placed["scene_id"] == "S02" and placed["source"] == "auto" and placed["at_seconds"] == pytest.approx(2.3)
    final = folder / "final" / "final.mp4"
    assert final.is_file()
    # khung giữa video lúc ảnh đang hiện: điểm giữa khung phải đỏ (ảnh), không phải hình test
    probe = subprocess.run(["ffmpeg", "-v", "error", "-ss", "3.2", "-i", str(final), "-frames:v", "1",
                            "-vf", "crop=2:2:iw/2:ih/2,scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           check=True, capture_output=True).stdout
    r, g, b = probe[:3]
    assert r > 150 and g < 80 and b < 80, (r, g, b)
    assert json.loads((folder / "reports" / "final_qc.json").read_text(encoding="utf-8"))["proof_images"]
    # file ảnh mất thì dừng rõ ràng, không dựng thiếu
    Path(proof.images(state)[0]["file"]).unlink()
    with pytest.raises(production.Halt):
        production._stage_assemble(cfg, conn, jobs.get_job(conn, job_id), state, folder, print)


# ---------- ảnh minh chứng: qua web ----------
def test_web_proof_upload_start_and_edit(tmp_path):
    cfg, app = app_client(tmp_path)
    with TestClient(app) as c:
        fake = upload(c, "/api/uploads/image", "anh.png", b"not really an image", "image/png")
        assert fake.status_code == 400
        img = upload(c, "/api/uploads/image", "hoa don.png", png_bytes(), "image/png")
        assert img.status_code == 200, img.text
        fid = img.json()["file_id"]
        as_video = post(c, "/api/production/start", {"source": {"kind": "file", "file_id": fid}, "profile_id": "hands_15s"})
        assert as_video.status_code == 400                     # ảnh không dùng làm video nguồn
        bad = post(c, "/api/production/start", {"source": {"kind": "file", "file_id": fid},
                                                "proof_images": [{"file_id": "upl_000000000000"}]})
        assert bad.status_code == 400
        job_id = start_job(c, tmp_path, [{"file_id": fid, "note": "Hoá đơn mua nho"}])
        pr = c.get(f"/api/jobs/{job_id}").json()["production"]["proof"]
        assert pr["editable"] and [i["id"] for i in pr["images"]] == ["P1"] and pr["images"][0]["exists"]
        assert pr["images"][0]["note"] == "Hoá đơn mua nho" and c.get(pr["images"][0]["url"]).status_code == 200
        assert "proof_images" not in (c.get("/api/production/form").json().get("last") or {})
        img2 = upload(c, "/api/uploads/image", "b.png", png_bytes(rgb=(0, 0, 200)), "image/png").json()["file_id"]
        edit = post(c, f"/api/jobs/{job_id}/proof", {"items": [{"id": "P1", "note": "mới", "scene_id": "S01"},
                                                                {"file_id": img2}]})
        assert edit.status_code == 200 and edit.json()["count"] == 2
        pr = c.get(f"/api/jobs/{job_id}").json()["production"]["proof"]
        assert [(i["id"], i["scene_id"], i["note"]) for i in pr["images"]] == [("P1", "S01", "mới"), ("P2", None, "")]
        assert post(c, f"/api/jobs/{job_id}/proof", {"items": [{"note": "thiếu mã"}]}).status_code == 400
        assert post(c, f"/api/jobs/{job_id}/proof", {"items": [{"id": "../x"}]}).status_code == 422
        assert post(c, f"/api/jobs/{job_id}/proof", {"items": []}).json()["count"] == 0
        with db.connect(cfg.db_path) as conn:
            conn.execute("UPDATE jobs SET status='RUNNING' WHERE job_id=?", (job_id,))
        assert post(c, f"/api/jobs/{job_id}/proof", {"items": []}).status_code == 400   # đang chạy: khoá


# ---------- xoá vào thùng rác ----------
def test_delete_moves_folder_to_trash_and_hides_job(tmp_path):
    cfg, app = app_client(tmp_path)
    with TestClient(app) as c:
        job_id = start_job(c, tmp_path)
        keep = start_job(c, tmp_path)
        folder = runner.job_dir(cfg, job_id)
        (folder / "script" / "note.txt").write_text("giữ lại", encoding="utf-8")
        assert "delete" in next(i for i in c.get("/api/production/items").json()["items"]
                                if i["job_id"] == job_id)["actions"]
        assert post(c, f"/api/jobs/{job_id}/delete", {}).status_code == 422             # cần xác nhận
        assert post(c, f"/api/jobs/{job_id}/delete", {"confirm": "yes"}).status_code == 422
        assert post(c, f"/api/jobs/{job_id}/delete", {"confirm": False}).status_code == 400
        conn = db.connect(cfg.db_path)
        conn.execute("UPDATE jobs SET status='RUNNING' WHERE job_id=?", (job_id,))
        refused = post(c, f"/api/jobs/{job_id}/delete", {"confirm": True})
        assert refused.status_code == 400 and "đang chạy" in refused.json()["detail"]
        conn.execute("UPDATE jobs SET status='PAUSED' WHERE job_id=?", (job_id,))
        conn.execute("INSERT INTO generation_attempts (generation_attempt_id, job_id, scene_id, prompt_hash, "
                     "prompt_text, settings_json, status, estimated_credits, credit_source, created_at, updated_at) "
                     "VALUES ('att1', ?, 'S01', 'h', 'p', '{}', 'SUBMITTED', 10, 'flow', ?, ?)",
                     (job_id, db.now(), db.now()))
        refused = post(c, f"/api/jobs/{job_id}/delete", {"confirm": True})
        assert refused.status_code == 400 and "S01" in refused.json()["detail"] and "credit" in refused.json()["detail"]
        assert folder.is_dir()                                                          # bị từ chối: không đổi gì
        conn.execute("UPDATE generation_attempts SET status='VERIFIED' WHERE generation_attempt_id='att1'")
        queued = conn.execute("SELECT COUNT(*) FROM tasks WHERE job_id=? AND status='QUEUED'", (job_id,)).fetchone()[0]
        out = post(c, f"/api/jobs/{job_id}/delete", {"confirm": True})
        assert out.status_code == 200, out.text
        moved = Path(out.json()["trash_folder"])
        assert not folder.exists() and (moved / "script" / "note.txt").read_text(encoding="utf-8") == "giữ lại"
        snap = json.loads((moved / "deleted_job.json").read_text(encoding="utf-8"))
        assert snap["job"]["job_id"] == job_id and snap["attempts"][0]["generation_attempt_id"] == "att1"
        assert out.json()["cancelled_tasks"] == queued
        assert moved.parent == cfg.data_dir / "trash" and trash.trash_folder_of(cfg, job_id) == moved
        row = conn.execute("SELECT deleted_at FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        assert row["deleted_at"]                                                       # dòng DB vẫn giữ
        ids = {i["job_id"] for i in c.get("/api/production/items").json()["items"]}
        assert job_id not in ids and keep in ids
        assert job_id not in {j["job_id"] for j in c.get("/api/jobs").json()["jobs"]}
        assert c.get(f"/api/jobs/{job_id}").status_code == 404
        assert post(c, f"/api/jobs/{job_id}/resume").status_code == 404
        assert post(c, f"/api/jobs/{job_id}/delete", {"confirm": True}).status_code == 404
        with pytest.raises(taskqueue.QueueError):
            taskqueue.enqueue(conn, "production_run", job_id=job_id)
        conn.execute("UPDATE generation_attempts SET status='SUBMITTED' WHERE generation_attempt_id='att1'")
        assert taskqueue.queue_resumes(conn) == []                                     # không tự chạy tiếp mục đã xoá
        assert any(e["kind"] == "job_deleted" for e in conn.execute(
            "SELECT kind FROM events WHERE job_id=?", (job_id,)))
        uploads = list((cfg.data_dir / "uploads").glob("*.mp4"))
        assert len(uploads) == 2                                                       # file tải lên không bị đụng
        conn.close()


def test_change_request_carries_proof_images_and_dialogue(tmp_path, conn):
    cfg = make_config(tmp_path / "data")
    job_id = file_job(conn, cfg, tmp_path, seconds=2)
    img = tmp_path / "a.png"
    img.write_bytes(png_bytes())
    production.set_dialogue_request(conn, job_id, mode="ai", voice="male_south")
    production.set_proof_images(cfg, conn, job_id, [{"file_id": "x", "note": "giấy ATTP", "scene_id": None}],
                                lambda fid: {"path": img, "name": "a.png"})
    conn.execute("UPDATE jobs SET status='REVIEW', review_status='PENDING' WHERE job_id=?", (job_id,))   # giả lập đã dựng xong
    res = production.review(cfg, conn, job_id, "change", "Thêm cảnh rót đá")
    new_state = production.load_state(jobs.get_job(conn, res["new_job_id"]))
    imgs = proof.images(new_state)
    assert [(i["id"], i["note"]) for i in imgs] == [("P1", "giấy ATTP")]
    assert Path(imgs[0]["file"]).is_file() and runner.job_dir(cfg, res["new_job_id"]).resolve() in Path(imgs[0]["file"]).parents
    assert production.dialogue_request(new_state) == {"mode": "ai", "voice": "male_south"}
    with pytest.raises(jobs.JobError):                       # bản cũ đã xong: khoá ảnh
        production.set_proof_images(cfg, conn, job_id, [], lambda fid: None)
