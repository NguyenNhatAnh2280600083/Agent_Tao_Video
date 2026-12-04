"""Kiểm thử bước so giọng đọc giữa các clip. Bộ nhúng giọng là GIẢ LẬP (vector cho sẵn), không cần mô hình thật."""
from __future__ import annotations

import numpy as np
import pytest

from app import jobs, production, voice_check
from app.voice_check import cluster, compare, cosine

from .conftest import make_config
from .test_production import file_job


def vec(*values):
    return np.array(values, dtype=float)


A1, A2, A3 = vec(1, 0.05, 0), vec(1, -0.05, 0.02), vec(0.98, 0, -0.03)     # cùng một người
B1, B2 = vec(0, 1, 0.05), vec(0.03, 1, -0.04)                               # người khác


def item(embedding, seconds=4.0, reason=None):
    return {"speech_seconds": seconds, "embedding": embedding, "reason": reason}


def test_cosine_and_cluster_groups_same_voice():
    assert cosine(A1, A2) > 0.99
    assert cosine(A1, B1) < 0.1
    groups = cluster({"S01": A1, "S02": B1, "S03": A2, "S04": A3}, 0.55)
    assert groups == [["S01", "S03", "S04"], ["S02"]]


def test_compare_consistent():
    r = compare({"S01": item(A1), "S02": item(A2), "S03": item(A3)}, 0.55)
    assert r["verdict"] == "consistent" and r["different"] == []
    assert {c["status"] for c in r["clips"]} == {"same"}


def test_compare_flags_odd_clip_with_low_score():
    r = compare({"S01": item(A1), "S02": item(B1), "S03": item(A2), "S04": item(A3)}, 0.55)
    assert r["verdict"] == "mixed" and r["different"] == ["S02"]
    by = {c["scene_id"]: c for c in r["clips"]}
    assert by["S02"]["status"] == "different" and by["S02"]["score"] < 0.2
    assert by["S01"]["status"] == "same" and by["S01"]["score"] > 0.9
    assert "S02" in r["message"]


def test_compare_skips_clips_without_speech_and_needs_two_judged():
    r = compare({"S01": item(A1), "S02": item(None, 0.0, "no_speech"), "S03": item(None, 0.4, "too_short")}, 0.55)
    assert r["verdict"] == "not_enough"
    assert [c["status"] for c in r["clips"]] == ["same", "no_speech", "too_short"]
    # clip không có lời không bị coi là khác giọng
    r = compare({"S01": item(A1), "S02": item(None, 0.0, "no_speech"), "S03": item(A2)}, 0.55)
    assert r["verdict"] == "consistent"


def test_compare_tie_uses_group_with_first_scene_and_says_so():
    r = compare({"S01": item(A1), "S02": item(B1), "S03": item(A2), "S04": item(B2)}, 0.55)
    assert r["verdict"] == "mixed"
    assert r["dominant"] == ["S01", "S03"] and r["different"] == ["S02", "S04"]
    assert "ngang nhau" in r["message"]


class FakeEmbedder:
    vad_model = None

    def __init__(self, table):
        self.table = table

    def embed_file(self, path):
        return self.table[path.name]


def make_files(tmp_path, names):
    files = {}
    for i, name in enumerate(names, 1):
        p = tmp_path / name
        p.write_bytes(b"x")
        files[f"S{i:02d}"] = p
    return files


def test_check_files_reports_file_and_survives_one_broken_clip(tmp_path):
    cfg = make_config(tmp_path / "data")
    files = make_files(tmp_path, ["a.mp4", "b.mp4", "c.mp4", "d.mp4"])

    class Embedder(FakeEmbedder):
        def embed_file(self, path):
            if path.name == "c.mp4":
                raise RuntimeError("ffmpeg không đọc được")
            return super().embed_file(path)

    emb = Embedder({"a.mp4": item(A1), "b.mp4": item(B1), "d.mp4": item(A2)})
    r = voice_check.check_files(files, cfg, 0.55, embedder=emb)
    by = {c["scene_id"]: c for c in r["clips"]}
    assert by["S03"]["status"] == "error" and "ffmpeg" in by["S03"]["error"]
    assert by["S02"]["status"] == "different"
    assert by["S01"]["file"].endswith("a.mp4")
    assert r["vad"] == "energy"


def test_check_files_without_model_raises_unavailable(tmp_path):
    cfg = make_config(tmp_path / "data")             # data trống: chưa tải mô hình
    files = make_files(tmp_path, ["a.mp4", "b.mp4"])
    with pytest.raises(voice_check.VoiceUnavailable):
        voice_check.check_files(files, cfg, 0.55)


# ---------- nối vào chuỗi sản xuất ----------
def stage_setup(tmp_path, conn, monkeypatch, names=("a.mp4", "b.mp4", "c.mp4"), **voice):
    tmp_path.mkdir(parents=True, exist_ok=True)
    cfg = make_config(tmp_path / "data")
    if voice:
        cfg.raw["voice"] = voice
    job_id = file_job(conn, cfg, tmp_path)
    files = make_files(tmp_path, list(names))
    monkeypatch.setattr(production, "voice_files", lambda conn_, job_id_, ids: dict(files))
    job = jobs.get_job(conn, job_id)
    state = production.load_state(job)
    state["scene_ids"] = list(files)
    folder = tmp_path / "jobfolder"
    (folder / "reports").mkdir(parents=True)
    return cfg, job, state, folder, job_id


def test_stage_mixed_is_recorded_logged_and_never_raises(tmp_path, conn, monkeypatch):
    cfg, job, state, folder, job_id = stage_setup(tmp_path, conn, monkeypatch)
    emb = FakeEmbedder({"a.mp4": item(A1), "b.mp4": item(B1), "c.mp4": item(A2)})
    logs = []
    result = production._voice_stage(cfg, conn, job, state, folder, logs.append, embedder=emb)
    assert result["verdict"] == "mixed" and result["different"] == ["S02"]
    saved = production.load_state(jobs.get_job(conn, job_id))
    assert saved["voice_check"]["verdict"] == "mixed"
    assert (folder / "reports" / "voice_check.json").is_file()
    assert any("CẢNH BÁO" in line for line in logs)
    events = [r["kind"] for r in conn.execute("SELECT kind FROM events WHERE job_id=?", (job_id,))]
    assert "voice_mismatch" in events


def test_stage_skips_when_model_missing(tmp_path, conn, monkeypatch):
    cfg, job, state, folder, job_id = stage_setup(tmp_path, conn, monkeypatch)
    result = production._voice_stage(cfg, conn, job, state, folder, lambda *_: None)   # không bộ nhúng giả → thiếu mô hình
    assert result["verdict"] == "skipped" and "Bỏ qua" in result["message"]


def test_stage_disabled_and_too_few_clips(tmp_path, conn, monkeypatch):
    cfg, job, state, folder, job_id = stage_setup(tmp_path, conn, monkeypatch, enabled=False)
    assert production._voice_stage(cfg, conn, job, state, folder, lambda *_: None)["verdict"] == "skipped"
    cfg, job, state, folder, job_id = stage_setup(tmp_path / "b", conn, monkeypatch, names=("a.mp4",))
    assert production._voice_stage(cfg, conn, job, state, folder, lambda *_: None)["verdict"] == "not_enough"


def test_stage_unexpected_error_becomes_skipped(tmp_path, conn, monkeypatch):
    cfg, job, state, folder, job_id = stage_setup(tmp_path, conn, monkeypatch)

    class Boom(FakeEmbedder):
        def embed_file(self, path):
            raise voice_check.VoiceUnavailable("thiếu thư viện")

    result = production._voice_stage(cfg, conn, job, state, folder, lambda *_: None, embedder=Boom({}))
    assert result["verdict"] == "skipped" and "thiếu thư viện" in result["message"]


def test_voice_view_marks_result_stale_when_clip_replaced(tmp_path, conn, monkeypatch):
    cfg, job, state, folder, job_id = stage_setup(tmp_path, conn, monkeypatch)
    emb = FakeEmbedder({"a.mp4": item(A1), "b.mp4": item(B1), "c.mp4": item(A2)})
    production._voice_stage(cfg, conn, job, state, folder, lambda *_: None, embedder=emb)
    state = production.load_state(jobs.get_job(conn, job_id))
    view = production.voice_view(conn, job_id, state)
    assert view["stale"] is False and len(view["clips"]) == 3
    # cảnh S02 được tạo lại → clip khác file
    new = tmp_path / "b_new.mp4"
    new.write_bytes(b"y")
    files = make_files(tmp_path, ["a.mp4", "b.mp4", "c.mp4"])
    files["S02"] = new
    monkeypatch.setattr(production, "voice_files", lambda *_: dict(files))
    view = production.voice_view(conn, job_id, state)
    assert view["stale"] is True and [c["scene_id"] for c in view["clips"]] == ["S01", "S03"]


def test_config_voice_defaults():
    cfg = make_config("x")
    assert cfg.voice == {"enabled": True, "threshold": 0.55}
    cfg.raw["voice"] = {"threshold": 0.7}
    assert cfg.voice == {"enabled": True, "threshold": 0.7}
