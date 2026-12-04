"""Sản xuất tự động: nguồn → phân tích có bằng chứng → kịch bản → cảnh + prompt → Flow → dựng → chờ duyệt.

Nguyên tắc:
- Không phân tích từ tên công thức: thiếu lời nói/khung hình gốc thì DỪNG và xin file video.
- Không tiêu credit khi người dùng chưa cấp ngân sách: chạy tới lần kiểm tra (không tốn credit) rồi dừng hỏi.
- Chi phí không đọc được KHÔNG bao giờ coi là 0.
- Không gửi lại một lần tạo có thể đã tiêu credit: lần tạo đang mở chỉ được "theo dõi tiếp".
- Dừng ở REVIEW (Chờ anh duyệt). Không tự duyệt, không tự đăng.
- Chạy lại được nhiều lần: bước đã xong được bỏ qua, tiến độ nằm trong SQLite + thư mục công việc.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
from contextlib import ExitStack
from pathlib import Path

from . import (attempts, genconfig, gpu_lock, jobs, media, narration, proof, prompt_library, scenes, voice_audio,
               voice_profiles)
from . import duration_plan as dplan
from .connectors import voice_base
from .db import get_state, log_event, now, set_state, transaction
from .flow import runner
from .flow.errors import MonitorPaused, friendly

STAGES = [
    ("source", "Đang lấy nguồn"),
    ("analyze", "Đang phân tích"),
    ("plan", "Lập kế hoạch thời lượng"),
    ("rules", "Đọc prompt quy tắc"),
    ("script", "Đang viết kịch bản"),
    ("narration", "Đọc lời bằng giọng cá nhân"),   # chế độ "voiceover"; chế độ khác hiện là "Bỏ qua"
    ("scenes", "Đang chuẩn bị scene"),
    ("references", "Ảnh tham chiếu"),
    ("generate", "Đang tạo"),
    ("assemble", "Đang dựng"),
    ("qc", "Đang kiểm tra"),
    ("review", "Chờ anh duyệt"),
]
LABELS = dict(STAGES)
FORM_KEY = "production_form_last"
DEFAULT_PROFILE = "hands_30s"
DEFAULT_TOLERANCE = 1.0
LEGACY_PROFILES = {"hands_15s": "hands_30s"}   # hồ sơ cũ gắn cứng thời lượng; nay thời lượng theo video gốc

PROFILES = [
    {"id": "hands_30s", "name": "Công thức – chỉ thấy tay",
     "description": "Cận cảnh tay và nguyên liệu, không lộ mặt. Không phụ đề, không nhạc, không chữ trên hình. "
                    "Thời lượng theo video gốc.",
     "values": {"style": "hands_only", "subtitles": False, "language": "vi",
                "look": "bright natural daylight kitchen, clean wooden counter, appetizing close-up food shots"}},
    {"id": "product_20s", "name": "Thành phẩm cận cảnh – không người",
     "description": "Chỉ quay nguyên liệu và thành phẩm, không có tay hay người. Không phụ đề, không nhạc, không "
                    "chữ trên hình. Thời lượng theo video gốc.",
     "values": {"style": "no_people", "subtitles": False, "language": "vi",
                "look": "studio food photography lighting, shallow depth of field, slow camera moves"}},
    {"id": "hands_face_ref", "name": "Công thức – có thêm góc mặt người tham chiếu",
     "description": "Phần lớn cảnh quay tay và nguyên liệu như hồ sơ 'chỉ thấy tay', thêm cảnh mở đầu và cảnh kết thấy "
                    "mặt người trong ảnh gương mặt anh tải lên (hoặc 1 khung hình anh chọn từ video gốc), ảnh được "
                    "gắn vào Flow làm thành phần. Không phụ đề, không nhạc, không chữ trên hình. Flow không bảo đảm khuôn mặt giống hệt.",
     "values": {"style": "with_reference_person", "subtitles": False, "language": "vi",
                "look": "bright natural daylight kitchen, clean wooden counter, appetizing close-up food shots"}},
]
REFERENCE_STYLE = "with_reference_person"
STYLE_RULES = {
    "hands_only": "Only hands and kitchen objects are visible; never show a face, a full body or an identifiable "
                  "person.",
    "no_people": "No people and no hands at all; only ingredients, utensils and the finished drink or dish.",
    # Dùng trong lời dặn viết kịch bản; prompt từng cảnh dùng FACE_SHOT_RULE hoặc luật 'hands_only'.
    "with_reference_person": "Mostly close-ups of hands and ingredients; the opening and closing shots show the face "
                             "of the person from the reference image.",
}
FACE_BASE_RULE = ("The person from the attached reference image appears in this shot with the face visible, keeping "
                  "the same face, hair and clothing as in the reference image, naturally preparing or presenting the "
                  "recipe at the counter. Only this one person; no other people.")
FACE_SHOT_RULE = FACE_BASE_RULE + " The person does not talk or sing."
COMMON_RULES = ("No on-screen text, no captions, no logos, no watermark. Audio: natural ambient kitchen sounds "
                "only, no speech, no singing, no music.")
# Cảnh có lời thoại: vẫn không chữ/phụ đề/nhạc; chỉ một câu nói cộng tiếng bếp nhẹ.
DIALOGUE_RULES = ("No on-screen text, no subtitles, no captions, no logos, no watermark. Audio: only this one spoken "
                  "line plus soft natural kitchen sounds; no other voices, no singing, no music.")

# ---------- lời thoại: mô hình viết kịch bản soạn lời, Flow đọc thành tiếng trong clip ----------
DIALOGUE_MODES = [
    {"id": "ai", "name": "AI tự viết lời thoại – Flow đọc thành tiếng",
     "description": "Mô hình viết kịch bản soạn lời thoại tiếng Việt cho từng cảnh (chỉ nói điều có trong video gốc, "
                    "vừa thời lượng cảnh). Lời được đưa vào prompt để Flow tạo giọng nói cùng video. Cảnh quay tay: "
                    "giọng kể ngoài khung hình; cảnh thấy mặt: người tham chiếu nói. Không hiện chữ trên hình, không "
                    "nhạc. Flow không bảo đảm giọng, cách phát âm hay khẩu hình đúng tuyệt đối."},
    {"id": "none", "name": "Không lời thoại – chỉ âm thanh bếp",
     "description": "Không ai nói, không nhạc; lời thuyết minh chỉ lưu trong kịch bản."},
    {"id": "voiceover", "name": "Giọng cá nhân (hồ sơ giọng) – thuyết minh ngoài hình",
     "description": "Mô hình viết kịch bản soạn lời thuyết minh; ứng dụng đọc lời từng cảnh bằng hồ sơ giọng đã chọn "
                    "rồi ghép lên video. Clip Flow được yêu cầu không có lời nói và toàn bộ tiếng của clip bị tắt khi "
                    "dựng (mất cả tiếng động bếp). Chỉ là giọng kể ngoài hình: không đồng bộ khẩu hình, không dùng cho "
                    "cảnh nhân vật nói."},
]
# Lời đọc theo hồ sơ giọng: khoảng đệm trước/sau trong mỗi cảnh (tổng không quá dplan.READ_PAD) và tốc độ ước tính
# khi chưa đo được; sau khi đọc, thời lượng lấy từ file âm thanh thật.
NARRATION_LEAD = 0.15
NARRATION_TAIL = 0.25
NARRATION_RATE = 3.5
DEFAULT_DIALOGUE = "ai"
VOICES = [
    {"id": "female_north", "name": "Nữ – giọng Bắc",
     "prompt": "a warm, clear young female voice with a Northern Vietnamese (Hanoi) accent"},
    {"id": "female_south", "name": "Nữ – giọng Nam",
     "prompt": "a warm, clear young female voice with a Southern Vietnamese (Saigon) accent"},
    {"id": "male_north", "name": "Nam – giọng Bắc",
     "prompt": "a warm, clear young male voice with a Northern Vietnamese (Hanoi) accent"},
    {"id": "male_south", "name": "Nam – giọng Nam",
     "prompt": "a warm, clear young male voice with a Southern Vietnamese (Saigon) accent"},
]
DEFAULT_VOICE = "female_north"


def _voice(voice_id: str | None) -> dict:
    return next((v for v in VOICES if v["id"] == voice_id), VOICES[0])


def dialogue_request(state: dict) -> dict:
    """Công việc tạo trước khi có tùy chọn này: không lời thoại (giữ đúng prompt cũ)."""
    req = state.get("dialogue_request") or {}
    mode = req.get("mode") if req.get("mode") in {m["id"] for m in DIALOGUE_MODES} else "none"
    voice = req.get("voice") if req.get("voice") in {v["id"] for v in VOICES} else DEFAULT_VOICE
    out = {"mode": mode, "voice": voice}
    if mode == "voiceover":
        out["voice_profile_id"] = req.get("voice_profile_id") or None   # None: theo giọng mặc định hệ thống
    return out


def default_personal_voice(conn, cfg) -> dict | None:
    """Giọng mặc định hệ thống nếu đã nghe duyệt và đang dùng được; không có hoặc hỏng → None."""
    try:
        return voice_profiles.snapshot(conn, cfg, None)
    except voice_profiles.VoiceProfileError:
        return None


def preferred_dialogue(conn, cfg, mode: str | None) -> str:
    """Có giọng mặc định đã nghe duyệt → video mới dùng giọng đó đọc lời thay cho giọng Flow ("ai").
    "none" (không lời) và "voiceover" giữ nguyên lựa chọn."""
    mode = mode if mode in {m["id"] for m in DIALOGUE_MODES} else DEFAULT_DIALOGUE
    if mode == "ai" and default_personal_voice(conn, cfg):
        return "voiceover"
    return mode


def set_dialogue_request(conn, job_id: str, *, mode: str, voice: str, voice_profile_id: str | None = None):
    if mode not in {m["id"] for m in DIALOGUE_MODES} or voice not in {v["id"] for v in VOICES}:
        raise ValueError("Lựa chọn lời thoại hoặc giọng đọc không hợp lệ.")
    job = jobs.get_job(conn, job_id)
    state = load_state(job)
    state["dialogue_request"] = {"mode": mode, "voice": voice}
    if mode == "voiceover":
        state["dialogue_request"]["voice_profile_id"] = voice_profile_id or None
    save_state(conn, job_id, state)


def _snapshot_into(cfg, conn, state: dict) -> dict | None:
    """Ghi vào state bản chụp giọng: giọng riêng của công việc → giọng mặc định. Không đổi gì khác."""
    req = dialogue_request(state)
    snap = None
    if req["mode"] == "voiceover":
        snap = voice_profiles.snapshot(conn, cfg, req["voice_profile_id"])
    if snap:
        state["voice_snapshot"] = snap
    else:
        state.pop("voice_snapshot", None)
    return snap


def take_voice_snapshot(cfg, conn, job_id: str) -> dict | None:
    """Chụp cấu hình giọng cho công việc lúc tạo: đổi giọng mặc định sau đó không ảnh hưởng công việc này.
    Chưa có giọng nào → None (bước đọc lời sẽ thử lại rồi dừng báo rõ). Có thể ném VoiceProfileError."""
    state = load_state(jobs.get_job(conn, job_id))
    snap = _snapshot_into(cfg, conn, state)
    save_state(conn, job_id, state)
    return snap


def dialogue_view(state: dict) -> dict:
    req = dialogue_request(state)
    mode = next(m for m in DIALOGUE_MODES if m["id"] == req["mode"])
    out = {"mode": req["mode"], "voice": req["voice"], "label": mode["name"], "note": mode["description"],
           "voice_label": _voice(req["voice"])["name"] if req["mode"] == "ai" else None}
    if req["mode"] == "voiceover":
        snap = state.get("voice_snapshot") or {}
        out["voice_label"] = snap.get("name")
        out["voice_profile_id"] = snap.get("voice_profile_id") or req["voice_profile_id"]
    return out


def spoken_line(text) -> str:
    """Lời đưa vào prompt: một dòng, bỏ dấu ngoặc kép để không vỡ câu trích."""
    text = re.sub(r"[\"“”]", "", str(text or ""))
    return re.sub(r"\s+", " ", text).strip()[:300]


class Halt(Exception):
    """Dừng sản xuất. code None = bước Flow đã tự đặt NEEDS_USER (giữ nguyên mã lỗi của nó)."""

    def __init__(self, code: str | None, message: str = "", step: str | None = None):
        super().__init__(message or code or "")
        self.code, self.step = code, step


class Paused(Exception):
    pass


PAUSED_WHILE_WAITING = ("Đã tạm dừng khi đang chờ Flow tạo clip. Flow vẫn tạo tiếp phía Google; bấm 'Chạy tiếp' để "
                        "theo dõi và tải về (không gửi lại)")


# ---------- hồ sơ + trí nhớ biểu mẫu ----------
def profile(profile_id: str | None) -> dict:
    profile_id = LEGACY_PROFILES.get(profile_id or "", profile_id)
    found = next((p for p in PROFILES if p["id"] == profile_id), None)
    if found is None:
        raise jobs.JobError(f"Không có hồ sơ sản xuất '{profile_id}'.")
    return json.loads(json.dumps(found))


def form_last(conn) -> dict | None:
    raw = get_state(conn, FORM_KEY)
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def remember_form(conn, values: dict):
    with transaction(conn):
        set_state(conn, FORM_KEY, json.dumps(values, ensure_ascii=False))


# ---------- trạng thái ----------
def load_state(job) -> dict:
    try:
        state = json.loads(job["production_json"] or "{}")
    except (ValueError, TypeError):
        state = {}
    state.setdefault("stages", {})
    return state


def save_state(conn, job_id: str, state: dict):
    conn.execute("UPDATE jobs SET production_json=?, updated_at=? WHERE job_id=?",
                 (json.dumps(state, ensure_ascii=False, default=str), now(), job_id))


def _stage(conn, job_id: str, state: dict, key: str, status: str, detail: str = ""):
    state["stages"][key] = {"status": status, "detail": detail, "at": now()}
    save_state(conn, job_id, state)
    if status == "running":
        conn.execute("UPDATE jobs SET current_step=? WHERE job_id=?", (detail or LABELS[key], job_id))


def _done(state: dict, key: str) -> bool:
    return state["stages"].get(key, {}).get("status") in ("done", "skipped")


def _job_config(job) -> dict:
    return json.loads(job["gen_config_json"]) if job["gen_config_json"] else {}


def profile_of(job) -> dict:
    try:
        return json.loads(job["profile_json"]) if job["profile_json"] else profile(DEFAULT_PROFILE)
    except ValueError:
        return profile(DEFAULT_PROFILE)


def scene_count(job) -> int:
    """Chỉ dùng cho công việc cũ chưa có kế hoạch thời lượng."""
    values = profile_of(job)["values"]
    duration = int(_job_config(job).get("duration_seconds") or 8)
    return max(1, min(int(values.get("max_scenes", 4)), math.ceil(int(values.get("target_seconds", 30)) / duration)))


def gen_durations(conn, job) -> tuple[list[int], int | None]:
    """Các độ dài clip model của công việc tạo được (theo danh mục đã đồng bộ, đúng độ phân giải).

    Không có dữ liệu danh mục → chỉ dùng độ dài đã cấu hình (không đoán khả năng của model)."""
    values = _job_config(job)
    configured = int(values.get("duration_seconds") or 0) or None
    model = genconfig.find_model(conn, values.get("model"))
    allowed = {int(v) for v in genconfig.supported_values(model, "duration_seconds")}
    if model is not None:
        by_res = model["capabilities"].get("duration_seconds", {}).get("by_resolution") or {}
        res_allowed = by_res.get(values.get("resolution") or "*")
        if res_allowed:
            allowed = (allowed & {int(v) for v in res_allowed}) if allowed else {int(v) for v in res_allowed}
    if values.get("duration_mode") == "fixed" or not allowed:
        allowed = {configured} if configured else set()
    return sorted(allowed), configured


def duration_request(state: dict) -> dict:
    req = state.get("duration_request") or {}
    count = req.get("scene_count")
    return {"target_seconds": req.get("target_seconds"),
            "tolerance_seconds": float(req.get("tolerance_seconds", DEFAULT_TOLERANCE)),
            "scene_count": int(count) if count else None}


def set_duration_request(conn, job_id: str, *, target_seconds: float | None = None,
                         tolerance_seconds: float | None = None, scene_count: int | None = None):
    """Mục tiêu riêng (mặc định = thời lượng gốc), sai số chấp nhận (mặc định ±1 giây) và số cảnh (mặc định tự tính)."""
    job = jobs.get_job(conn, job_id)
    state = load_state(job)
    state["duration_request"] = {"target_seconds": float(target_seconds) if target_seconds else None,
                                 "tolerance_seconds": DEFAULT_TOLERANCE if tolerance_seconds is None
                                 else float(tolerance_seconds),
                                 "scene_count": int(scene_count) if scene_count else None}
    save_state(conn, job_id, state)


def plan_summary(plan: dict) -> str:
    gens = [s["gen_seconds"] for s in plan["scenes"]]
    groups = ", ".join(f"{gens.count(d)}×{d}s" for d in sorted(set(gens), reverse=True))
    why = {"scene_count": " (đưa về khoảng làm được với số cảnh đã chọn)"}.get(plan.get("target_source"), "")
    picked = " – số cảnh do anh chọn" if plan.get("scene_count_requested") else ""
    text = (f"Gốc {plan['reference']['seconds']:g}s → mục tiêu {plan['target_seconds']:g}s{why}: "
            f"{len(gens)} cảnh ({groups}){picked}")
    if plan.get("trim_seconds"):
        text += f", cắt bớt tổng {plan['trim_seconds']:g}s chia cho các cảnh"
    return text


def _set_plan(conn, job_id: str, state: dict, new: dict, reason: str):
    old = state.get("duration_plan")
    history = list(state.get("plan_history") or [])
    before = len(old["scenes"]) if old else None
    after = len(new["scenes"])
    if before != after:
        history.append({"at": now(), "from": before, "to": after, "reason": reason})
        log_event(conn, "scene_plan_changed", job_id=job_id,
                  detail=f"{before if before is not None else '-'} → {after} cảnh: {reason}")
    state["duration_plan"] = new
    state["plan_history"] = history
    save_state(conn, job_id, state)


def _stage_plan(conn, job, state, folder, evidence, log):
    job_id = job["job_id"]
    _stage(conn, job_id, state, "plan", "running", LABELS["plan"])
    reference = dplan.reference_from_probe(evidence.get("probe"))
    if reference is None:
        _stage(conn, job_id, state, "plan", "blocked", "Chưa đo được thời lượng video gốc")
        raise Halt("NEED_REFERENCE_DURATION", "Chưa biết thời lượng video tham chiếu: cần file video gốc để đo bằng "
                   "ffprobe. Ứng dụng không đoán từ tên hay chú thích và không mặc định số cảnh.", LABELS["plan"])
    durations, preferred = gen_durations(conn, job)
    req = duration_request(state)
    try:
        new = dplan.plan(reference, durations, target_seconds=req["target_seconds"],
                         tolerance=req["tolerance_seconds"], preferred=preferred, scene_count=req["scene_count"])
    except dplan.PlanError as exc:
        _stage(conn, job_id, state, "plan", "blocked", str(exc))
        raise Halt(exc.code, str(exc), LABELS["plan"]) from exc
    _set_plan(conn, job_id, state, new, "lập kế hoạch theo thời lượng video gốc")
    _write(folder / "reports" / "duration_plan.json", new)
    log(plan_summary(new))
    _stage(conn, job_id, state, "plan", "done", plan_summary(new))


def _write(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    path.write_text(text, encoding="utf-8")
    return path


# ---------- các bước nội dung ----------
def _stage_source(cfg, conn, job, state, folder, log, hooks):
    from . import source_fetch
    _stage(conn, job["job_id"], state, "source", "running", LABELS["source"])
    job = _ensure_source_file(conn, dict(job), state, folder, log, hooks)
    evidence = source_fetch.gather_evidence(cfg, conn, dict(job), folder, log=log,
                                            transcribe=hooks.get("transcribe"), fetch_oembed=hooks.get("fetch_oembed"),
                                            describe_frames=hooks.get("describe_frames"))
    summary = f"{len(evidence.get('items') or [])} bằng chứng"
    visual = evidence.get("visual") or {}
    if visual.get("status") == "done":
        summary += f", mô tả {sum(1 for f in visual.get('frames') or [] if f.get('text'))} khung hình"
    if not evidence.get("has_content"):
        dl = state.get("source_download") or {}
        missing = list(evidence.get("missing") or [])
        if dl.get("status") == "failed":
            missing.insert(0, f"tự tải video từ link không được: {dl.get('error')}")
        _stage(conn, job["job_id"], state, "source", "blocked", "; ".join(missing))
        raise Halt("NEED_SOURCE_VIDEO", "Chưa có nội dung của video gốc (lời nói hoặc khung hình): "
                   + "; ".join(missing or ["cần file video gốc"])
                   + ". Ứng dụng không phân tích chỉ từ tên công thức. Có thể tải file video lên để thay thế.",
                   LABELS["source"])
    if state.get("evidence_sig") != evidence.get("inputs_sig"):
        # nguồn đổi (vd. vừa tải file lên): phân tích và kịch bản cũ không còn đúng
        for key in ("analyze", "plan", "rules", "script", "narration", "scenes"):
            if key in state["stages"] and not _has_attempts(conn, job["job_id"]):
                state["stages"].pop(key, None)
        state["evidence_sig"] = evidence.get("inputs_sig")
    _stage(conn, job["job_id"], state, "source", "done", summary)
    return evidence


def source_link(conn, job: dict) -> str | None:
    """Link TikTok của video gốc: link nhập trên form, hoặc cột link của dòng Sheet."""
    from . import source_fetch
    url = job.get("source_video_url")
    if not url:
        url = (source_fetch._sheet_row(conn, job.get("source_stt")) or {}).get("video_url")
    return url if source_fetch.is_tiktok_url(url) else None


def _ensure_source_file(conn, job: dict, state: dict, folder: Path, log, hooks) -> dict:
    """Chưa có file video gốc → tự tải từ link TikTok (yt-dlp, anh đã cho phép). Lỗi thì ghi lại, không dừng ở đây."""
    from . import link_download
    current = Path(job["source_file"]) if job.get("source_file") else None
    if current and current.is_file():
        return job
    url = source_link(conn, job)
    if not url:
        return job
    downloader = hooks.get("download_video") or link_download.download
    rec = {"url": url, "at": now()}
    try:
        path = Path(downloader(url, Path(folder) / "source", log=log))
    except link_download.LinkDownloadError as exc:
        rec.update(status="failed", error=str(exc))
        log(f"Không tự tải được video gốc: {exc}")
    except Exception as exc:  # lỗi bất ngờ: ghi lại, để bước nguồn báo thiếu
        rec.update(status="failed", error=f"{type(exc).__name__}: {str(exc)[:200]}")
        log(f"Không tự tải được video gốc: {rec['error']}")
    else:
        rec.update(status="done", path=str(path), size_bytes=path.stat().st_size)
        conn.execute("UPDATE jobs SET source_file=? WHERE job_id=?", (str(path), job["job_id"]))
        job["source_file"] = str(path)
    state["source_download"] = rec
    save_state(conn, job["job_id"], state)
    return job


def _has_attempts(conn, job_id) -> bool:
    return attempts.attempts_used(conn, job_id) > 0


# Thứ tự đưa bằng chứng cho mô hình chữ: mục có nội dung trước. Ảnh khung hình (keyframe) mô hình chữ không xem được
# nên không đưa vào và không được dẫn làm bằng chứng cho nội dung.
_EVIDENCE_ORDER = {"frame_description": 0, "transcript": 1, "oembed": 2, "probe": 3}
_IMAGE_ONLY = {"keyframe"}


def _text_items(evidence: dict) -> list[dict]:
    items = [i for i in evidence.get("items") or [] if i.get("kind") not in _IMAGE_ONLY]
    return sorted(items, key=lambda i: _EVIDENCE_ORDER.get(i.get("kind"), 5))


def _evidence_block(evidence: dict, limit: int = 9000) -> str:
    lines = []
    for item in _text_items(evidence):
        text = (item.get("text") or "").strip()
        lines.append(f"[{item['id']}] ({item.get('kind')}) {item.get('label')}: {text}")
    out = "\n".join(lines)
    return out[:limit]


ANALYZE_SYSTEM = (
    "Bạn là biên tập viên nội dung video ẩm thực ngắn. Chỉ dựa vào BẰNG CHỨNG được cung cấp (lời nói đã nhận dạng, "
    "chú thích, thông tin file, diễn biến hình ảnh do mô hình đọc ảnh tự mô tả theo thời gian). Diễn biến hình ảnh "
    "viết bằng tiếng Anh và có thể nhầm chi tiết lẻ: chỉ lấy những gì lặp lại hoặc khớp với bằng chứng khác, giữ "
    "đúng thứ tự thời gian để rút ra các bước làm; chi tiết chỉ xuất hiện một lần và mâu thuẫn thì bỏ qua. Dịch đúng "
    "tên nguyên liệu (vd. watermelon = dưa hấu, pineapple = dứa, ginger = gừng, orange = cam). Không bịa nguyên liệu "
    "hay chi tiết không có trong bằng chứng. Mỗi nhận định phải dẫn mã bằng chứng có thật trong danh sách. Trả về DUY "
    "NHẤT một đối tượng JSON, viết tiếng Việt.")


def _analysis_prompt(job, evidence, prof) -> str:
    return (
        f"Yêu cầu thay đổi của người dùng: {job['transformation_request'] or '(không có)'}\n"
        f"Phong cách video mới: {prof['name']}\n\nBẰNG CHỨNG:\n{_evidence_block(evidence)}\n\n"
        "Trả về JSON đúng dạng dưới đây. Thay MỌI chỗ <...> bằng nội dung thật rút từ bằng chứng, không chép lại "
        "chữ trong <...>; mã bằng chứng lấy từ danh sách trên:\n"
        '{"ingredients": [{"vi": "<tên nguyên liệu tiếng Việt>", "en": "<tên đúng như chữ trong bằng chứng>", '
        '"evidence": ["<mã>"]}],\n'
        ' "audience": {"text": "<video mới dành cho ai>", "evidence": ["<mã>"]},\n'
        ' "benefit": {"text": "<người xem được lợi gì khi làm theo công thức>", "evidence": ["<mã>"]},\n'
        ' "value": {"text": "<công thức tạo ra giá trị gì: ví dụ ngon, nhanh, dễ làm, tiết kiệm, hợp với ai; chỉ điều '
        'có trong bằng chứng, không có thì để trống>", "evidence": ["<mã>"]},\n'
        ' "claims": [{"text": "<một ý có trong video gốc>", "evidence": ["<mã>"]}],\n'
        ' "key_steps": ["<từng bước làm theo đúng thứ tự thời gian, chỉ dùng nguyên liệu ở trên>"]}')


# Tên tiếng Việt chấp nhận cho nguyên liệu thông dụng (để bắt lỗi dịch, vd. lemon → "lê"). Không có trong bảng → không kiểm.
INGREDIENT_VI = {
    "watermelon": ["dưa hấu"], "pineapple": ["dứa", "thơm", "khóm"], "ginger": ["gừng"], "lemon": ["chanh"],
    "lime": ["chanh"], "orange": ["cam"], "strawberry": ["dâu"], "apple": ["táo"], "pear": ["lê"],
    "grape": ["nho"], "banana": ["chuối"], "mango": ["xoài"], "carrot": ["cà rốt"], "cucumber": ["dưa leo", "dưa chuột"],
    "celery": ["cần tây"], "beet": ["củ dền", "củ cải đường"], "beetroot": ["củ dền", "củ cải đường"],
    "mint": ["bạc hà"], "honey": ["mật ong"], "coconut": ["dừa"], "kiwi": ["kiwi"], "spinach": ["rau chân vịt", "cải bó xôi"],
    "tomato": ["cà chua"], "passion fruit": ["chanh dây", "chanh leo"], "guava": ["ổi"], "papaya": ["đu đủ"],
    "avocado": ["bơ"], "milk": ["sữa"], "ice": ["đá"], "sugar": ["đường"], "turmeric": ["nghệ"],
}
MIN_FRAMES_FOR_INGREDIENT = 2      # chỉ thấy trong mô tả khung hình → phải xuất hiện ở ít nhất 2 khung
# Chữ do nguồn ghi ra (tên công thức trong Sheet, chú thích TikTok, lời nói): tên nguyên liệu có ở đây là có căn cứ,
# kể cả khi mô hình quên dẫn đúng mã (vd. video không lời, tên chỉ có trong Sheet mà mô hình lại dẫn mô tả khung hình).
SOURCE_TEXT_KINDS = ("sheet_metadata", "oembed", "transcript")


def _singular(en: str) -> str:
    en = " ".join(en.lower().split())
    for suffix, repl in (("berries", "berry"), ("oes", "o"), ("es", ""), ("s", "")):
        if en.endswith(suffix) and en[: -len(suffix)] + repl in INGREDIENT_VI:
            return en[: -len(suffix)] + repl
    return en


def _wrong_translation(vi: str, en: str) -> str | None:
    """Trả tên đúng nếu vi không khớp bảng dịch của en; None nếu khớp hoặc không có trong bảng."""
    names = INGREDIENT_VI.get(_singular(en))
    if not names or not vi:
        return None
    low = vi.lower()
    return None if any(n in low for n in names) else " / ".join(names)


def _is_placeholder(text: str) -> bool:
    t = text.strip().lower()
    return (not t) or "<" in t or t in {"video mới dành cho ai", "người xem được lợi gì", "một ý có trong video gốc",
                                         "các bước làm theo đúng thứ tự trong bằng chứng"}


def analysis_problems(analysis: dict) -> list[str]:
    """Kiểm tra bản phân tích có thật sự rút từ bằng chứng không (không chép câu mẫu, nguyên liệu có trong chữ nguồn)."""
    out = []
    for key, name in (("audience", "khán giả"), ("benefit", "lợi ích")):
        if _is_placeholder(analysis[key]["text"]):
            out.append(f"mục {name} đang để trống hoặc chép câu mẫu")
    bad = [i["vi"] or i["en"] for i in analysis.get("ingredients") or [] if not i["verified"]]
    if bad:
        out.append("nguyên liệu không đủ căn cứ trong bằng chứng đã dẫn: " + ", ".join(bad)
                   + f" (phải có tên trong bằng chứng; nếu chỉ thấy trong mô tả khung hình thì phải xuất hiện ở ít nhất "
                   f"{MIN_FRAMES_FOR_INGREDIENT} khung khác nhau — chỉ thấy một lần thì bỏ, kể cả trong các bước)")
    wrong = [f"{i['en']} là {i['fix']} chứ không phải {i['vi']}" for i in analysis.get("ingredients") or []
             if i.get("fix")]
    if wrong:
        out.append("dịch sai tên nguyên liệu: " + "; ".join(wrong))
    return out


def _word_in(name: str, text: str) -> bool:
    import re
    name = name.strip().lower()
    return bool(name) and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text.lower()) is not None


def _grounded_count(analysis: dict) -> int:
    return sum(1 for i in analysis.get("ingredients") or [] if i["verified"] and not i.get("fix"))


def drop_bad_ingredients(analysis: dict) -> dict:
    """Sau 2 lần vẫn sai: bỏ nguyên liệu không đủ căn cứ / dịch sai, cùng các bước và ý nhắc tới chúng."""
    bad = [i for i in analysis.get("ingredients") or [] if not i["verified"] or i.get("fix")]
    if not bad:
        return analysis
    names = [n for i in bad for n in (i["vi"], i["en"]) if n]

    def clean(text: str) -> bool:
        return not any(_word_in(n, text) for n in names)
    analysis["ingredients"] = [i for i in analysis["ingredients"] if i not in bad]
    analysis["key_steps"] = [st for st in analysis["key_steps"] if clean(st)]
    analysis["claims"] = [c for c in analysis["claims"] if clean(c["text"])]
    analysis["dropped_ingredients"] = [{"vi": i["vi"], "en": i["en"],
                                        "reason": "dịch sai" if i.get("fix") else "không đủ căn cứ"} for i in bad]
    return analysis


def _ids(value, valid: set) -> list[str]:
    if isinstance(value, str):
        value = [value]
    return list(dict.fromkeys(str(v).strip() for v in (value or []) if str(v).strip() in valid))


def _mentions(name: str, text: str) -> bool:
    """Có nhắc tới tên này (nguyên từ, chấp nhận số nhiều tiếng Anh) không — "cam" không khớp "camera"."""
    import re
    name = " ".join(name.lower().split())
    if len(name) < 2:
        return False
    stem = _singular(name)
    forms = {name, stem, stem + "s", stem + "es", stem[:-1] + "ies" if stem.endswith("y") else stem}
    pattern = "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True))
    return re.search(rf"(?<!\w)(?:{pattern})(?!\w)", " ".join(text.lower().split())) is not None


# Từ ghép không phải nguyên liệu (táo bạo, nghệ thuật, cam kết...) và tên màu trong prompt tiếng Anh (orange light,
# lime green): che đi trước khi dò để không báo nhầm. "đường", "đá" quá nhiều nghĩa nên không dò.
NOT_INGREDIENT = ("táo bạo", "nghệ thuật", "nghệ sĩ", "nghệ nhân", "cam kết", "cam đoan", "cam chịu", "lê la", "bơ vơ",
                  "nho nhỏ")
COLOR_USE = r"(?:orange|lime|mint|honey|lemon|tomato|mango|coconut|avocado)(?:[- ](?:colou?r(?:ed|s)?|tones?|hues?|" \
            r"tint(?:ed)?|glow|light|lights|lighting|green|yellow|accents?|backdrop|background|walls?|towel|cloth|" \
            r"apron|shirt|bowl|cup|mug|plate|cutting board))"
AMBIGUOUS_VI = {"đường", "đá"}


def foreign_ingredients(text: str, analysis: dict | None) -> list[str]:
    """Nguyên liệu thông dụng (bảng INGREDIENT_VI) được nhắc trong text mà không có trong danh sách nguyên liệu của
    phân tích; trả tên tiếng Việt. Danh sách nguyên liệu trống → không kiểm (không có gì để so)."""
    import re
    ings = (analysis or {}).get("ingredients") or []
    if not ings or not text:
        return []
    allowed = set()
    for i in ings:
        key = _singular(i.get("en") or "")
        allowed.add(key)
        names = set(INGREDIENT_VI.get(key, [])) | {(i.get("vi") or "").lower().strip()}
        allowed |= {k for k, vis in INGREDIENT_VI.items() if names & set(vis)}    # chanh = lemon = lime
    pairs = [(en, en) for en in INGREDIENT_VI] + [(vi, en) for en, vis in INGREDIENT_VI.items() for vi in vis
                                                  if vi not in AMBIGUOUS_VI]
    pairs += [((i.get("vi") or "").lower().strip(), _singular(i.get("en") or "")) for i in ings if i.get("vi")]
    low = " ".join(text.lower().split())
    for phrase in NOT_INGREDIENT:
        low = re.sub(rf"(?<!\w){re.escape(phrase)}(?!\w)", " ", low)
    low = re.sub(rf"(?<!\w){COLOR_USE}(?!\w)", " ", low)
    found = []
    for name, key in sorted({p for p in pairs if p[0]}, key=lambda p: len(p[0]), reverse=True):  # "chanh dây" trước "chanh"
        stem = _singular(name)
        forms = {name, stem, stem + "s", stem + "es", stem[:-1] + "ies" if stem.endswith("y") else stem}
        pattern = rf"(?<!\w)(?:{'|'.join(re.escape(f) for f in sorted(forms, key=len, reverse=True))})(?!\w)"
        if re.search(pattern, low):
            low = re.sub(pattern, " ", low)
            if key not in allowed:
                vi = (INGREDIENT_VI.get(key) or [name])[0]
                if vi not in found:
                    found.append(vi)
    return found


def drop_foreign_steps(analysis: dict) -> dict:
    """Bỏ bước / ý nhắc nguyên liệu ngoài danh sách (vd. mô tả khung hình thấy cam, chanh một lần nhưng công thức
    không có): kịch bản chỉ được dùng nguyên liệu đã đủ căn cứ."""
    dropped = []
    keep_steps = []
    for st in analysis.get("key_steps") or []:
        bad = foreign_ingredients(st, analysis)
        if bad:
            dropped.append({"text": st, "foreign": bad})
        else:
            keep_steps.append(st)
    keep_claims = []
    for c in analysis.get("claims") or []:
        bad = foreign_ingredients(c["text"], analysis)
        if bad:
            dropped.append({"text": c["text"], "foreign": bad})
        else:
            keep_claims.append(c)
    if dropped:
        analysis["key_steps"], analysis["claims"] = keep_steps, keep_claims
        analysis["dropped_foreign_steps"] = dropped
    return analysis


def clean_analysis(raw: dict, evidence: dict) -> dict:
    texts = {i["id"]: (i.get("text") or "") for i in _text_items(evidence)}
    kinds = {i["id"]: i.get("kind") for i in _text_items(evidence)}
    valid = set(texts)

    def point(value):
        if isinstance(value, dict):
            text, ev = str(value.get("text") or "").strip(), _ids(value.get("evidence"), valid)
        else:
            text, ev = str(value or "").strip(), []
        return {"text": text, "evidence": ev, "supported": bool(ev)}

    claims, dropped = [], 0
    for claim in raw.get("claims") or []:
        c = point(claim)
        if c["text"] and c["supported"]:
            claims.append(c)
        elif c["text"]:
            dropped += 1
    steps = [str(s).strip() for s in raw.get("key_steps") or [] if str(s).strip()][:12]
    ingredients = []
    for ing in raw.get("ingredients") or []:
        if not isinstance(ing, dict):
            continue
        vi, en = str(ing.get("vi") or "").strip(), str(ing.get("en") or "").strip()
        if _is_placeholder(vi + en):
            continue
        ev = _ids(ing.get("evidence"), valid)
        verified, frames_seen = False, 0
        for e in ev:
            if kinds[e] == "frame_description":
                frames_seen += sum(1 for line in texts[e].splitlines() if _mentions(en, line) or _mentions(vi, line))
            elif _mentions(en, texts[e]) or _mentions(vi, texts[e]):
                verified = True
        verified = verified or frames_seen >= MIN_FRAMES_FOR_INGREDIENT
        added = []
        if not verified:   # ứng dụng tự gắn dẫn chứng nếu tên có trong chữ nguồn mà mô hình không dẫn
            added = [e for e in texts if kinds[e] in SOURCE_TEXT_KINDS and e not in ev
                     and (_mentions(en, texts[e]) or _mentions(vi, texts[e]))]
            verified = bool(added)
        entry = {"vi": vi, "en": en, "evidence": ev + added, "verified": verified, "frames_seen": frames_seen}
        if added:
            entry["evidence_added_by_app"] = added
        fix = _wrong_translation(vi, en)
        if fix:
            entry["fix"] = fix
        ingredients.append(entry)
    out = {"ingredients": ingredients, "audience": point(raw.get("audience")), "benefit": point(raw.get("benefit")),
           "value": point(raw.get("value")), "claims": claims, "key_steps": steps, "dropped_unsupported_claims": dropped}
    return out          # khán giả / lợi ích trống hoặc chép mẫu: analysis_problems bắt, cho làm lại một lần rồi mới dừng


def _model(cfg, conn, hooks, purpose: str = "script"):
    if hooks.get("model") is not None:
        return hooks["model"]
    from .connectors import get_script_model
    return get_script_model(cfg, conn, purpose=purpose)


def _ask(model, system: str, user: str, step: str) -> dict:
    from .connectors.base import ConnectorError, ConnectorNotConfigured
    try:
        return model.complete_json(system, user)
    except ConnectorNotConfigured as exc:
        raise Halt("SCRIPT_MODEL_UNAVAILABLE", str(exc), step) from exc
    except ConnectorError as exc:
        raise Halt("SCRIPT_MODEL_FAILED", str(exc), step) from exc


def _stage_analyze(cfg, conn, job, state, folder, evidence, log, hooks):
    _stage(conn, job["job_id"], state, "analyze", "running", LABELS["analyze"])
    model = _model(cfg, conn, hooks, "analyze")
    log(f"Phân tích bằng {model.status().get('name')} ({model.status().get('model')}).")
    prompt = _analysis_prompt(job, evidence, profile_of(job))
    raw = _ask(model, ANALYZE_SYSTEM, prompt, LABELS["analyze"])
    analysis = clean_analysis(raw, evidence)
    problems = analysis_problems(analysis)
    if problems:
        log(f"Bản phân tích chưa đạt: {'; '.join(problems)}. Yêu cầu mô hình phân tích lại một lần.")
        raw = _ask(model, ANALYZE_SYSTEM, prompt + f"\nLƯU Ý: bản trước chưa đạt: {'; '.join(problems)}. Làm lại cho đúng.",
                   LABELS["analyze"])
        first, analysis = analysis, clean_analysis(raw, evidence)
        if _grounded_count(first) > _grounded_count(analysis):   # bản làm lại tệ hơn (vd. bỏ hết dẫn chứng): giữ bản đầu
            log("Bản phân tích làm lại có ít nguyên liệu đủ căn cứ hơn bản đầu; dùng lại bản đầu.")
            analysis = first
        problems = analysis_problems(analysis)
        if problems and any(i["verified"] and not i.get("fix") for i in analysis["ingredients"]):
            analysis = drop_bad_ingredients(analysis)
            if analysis.get("dropped_ingredients"):
                log("Bỏ nguyên liệu không đủ căn cứ / dịch sai: "
                    + ", ".join(f"{d['vi'] or d['en']} ({d['reason']})" for d in analysis["dropped_ingredients"]))
            problems = analysis_problems(analysis)
    if problems:
        _write(folder / "script" / "analysis_rejected.json", analysis)
        raise Halt("SCRIPT_MODEL_FAILED", "Mô hình viết kịch bản phân tích sai sau 2 lần: " + "; ".join(problems)
                   + ". Ứng dụng không dùng bản phân tích này (đã lưu analysis_rejected.json để anh xem). Có thể chọn "
                   "mô hình viết kịch bản lớn hơn rồi chạy lại.", LABELS["analyze"])
    analysis = drop_foreign_steps(analysis)
    for d in analysis.get("dropped_foreign_steps") or []:
        log(f"Bỏ bước/ý nhắc nguyên liệu không có trong danh sách ({', '.join(d['foreign'])}): {d['text']}")
    analysis["model"] = {k: model.status().get(k) for k in ("provider", "name", "model")}
    _write(folder / "script" / "analysis.json", analysis)
    state["analysis"] = analysis
    note = f"{len(analysis['claims'])} ý có dẫn chứng"
    if analysis.get("ingredients"):
        note += ", nguyên liệu: " + ", ".join(i["vi"] or i["en"] for i in analysis["ingredients"])
    if analysis.get("dropped_ingredients"):
        note += f", bỏ {len(analysis['dropped_ingredients'])} nguyên liệu không đủ căn cứ"
    if analysis["dropped_unsupported_claims"]:
        note += f", bỏ {analysis['dropped_unsupported_claims']} ý không có dẫn chứng"
    if analysis.get("dropped_foreign_steps"):
        note += f", bỏ {len(analysis['dropped_foreign_steps'])} bước/ý có nguyên liệu ngoài danh sách"
    _stage(conn, job["job_id"], state, "analyze", "done", note)


SCRIPT_SYSTEM = (
    "Bạn là đạo diễn video ẩm thực ngắn dọc. Viết kịch bản mới dựa trên phân tích có dẫn chứng; không thêm bước "
    "hay nguyên liệu không có trong phân tích. Lời thuyết minh tiếng Việt gần gũi, đúng trọng tâm, nói rõ công thức "
    "mang lại lợi ích và giá trị gì cho người xem (chỉ theo phân tích); nếu value trong phân tích trống thì trường "
    "value chỉ nói lại benefit bằng lời khác; không thêm dinh dưỡng (vitamin, chất xơ...), công dụng sức khỏe, giảm "
    "cân hay hương vị mà phân tích không nêu. Không bao giờ chèn chữ lên video. prompt_en là mô tả "
    "hình ảnh bằng tiếng Anh cho mô hình tạo video: chủ thể, hành động, góc máy, ánh sáng; gọi nguyên liệu bằng tên "
    "tiếng Anh (trường en trong phân tích), không để chữ tiếng Việt trong prompt_en. Trả về DUY NHẤT JSON.")


def _duration_block(plan: dict | None, count: int, duration: int, rate: float = dplan.READ_RATE) -> str:
    if not plan:
        return (f"Số cảnh: đúng {count}, mỗi cảnh {duration} giây (tổng khoảng {count * duration} giây), lời "
                f"thuyết minh mỗi cảnh tối đa {dplan.max_syllables(duration, rate)} từ.\n")
    lines = [f"- S{s['index']:02d}: phần được dùng trong video {s['use_seconds']:g} giây (clip tạo dài "
             f"{s['gen_seconds']} giây), lời thuyết minh tối đa {dplan.max_syllables(s['use_seconds'], rate)} từ"
             for s in plan["scenes"]]
    return (f"Thời lượng: video gốc {plan['reference']['seconds']:g} giây; video mới đúng {plan['target_seconds']:g} "
            f"giây, chia ĐÚNG {len(plan['scenes'])} cảnh theo thứ tự:\n" + "\n".join(lines) + "\n"
            "Mỗi cảnh có một mục tiêu rõ ràng (một bước hoặc hành động chính) và hoàn tất hành động chính trong phần "
            "được dùng. Không chia đôi một hành động quan trọng sang hai cảnh. Không thêm cảnh độn, không kéo dài lời "
            "cho đủ thời lượng; lời thuyết minh vừa với thời lượng của cảnh.\n")


def _dialogue_block(dialogue: dict | None, prof: dict) -> str:
    mode = (dialogue or {}).get("mode")
    if mode not in ("ai", "voiceover"):
        return "narration_vi chỉ lưu trong kịch bản: không ai đọc, không chèn chữ lên video.\n"
    if mode == "voiceover":
        who = ("Giọng kể ngoài khung hình. prompt_en chỉ tả hình ảnh: không tả ai đang nói, không trích lời, không "
               "yêu cầu nhân vật mấp máy môi.")
        header = ("Lời đọc: narration_vi là LỜI THUYẾT MINH tiếng Việt sẽ được ứng dụng đọc thành tiếng ngoài khung "
                  "hình bằng một giọng đã chọn (không hiện chữ; không ai trong hình nói).\n")
    else:
        who = ("Cảnh mở đầu và cảnh kết: người trong ảnh tham chiếu nói trực tiếp với máy quay; các cảnh khác: giọng "
               "kể ngoài khung hình." if prof["values"].get("style") == REFERENCE_STYLE
               else "Giọng kể ngoài khung hình, không thấy người nói.")
        header = ("Lời thoại: narration_vi là LỜI THOẠI tiếng Việt mà mô hình tạo video sẽ đọc thành tiếng trong cảnh "
                  "(không hiện chữ).\n")
    return (header +
            "- Giọng: như một người bạn đang chỉ người xem làm món này ngay trong bếp nhà mình: gần gũi, ấm áp, nói "
            "chuyện tự nhiên; xưng mình, gọi người xem là các bạn hoặc bạn; câu đời thường, dễ hiểu, không văn vẻ, "
            "không giọng quảng cáo.\n"
            "- Được nói nhiều hơn một chút: mỗi cảnh hai đến ba câu, dùng khoảng bảy đến mười phần số từ cho phép "
            "của cảnh (không vượt quá); câu nào cũng đúng trọng tâm, không vòng vo, không lặp ý, không nói chung "
            "chung.\n"
            "- Mạch lời: cảnh đầu nói ngay đây là món gì và người xem được lợi gì khi làm (lấy từ benefit trong phân "
            "tích) để giữ chân người xem; các cảnh giữa nói đúng bước đang làm trong cảnh (theo key_steps), nói rõ làm "
            "gì, với nguyên liệu nào; cảnh cuối tóm lại giá trị công thức mang lại cho người xem (value, benefit, "
            "audience) rồi rủ nhẹ nhàng làm thử.\n"
            "- Muốn nói nhiều hơn thì nói kỹ hơn về chính bước đang làm hoặc nhắc lại lợi ích có trong phân tích. "
            "TUYỆT ĐỐI không tự nghĩ ra mẹo, lý do, công dụng, mùi vị hay tác dụng của nguyên liệu nếu phân tích "
            "không nói tới.\n"
            "- Lợi ích và giá trị chỉ lấy từ các mục có supported là true trong phân tích; không bịa công dụng chữa "
            "bệnh, số liệu hay cam kết sức khỏe; mục nào trống hoặc không có dẫn chứng thì không nói tới.\n"
            "- Viết số bằng chữ; không emoji, không hashtag, không ký hiệu, không dấu ngoặc kép. Lời các cảnh nối "
            f"thành một mạch kể liền. {who}\n")


def speech_rate(dialogue: dict | None) -> float:
    """Lời Flow đọc thành tiếng: tính theo tốc độ nói; lời đọc bằng hồ sơ giọng: tốc độ ước tính riêng (sau đó đo
    file thật); không lời thoại: theo tốc độ đọc phụ đề."""
    mode = (dialogue or {}).get("mode")
    return {"ai": dplan.SPEAK_RATE, "voiceover": NARRATION_RATE}.get(mode, dplan.READ_RATE)


def _script_prompt(job, analysis, prof, count: int, duration: int, plan: dict | None = None,
                   feedback: str = "", dialogue: dict | None = None, proof_text: str = "",
                   library_text: str = "") -> str:
    values = prof["values"]
    return (
        f"Phân tích:\n{json.dumps(analysis, ensure_ascii=False)}\n\n"
        f"Yêu cầu thay đổi: {job['transformation_request'] or '(không có)'}\n"
        f"Hình ảnh: {STYLE_RULES.get(values.get('style'), '')} Look: {values.get('look', '')}\n"
        + _duration_block(plan, count, duration, speech_rate(dialogue))
        + _dialogue_block(dialogue, prof)
        + proof_text
        + library_text
        + (f"LƯU Ý: bản trước chưa đạt: {feedback} Viết lại cho đúng.\n" if feedback else "") +
        "Trả về JSON đúng dạng:\n"
        '{"title": "tiêu đề video", "hook": "câu mở đầu", "audience": "dành cho ai", "benefit": "lợi ích",\n'
        ' "value": "giá trị công thức mang lại",\n'
        ' "continuity_bible": "mô tả cố định bằng tiếng Anh: bàn bếp, dụng cụ, màu sắc, ánh sáng dùng chung mọi cảnh",\n'
        ' "scenes": [{"scene_id": "S01", "narration_vi": "lời thuyết minh ngắn", "on_screen_text_vi": "chữ nhấn ngắn",\n'
        '   "visual_vi": "mô tả hình tiếng Việt", "prompt_en": "English video prompt"}]}')


def face_positions(count: int) -> set[int]:
    """Vị trí (1..count) của cảnh thấy mặt người tham chiếu: cảnh mở đầu và cảnh kết (video 1 cảnh: cảnh đó)."""
    if count <= 0:
        return set()
    return {1, count}


def build_prompt(scene: dict, bible: str, prof: dict, timing: dict | None = None, *, face: bool = False,
                 dialogue: dict | None = None) -> str:
    """dialogue = {"mode": "ai", "voice": ...} → lời narration_vi của cảnh được đưa vào prompt để Flow đọc."""
    values = prof["values"]
    style = values.get("style")
    line = spoken_line(scene.get("narration_vi")) if dialogue and dialogue.get("mode") == "ai" else ""
    if face:
        rule = FACE_BASE_RULE if line else FACE_SHOT_RULE
    elif style == REFERENCE_STYLE:
        rule = STYLE_RULES["hands_only"]
    else:
        rule = STYLE_RULES.get(style, STYLE_RULES["hands_only"])
    pace = ""
    if timing and timing["use_seconds"] < timing["gen_seconds"] - 0.05:
        pace = (f"Pacing: the main action starts right away and is complete within the first "
                f"{timing['use_seconds']:.1f} seconds.")
    speech, closing = "", COMMON_RULES
    if line:
        voice = _voice(dialogue.get("voice"))["prompt"]
        if face:
            speech = f'The person looks at the camera and says in Vietnamese, in {voice}: "{line}"'
        else:
            speech = f'An off-screen narrator, never shown on screen, says in Vietnamese, in {voice}: "{line}"'
        end = f"{timing['use_seconds']:.1f} seconds" if timing else "the clip ends"
        speech += f" The line starts within the first second and is fully spoken before {end}."
        closing = DIALOGUE_RULES
    parts = [scene["prompt_en"].strip(), pace, f"Continuity: {bible.strip()}" if bible else "",
             f"Look: {values.get('look')}" if values.get("look") else "",
             "Vertical 9:16 framing.", rule, speech, closing]
    return " ".join(p for p in parts if p)[:3000]


def script_items(raw: dict) -> list[dict]:
    return [s for s in raw.get("scenes") or [] if isinstance(s, dict) and str(s.get("prompt_en") or "").strip()]


def clean_script(raw: dict, count: int, proof_ids: set[str] | None = None, narration_chars: int = 200) -> dict:
    """proof_ids: mã ảnh minh chứng hợp lệ; mỗi ảnh chỉ giữ ở cảnh đầu tiên mô hình gợi ý.
    narration_chars: trần ký tự lời mỗi cảnh (lời đọc bằng hồ sơ giọng cần rộng hơn để không bị cắt giữa câu)."""
    items = script_items(raw)
    if not items:
        raise Halt("SCRIPT_MODEL_FAILED", "Kịch bản không có cảnh nào có prompt.", LABELS["script"])
    out_scenes, used = [], set()
    for n, s in enumerate(items[:count], start=1):
        scene = {"scene_id": f"S{n:02d}", "narration_vi": str(s.get("narration_vi") or "").strip()[:narration_chars],
                 "on_screen_text_vi": str(s.get("on_screen_text_vi") or "").strip()[:80],
                 "visual_vi": str(s.get("visual_vi") or "").strip()[:400],
                 "prompt_en": str(s["prompt_en"]).strip()[:1500]}
        ids = proof.clean_ids(s.get("proof"), proof_ids or set(), used)
        if ids:
            scene["proof"] = ids
        out_scenes.append(scene)
    return {k: str(raw.get(k) or "").strip()[:300] for k in ("title", "hook", "audience", "benefit", "value")} | {
        "continuity_bible": str(raw.get("continuity_bible") or "").strip()[:800], "scenes": out_scenes}


# Lời hứa về dinh dưỡng / sức khỏe / làm đẹp: chỉ được nói khi chính phân tích (có dẫn chứng) đã nêu.
HEALTH_TERMS = ("vitamin", "khoáng chất", "chất xơ", "chất chống oxy hóa", "dinh dưỡng", "sức khỏe", "giảm cân",
                "giảm mỡ", "đốt mỡ", "detox", "thải độc", "giải độc", "chữa", "miễn dịch", "đề kháng", "đẹp da",
                "tiêu hóa", "huyết áp", "đường huyết", "tiểu đường", "cholesterol", "ung thư", "calo", "trẻ hóa",
                "bổ dưỡng", "bổ máu", "mát gan", "thanh nhiệt", "thanh lọc")


def unsupported_terms(script: dict, analysis: dict | None) -> list[str]:
    """Từ về dinh dưỡng/sức khỏe có trong kịch bản (lời, tiêu đề, lợi ích, giá trị) mà phân tích không có."""
    said = " ".join([str(script.get(k) or "") for k in ("title", "hook", "benefit", "value")]
                    + [s.get("narration_vi") or "" for s in script.get("scenes", [])]).lower()
    known = json.dumps(analysis or {}, ensure_ascii=False).lower()
    return [t for t in HEALTH_TERMS if re.search(rf"(?<!\w){re.escape(t)}(?!\w)", said) and t not in known]


def spoken_problems(script: dict, dialogue: dict | None, plan: dict | None = None,
                    analysis: dict | None = None) -> str:
    """Lỗi cần viết lại: ý dinh dưỡng/sức khỏe ngoài phân tích (mọi chế độ); với lời thoại Flow đọc thành tiếng
    thêm: chữ số, ký hiệu, dấu ngoặc kép (đọc sai, đọc vấp) hoặc nói quá ít so với thời lượng."""
    out = []
    foreign = {}
    for sc in script.get("scenes", []):
        for name in foreign_ingredients(" ".join(str(sc.get(k) or "") for k in
                                                 ("narration_vi", "on_screen_text_vi", "visual_vi", "prompt_en")),
                                        analysis):
            foreign.setdefault(name, []).append(sc["scene_id"])
    if foreign:
        allowed = ", ".join(i["vi"] or i["en"] for i in analysis["ingredients"])
        out.append("Kịch bản dùng nguyên liệu không có trong phân tích: "
                   + "; ".join(f"{n} (cảnh {', '.join(ids)})" for n, ids in foreign.items())
                   + f". Chỉ dùng: {allowed}; viết lại các cảnh đó bằng bước có trong phân tích.")
    extra = unsupported_terms(script, analysis) if analysis is not None else []
    if extra:
        out.append(f"Kịch bản nói tới {', '.join(extra)} nhưng phân tích không có; bỏ các ý đó, chỉ nói lợi ích và "
                   "giá trị có trong phân tích.")
    if not (dialogue and dialogue.get("mode") in ("ai", "voiceover")):
        return " ".join(out)
    bad =[s["scene_id"] for s in script["scenes"] if re.search(r"[0-9%&@#*/\"“”]", s["narration_vi"])]
    if bad:
        out.append(f"Lời thoại cảnh {', '.join(bad)} còn chữ số, ký hiệu hoặc dấu ngoặc kép; viết số và đơn vị bằng "
                   "chữ (ví dụ năm mươi gam), bỏ ký hiệu và dấu ngoặc kép.")
    if plan and len(plan["scenes"]) == len(script["scenes"]):
        limits = [dplan.max_syllables(s["use_seconds"], speech_rate(dialogue)) for s in plan["scenes"]]
        said = sum(dplan.syllables(s["narration_vi"]) for s in script["scenes"])
        if limits and said < 0.55 * sum(limits):
            out.append(f"Lời thoại còn ngắn ({said} trên {sum(limits)} từ cho phép): mỗi cảnh nói thêm một câu về chính "
                       "bước đang làm hoặc lợi ích, giá trị có trong phân tích; không vượt số từ cho phép của cảnh, "
                       "không thêm ý ngoài phân tích.")
    return " ".join(out)


def _stage_rules(cfg, conn, job, state, log, hooks):
    """AI đọc quy tắc/prompt mẫu anh đã nạp và rút bảng kiểm, rồi bước viết kịch bản mới chạy theo đó.
    Chưa nạp gì → bỏ qua (không gọi mô hình). Mô hình đọc lỗi → vẫn viết kịch bản theo nguyên văn quy tắc."""
    from .connectors.base import ConnectorError, ConnectorNotConfigured
    job_id = job["job_id"]
    text = prompt_library.block(conn)
    if _done(state, "script"):
        _stage(conn, job_id, state, "rules", "skipped", "Kịch bản đã viết trước bước này.")
        return
    if not text:
        state.pop("rules_digest", None)
        _stage(conn, job_id, state, "rules", "skipped", "Chưa nạp quy tắc nào (tab Prompt mẫu) — viết kịch bản theo mặc định.")
        return
    items = prompt_library.select(prompt_library._load(conn))[0]
    n_rules = sum(1 for i in items if i["kind"] == "rule")
    n_examples = len(items) - n_rules
    read = f"{n_rules} quy tắc, {n_examples} prompt mẫu"
    _stage(conn, job_id, state, "rules", "running", f"AI đang đọc {read}")
    log(f"AI đọc {read} trong thư viện prompt trước khi viết kịch bản.")
    try:
        digest = prompt_library.read_rules(_model(cfg, conn, hooks), text)
    except (ConnectorError, ConnectorNotConfigured) as exc:
        state.pop("rules_digest", None)
        log(f"AI chưa rút được bảng kiểm ({exc}); kịch bản vẫn viết theo nguyên văn quy tắc.")
        _stage(conn, job_id, state, "rules", "done", f"Đã nạp {read} (chưa rút được bảng kiểm, dùng nguyên văn)")
        return
    if digest["checklist"] or digest["style"]:
        state["rules_digest"] = digest
        detail = f"Đã đọc {read}; rút {len(digest['checklist'])} mục cần tuân theo"
    else:
        state.pop("rules_digest", None)
        detail = f"Đã đọc {read} (AI không rút được bảng kiểm, dùng nguyên văn)"
    _stage(conn, job_id, state, "rules", "done", detail)


def _stage_script(cfg, conn, job, state, folder, log, hooks):
    _stage(conn, job["job_id"], state, "script", "running", LABELS["script"])
    plan = state.get("duration_plan")
    duration = int(_job_config(job).get("duration_seconds") or 8)
    count = len(plan["scenes"]) if plan else scene_count(job)
    prof, model = profile_of(job), _model(cfg, conn, hooks)
    base = state.get("narration_feedback") or ""   # lời đọc thật đã đo dài quá: giữ nguyên yêu cầu rút gọn khi viết lại
    feedback, problem, script, fitted = base, "", None, None
    dialogue, usable = dialogue_request(state), None
    chars = 400 if dialogue["mode"] == "voiceover" else 200
    library_text = prompt_library.block(conn)   # quy tắc + prompt mẫu anh đã nạp (rỗng nếu chưa có)
    if library_text:
        checklist = prompt_library.digest_block(state.get("rules_digest"), library_text)   # bảng kiểm AI rút ở bước "rules"
        log("Viết kịch bản theo thư viện prompt anh đã nạp (tab Prompt mẫu)"
            + (" và bảng kiểm AI đã đọc." if checklist else "."))
        library_text += checklist
    busy = gpu_lock.holder()
    if busy:   # nói rõ vì sao bước này đứng yên: mô hình viết đang đợi card đồ họa
        log(f"Đang đợi {busy} dùng xong card đồ họa rồi mới viết kịch bản.")
        _stage(conn, job["job_id"], state, "script", "running", f"Đang đợi {busy} xong")
    for attempt in range(2):   # viết lại tối đa 1 lần nếu lệch kế hoạch; vẫn lệch thì dừng báo rõ, không cắt âm thầm
        raw = _ask(model, SCRIPT_SYSTEM, _script_prompt(job, state["analysis"], prof, count, duration, plan, feedback,
                                                dialogue, proof.prompt_block(state), library_text),
                   LABELS["script"])
        got = len(script_items(raw))
        problem = ""
        if plan and got != count:
            problem = f"bản trước có {got} cảnh, kế hoạch thời lượng cần đúng {count} cảnh."
        else:
            script = clean_script(raw, count, {i["id"] for i in proof.images(state)}, chars)
            if plan:
                try:
                    fitted = dplan.refit(plan, [s["narration_vi"] for s in script["scenes"]], speech_rate(dialogue))
                except dplan.PlanError as exc:
                    problem = f"{exc} Rút ngắn lời thuyết minh."
        if not problem:
            # đang rút gọn theo số đo thật thì không đòi "nói thêm cho đủ"
            style = spoken_problems(script, dialogue, None if base else plan, state["analysis"])
            if not style:
                break
            if attempt:      # lần viết lại vẫn còn lỗi nhỏ: giữ bản dùng được, ghi rõ để anh sửa lúc duyệt
                log(f"Kịch bản còn lỗi sau khi viết lại: {style} Anh xem lại ở bước duyệt.")
                break
            usable = (script, fitted)
            log(f"Kịch bản cần sửa: {style} Yêu cầu mô hình viết lại một lần.")
            feedback = f"{base} {style}".strip()
            continue
        log(f"Kịch bản chưa khớp kế hoạch thời lượng: {problem} Yêu cầu mô hình viết lại một lần.")
        feedback = f"{base} {problem}".strip()
    if problem and usable:   # bản viết lại hỏng nặng hơn: quay về bản đầu (chỉ lỗi nhỏ về cách viết)
        (script, fitted), problem = usable, ""
        log("Bản viết lại lệch kế hoạch; giữ bản đầu (chỉ còn lỗi về cách viết, anh xem lại ở bước duyệt).")
    if problem:
        raise Halt("SCRIPT_DURATION_INFEASIBLE",
                   f"Kịch bản chưa khớp kế hoạch thời lượng sau 2 lần viết: {problem} Ứng dụng không tự cắt bớt cảnh "
                   "hay lời; anh chỉnh yêu cầu (hoặc thời lượng mục tiêu) rồi chạy lại.", LABELS["script"])
    if fitted is not None:
        _set_plan(conn, job["job_id"], state, fitted, "chia lại phần cắt theo lời thuyết minh")
        _write(folder / "reports" / "duration_plan.json", fitted)
    script["title"] = script["title"] or (job["recipe_name"] or "Video mới")
    _write(folder / "script" / "script.json", script)
    md = [f"# {script['title']}", "", f"Mở đầu: {script['hook']}", f"Dành cho: {script['audience']}",
          f"Lợi ích: {script['benefit']}", f"Giá trị: {script.get('value', '')}", ""]
    for s in script["scenes"]:
        md += [f"## {s['scene_id']}", f"- Thuyết minh: {s['narration_vi']}", f"- Chữ nhấn: {s['on_screen_text_vi']}",
               f"- Hình: {s['visual_vi']}"]
        if s.get("proof"):
            md.append(f"- Ảnh minh chứng chèn lúc dựng: {', '.join(s['proof'])}")
        md.append("")
    _write(folder / "script" / "script.md", "\n".join(md))
    conn.execute("UPDATE jobs SET script_path=?, script_version=script_version+1 WHERE job_id=?",
                 (str(folder / "script" / "script.json"), job["job_id"]))
    state["script"] = script
    _stage(conn, job["job_id"], state, "script", "done", f"{len(script['scenes'])} cảnh")


# ---------- lời đọc bằng hồ sơ giọng (chế độ "voiceover") ----------
def _narration_voice(cfg, conn, state: dict):
    """(bản ghi giọng, công cụ) theo bản chụp của công việc. Không bao giờ tự lấy giọng khác."""
    snap = state.get("voice_snapshot")
    try:
        snap = snap or _snapshot_into(cfg, conn, state)
        if not snap:
            raise Halt("VOICE_PROFILE_MISSING", "Công việc cần giọng riêng nhưng chưa chọn giọng và chưa có giọng mặc "
                       "định đã nghe duyệt.", LABELS["narration"])
        record = voice_profiles.from_snapshot(conn, cfg, snap)
    except voice_profiles.VoiceProfileError as exc:
        raise Halt("VOICE_PROFILE_UNAVAILABLE", str(exc), LABELS["narration"]) from exc
    provider = voice_base.get_provider(cfg, record["provider"])
    info = provider.info()
    if not info.get("configured"):
        raise Halt("VOICE_NOT_CONFIGURED", info.get("message") or "Công cụ giọng chưa sẵn sàng.", LABELS["narration"])
    return record, provider


def _speak(cfg, provider, record: dict, state: dict, folder: Path, hooks: dict) -> list[dict | None]:
    """Đọc lời từng cảnh rồi kiểm tra từng file. Ghi state["narration"] (ok=False cho tới khi qua mọi bước).
    Trả danh sách theo cảnh, None = cảnh không có lời."""
    scenes_in = state["script"]["scenes"]
    texts = [s["narration_vi"] for s in scenes_in]
    targets = [folder / "voice" / f"{s['scene_id']}.wav" for s in scenes_in]
    try:
        with voice_profiles.synth_lock():
            made = narration.synthesize_scenes(provider, record, texts, targets)
    except voice_base.VoiceError as exc:
        raise Halt(exc.code, str(exc), LABELS["narration"]) from exc
    tools = hooks.get("voice_tools") or voice_profiles.check_tools(cfg)
    transcribe = (hooks["narration_transcribe"] if "narration_transcribe" in hooks
                  else voice_profiles.transcriber(folder / "voice"))
    rows, failed = [], []
    for scene, one in zip(scenes_in, made):
        sid = scene["scene_id"]
        if one is None:
            rows.append({"scene_id": sid, "file": None, "seconds": 0.0, "text": scene["narration_vi"], "joins": [],
                         "checks": [], "match": None, "similarity": None})
            continue
        try:
            result = narration.check(Path(one["file"]), scene["narration_vi"], vad_model=tools.get("vad_model"),
                                     embedder=tools.get("embedder"), sample=Path(record["sample_path"]),
                                     transcribe=transcribe)
        except voice_audio.SampleError as exc:
            raise Halt("VOICE_CHECK_FAILED", f"Cảnh {sid}: không kiểm tra được lời đọc: {exc}",
                       LABELS["narration"]) from exc
        rows.append({"scene_id": sid, "file": one["file"], "seconds": one["seconds"], "text": scene["narration_vi"],
                     "joins": one["joins"], "checks": result["checks"], "match": result["match"],
                     "similarity": result["similarity"]})
        if result["blocking"]:
            failed.append(f"cảnh {sid}: {' '.join(result['blocking'])}")
    costs = list(dict.fromkeys(c for one in made if one for c in one["cost"]))
    state["narration"] = {
        "ok": False, "voice_profile_id": record["voice_profile_id"], "voice_name": record["name"],
        "source": record.get("provider_kind"), "provider": record["provider"],
        "model": next((one["model"] for one in made if one and one.get("model")), record.get("model")),
        "lead": NARRATION_LEAD, "scenes": rows, "cost": costs or [provider.info().get("cost_note")], "at": now()}
    if failed:
        raise Halt("VOICE_CHECK_FAILED", "Lời đọc không đạt kiểm tra: " + "; ".join(failed), LABELS["narration"])
    return made


def _fit_narration(job, plan: dict | None, made: list[dict | None]) -> tuple[str, dict | None]:
    """Căn cảnh theo thời lượng đo thật. Trả (vấn đề, kế hoạch mới). Không tăng tốc, không cắt lời."""
    needs = [one["seconds"] + NARRATION_LEAD + NARRATION_TAIL if one else 0.0 for one in made]
    if not plan or len(plan["scenes"]) != len(made):
        clip = float(_job_config(job).get("duration_seconds") or 8)
        over = [f"S{i:02d} cần {n:.1f}s" for i, n in enumerate(needs, start=1) if n > clip + 0.01]
        return (f"Lời đọc dài hơn clip {clip:g} giây: {', '.join(over)}." if over else ""), None
    gens = [s["gen_seconds"] for s in plan["scenes"]]
    over = [f"S{i:02d} cần {n:.1f}s, clip dài {g:g}s"
            for i, (n, g) in enumerate(zip(needs, gens), start=1) if n > g + 0.01]
    if over:
        return f"Lời đọc dài hơn clip: {'; '.join(over)}.", None
    try:
        uses = dplan.distribute(gens, plan["target_seconds"], needs)
    except dplan.PlanError as exc:
        return f"Lời đọc thật không vừa video {plan['target_seconds']:g} giây. {exc}", None
    short = [f"S{i:02d}" for i, (u, n) in enumerate(zip(uses, needs), start=1) if u + 0.01 < n]
    if short:
        return f"Lời đọc thật không vừa phần được dùng của cảnh {', '.join(short)}.", None
    return "", dict(plan, scenes=dplan.timeline(gens, uses))


def _shorten_request(plan: dict, made: list[dict | None], texts: list[str]) -> str:
    """Yêu cầu viết lại ngắn hơn, tính theo tốc độ đọc đo được của chính giọng này."""
    seconds = sum(one["seconds"] for one in made if one)
    said = sum(dplan.syllables(t) for t, one in zip(texts, made) if one)
    rate = said / seconds if seconds > 0 else NARRATION_RATE
    limits = [f"S{s['index']:02d} tối đa "
              f"{int(max(0.0, s['use_seconds'] - NARRATION_LEAD - NARRATION_TAIL) * rate * 0.95)} từ"
              for s in plan["scenes"]]
    return (f"Giọng đọc thật nói khoảng {rate:.1f} từ mỗi giây nên lời bị dài hơn video. Rút ngắn lời, giữ câu trọn "
            f"ý: {'; '.join(limits)}.")


def _stage_narration(cfg, conn, job, state, folder, log, hooks):
    """Giọng cá nhân: đọc lời bằng giọng đã chụp cho công việc → kiểm tra → đo thời lượng thật → căn phần cắt."""
    if dialogue_request(state)["mode"] != "voiceover":
        return
    job_id = job["job_id"]
    _stage(conn, job_id, state, "narration", "running", LABELS["narration"])
    record, provider = _narration_voice(cfg, conn, state)
    spent = _has_attempts(conn, job_id)   # đã tốn credit thì không viết lại lời hay đổi số cảnh
    for round_no in (1, 2):
        state.pop("narration", None)
        save_state(conn, job_id, state)
        log(f"Đọc lời bằng giọng “{record['name']}”.")
        made = _speak(cfg, provider, record, state, folder, hooks)
        plan = state.get("duration_plan")
        problem, fitted = _fit_narration(job, plan, made)
        if not problem:
            break
        if spent:
            raise Halt("VOICE_DURATION_INFEASIBLE", problem + " Đã có clip tạo theo kế hoạch này nên ứng dụng không "
                       "viết lại lời. Chọn giọng đọc nhanh hơn hoặc tạo công việc mới.", LABELS["narration"])
        if round_no == 2 or not plan:
            state["stages"].pop("script", None)
            state["stages"].pop("scenes", None)
            raise Halt("VOICE_DURATION_INFEASIBLE", problem + " Ứng dụng không tăng tốc giọng và không cắt câu. Tăng "
                       "thời lượng video hoặc sửa yêu cầu rồi chạy lại.", LABELS["narration"])
        log(f"{problem} Yêu cầu mô hình viết lời ngắn hơn một lần.")
        state["narration_feedback"] = _shorten_request(plan, made, [s["narration_vi"]
                                                                    for s in state["script"]["scenes"]])
        _stage(conn, job_id, state, "narration", "pending", "Đang viết lại lời cho vừa thời lượng")
        _stage_script(cfg, conn, job, state, folder, log, hooks)
        _stage(conn, job_id, state, "narration", "running", LABELS["narration"])
    if fitted is not None:
        changed = [s["use_seconds"] for s in fitted["scenes"]] != \
            [s["use_seconds"] for s in state["duration_plan"]["scenes"]]
        _set_plan(conn, job_id, state, fitted, "chia lại phần cắt theo độ dài lời đọc đã đo")
        _write(folder / "reports" / "duration_plan.json", fitted)
        if changed:
            state["stages"].pop("scenes", None)
    info = state["narration"]
    info["ok"] = True
    state.pop("narration_feedback", None)
    _write(folder / "reports" / "narration.json", info)
    spoken = [r for r in info["scenes"] if r["file"]]
    _stage(conn, job_id, state, "narration", "done",
           f"{len(spoken)} cảnh, {sum(r['seconds'] for r in spoken):.1f} giây lời đọc bằng giọng “{record['name']}”")


def narration_view(job, state: dict, file_url) -> dict | None:
    """Thông tin lời đọc của công việc để hiển thị và nghe lại."""
    if dialogue_request(state)["mode"] != "voiceover":
        return {"mode": dialogue_request(state)["mode"], "ok": False, "scenes": [], "changeable": False}
    info, snap = state.get("narration") or {}, state.get("voice_snapshot") or {}
    rows = [{k: r.get(k) for k in ("scene_id", "seconds", "text", "joins", "checks", "match", "similarity")}
            | {"url": file_url(job["job_id"], r["file"]) if r.get("file") and Path(r["file"]).is_file() else None}
            for r in info.get("scenes") or []]
    return {"mode": "voiceover", "voice_name": info.get("voice_name") or snap.get("name"),
            "voice_profile_id": info.get("voice_profile_id") or snap.get("voice_profile_id"),
            "voice_source": snap.get("source"), "provider": info.get("provider") or snap.get("provider"),
            "provider_kind": info.get("source") or snap.get("provider_kind"), "model": info.get("model"),
            "ok": bool(info.get("ok")), "cost": info.get("cost") or [], "scenes": rows,
            "changeable": job["status"] in VOICE_CHANGEABLE,
            "limits": ["Lời đọc là giọng kể ngoài hình: ứng dụng không đồng bộ khẩu hình.",
                       "Mỗi cảnh được đọc riêng (để căn đúng cảnh): hãy nghe nhịp giữa các cảnh khi duyệt.",
                       "Toàn bộ tiếng của clip Flow bị tắt khi dựng.",
                       "Kiểm tra tự động chỉ là dấu hiệu, không thay cho việc nghe."]}


VOICE_CHANGEABLE = ("DRAFT", "NEEDS_USER", "PAUSED")


def _narration_card(cfg, conn, job, state: dict, file_url) -> dict | None:
    """narration_view kèm danh sách giọng để đổi (chỉ khi công việc đang dừng).
    Công việc chưa dùng giọng cá nhân: báo có chuyển được sang giọng cá nhân hay không."""
    out = narration_view(job, state, file_url)
    if out.get("mode") not in (None, "voiceover"):
        out["switch"] = _switch_check(conn, job)
        out["voices"] = voice_profiles.choices(conn, cfg)
        default = default_personal_voice(conn, cfg)
        out["default_voice"] = default["name"] if default else None
        return out
    if out["changeable"]:
        out["voices"] = voice_profiles.choices(conn, cfg)
    return out


def _switch_check(conn, job) -> dict:
    """Chuyển công việc đang dùng giọng Flow/không lời sang giọng cá nhân: chỉ khi chưa gửi cảnh nào lên Flow
    (kịch bản được viết lại cho lời đọc ngoài hình; clip đã tạo có lời Flow đọc thì không dùng lại được)."""
    if job["status"] not in VOICE_CHANGEABLE:
        return {"available": False, "reason": "Chỉ chuyển khi công việc đang nháp, tạm dừng hoặc cần can thiệp."}
    if _has_attempts(conn, job["job_id"]):
        return {"available": False, "reason": "Công việc đã gửi cảnh lên Flow; muốn dùng giọng cá nhân hãy tạo "
                                              "công việc mới."}
    return {"available": True, "reason": None}


def change_job_voice(cfg, conn, job_id: str, voice_profile_id: str | None) -> dict:
    """Người dùng chủ động đổi giọng riêng của một công việc đang dừng. Lời đọc cũ được đọc lại bằng giọng mới."""
    job = jobs.get_job(conn, job_id)
    if not job["auto"]:
        raise jobs.JobError("Công việc này không phải sản xuất tự động.")
    if job["status"] not in VOICE_CHANGEABLE:
        raise jobs.JobError("Chỉ đổi giọng khi công việc đang nháp, tạm dừng hoặc cần can thiệp.")
    if conn.execute("SELECT 1 FROM tasks WHERE job_id=? AND status IN ('QUEUED','RUNNING')", (job_id,)).fetchone():
        raise jobs.JobError("Công việc đang có tác vụ chờ hoặc đang chạy.")
    state = load_state(job)
    req = dialogue_request(state)
    switching = req["mode"] != "voiceover"
    if switching:
        check = _switch_check(conn, job)
        if not check["available"]:
            raise jobs.JobError(check["reason"])
    state["dialogue_request"] = {"mode": "voiceover", "voice": req["voice"],
                                 "voice_profile_id": voice_profile_id or None}
    try:
        snap = _snapshot_into(cfg, conn, state)
    except voice_profiles.VoiceProfileError as exc:
        raise jobs.JobError(str(exc)) from exc
    if not snap:
        raise jobs.JobError("Chưa có giọng mặc định. Chọn một hồ sơ giọng đã nghe duyệt.")
    for key in ("narration", "narration_feedback"):
        state.pop(key, None)
    state["stages"].pop("narration", None)
    if switching:
        # kịch bản cũ viết cho Flow đọc trong clip: viết lại thành lời thuyết minh rồi đọc bằng giọng cá nhân
        for key in ("script", "scenes", "references"):
            state["stages"].pop(key, None)
        state.pop("script", None)
    save_state(conn, job_id, state)
    if switching:
        log_event(conn, "job_dialogue_changed", job_id=job_id, detail=f"{req['mode']} → voiceover")
    log_event(conn, "job_voice_changed", job_id=job_id, detail=f"{snap['name']} ({snap['voice_profile_id']})")
    return {"voice_profile_id": snap["voice_profile_id"], "name": snap["name"]}


def _stage_scenes(conn, job, state, folder):
    _stage(conn, job["job_id"], state, "scenes", "running", LABELS["scenes"])
    script, prof = state["script"], profile_of(job)
    plan = state.get("duration_plan")
    configured = int(_job_config(job).get("duration_seconds") or 0) or None
    faces = face_positions(len(script["scenes"])) if prof["values"].get("style") == REFERENCE_STYLE else set()
    state["face_scene_ids"] = [s["scene_id"] for n, s in enumerate(script["scenes"], start=1) if n in faces]
    talk = dialogue_request(state)
    dialogue = talk if talk["mode"] == "ai" else None
    ids = []
    for position, s in enumerate(script["scenes"], start=1):
        if attempts.attempts_used(conn, job["job_id"], s["scene_id"]):
            ids.append(s["scene_id"])   # cảnh đã có lần tạo: giữ nguyên prompt đã dùng
            continue
        timing = plan["scenes"][position - 1] if plan else None
        prompt = build_prompt(s, script["continuity_bible"], prof, timing, face=position in faces, dialogue=dialogue)
        override = None
        if timing and timing["gen_seconds"] != configured:
            override = {"duration_seconds": int(timing["gen_seconds"])}   # độ dài riêng của cảnh theo kế hoạch
        scenes.upsert_scene(conn, job["job_id"], {"scene_id": s["scene_id"], "prompt": prompt}, position,
                            override=override)
        _write(folder / "prompts" / f"{s['scene_id']}.txt", prompt)
        ids.append(s["scene_id"])
    manifest = _write(folder / "script" / "scenes.json", {"scene_ids": ids, "scenes": script["scenes"]})
    conn.execute("UPDATE jobs SET scene_manifest_path=? WHERE job_id=?", (str(manifest), job["job_id"]))
    state["scene_ids"] = ids
    _stage(conn, job["job_id"], state, "scenes", "done", f"{len(ids)} cảnh, prompt đã lưu")


def _stage_references(conn, job, state, evidence):
    job_id = job["job_id"]
    if profile_of(job)["values"].get("style") != REFERENCE_STYLE:
        _stage(conn, job_id, state, "references", "skipped",
               "Bỏ qua: hồ sơ sản xuất này không dùng ảnh người tham chiếu.")
        return
    ref = state.get("reference") or {}
    if not ref.get("file") or not ref.get("consent_at"):
        frames = len(evidence.get("keyframes") or [])
        raise Halt("REFERENCE_NEEDED",
                   f"Hồ sơ có góc mặt người cần 1 ảnh tham chiếu. Anh tải ảnh gương mặt lên, hoặc chọn 1 trong "
                   f"{frames} khung hình đã lưu từ video gốc, rồi xác nhận có quyền dùng hình ảnh người này.",
                   LABELS["references"])
    if not Path(ref["file"]).is_file():
        raise Halt("REFERENCE_MISSING", f"Không thấy file ảnh tham chiếu đã chọn: {ref['file']}. Anh tải lại ảnh "
                   "hoặc chọn lại khung hình.", LABELS["references"])
    faces = set(state.get("face_scene_ids") or [])
    attached = []
    for sid in state.get("scene_ids") or []:
        if attempts.attempts_used(conn, job_id, sid):
            continue   # cảnh đã gửi lên Flow: giữ nguyên ảnh đã dùng lúc đó
        scenes.set_reference(conn, job_id, sid, ref["file"] if sid in faces else None)
        if sid in faces:
            attached.append(sid)
    _stage(conn, job_id, state, "references", "done",
           f"Ảnh tham chiếu ({reference_label(ref)}) gắn cho cảnh {', '.join(attached) or '—'} "
           "(các cảnh khác chỉ quay tay).")


def keyframes_of(folder: Path) -> list[str]:
    try:
        data = json.loads((folder / "source" / "evidence.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [str(f) for f in data.get("keyframes") or [] if Path(f).is_file()]


def _reference_job(conn, job_id: str, consent: bool):
    """Kiểm tra chung trước khi đặt/đổi ảnh người tham chiếu. Trả về (job, state)."""
    job = jobs.get_job(conn, job_id)
    if not job["auto"]:
        raise jobs.JobError("Công việc này không phải sản xuất tự động.")
    if profile_of(job)["values"].get("style") != REFERENCE_STYLE:
        raise jobs.JobError("Hồ sơ sản xuất của công việc này không dùng ảnh người tham chiếu.")
    if job["status"] in ("RUNNING", "REVIEW", "APPROVED", "REJECTED", "CANCELLED"):
        raise jobs.JobError("Chỉ đổi ảnh tham chiếu khi công việc đang dừng và chưa xong.")
    if not consent:
        raise jobs.JobError("Cần xác nhận anh có quyền dùng hình ảnh người trong ảnh này.")
    state = load_state(job)
    used = [sid for sid in state.get("face_scene_ids") or [] if attempts.attempts_used(conn, job_id, sid)]
    if used:
        raise jobs.JobError(f"Cảnh {', '.join(used)} đã gửi lên Flow với ảnh cũ; không đổi ảnh tham chiếu nữa.")
    return job, state


def _save_reference(cfg, conn, job_id: str, state: dict, source: Path, info: dict, event: str) -> dict:
    folder = runner.job_dir(cfg, job_id)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    target = folder / "references" / f"ref_{job_id}_{digest[:8]}{source.suffix.lower() or '.jpg'}"
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.is_file():
        shutil.copy2(source, target)   # bản sao có tên riêng: tên file hiện trong bộ chọn thành phần của Flow
    state["reference"] = dict(info, file=str(target), sha256=digest, consent_at=now())
    state["stages"].pop("references", None)
    save_state(conn, job_id, state)
    log_event(conn, "reference_chosen", job_id=job_id, detail=event)
    return state["reference"]


def choose_reference(cfg, conn, job_id: str, frame_index: int, consent: bool) -> dict:
    """Anh chọn 1 khung hình gốc làm ảnh người tham chiếu (kèm xác nhận có quyền dùng hình ảnh). Không tốn credit."""
    job, state = _reference_job(conn, job_id, consent)
    frames = keyframes_of(runner.job_dir(cfg, job_id))
    if not 0 <= frame_index < len(frames):
        raise jobs.JobError("Khung hình không hợp lệ.")
    source = Path(frames[frame_index])
    return _save_reference(cfg, conn, job_id, state, source,
                           {"source": "frame", "frame_index": frame_index, "source_frame": str(source)},
                           f"khung {frame_index + 1}")


def upload_reference(cfg, conn, job_id: str, image: Path, name: str, consent: bool) -> dict:
    """Ảnh gương mặt anh tải lên làm ảnh người tham chiếu (gắn vào Flow làm thành phần). Không tốn credit."""
    job, state = _reference_job(conn, job_id, consent)
    image = Path(image)
    if not image.is_file() or proof.sniff(image.read_bytes()[:16]) is None:
        raise jobs.JobError("Ảnh gương mặt phải là file JPG, PNG hoặc WEBP.")
    return _save_reference(cfg, conn, job_id, state, image,
                           {"source": "upload", "frame_index": None, "name": (name or image.name)[:200]},
                           f"ảnh tải lên: {(name or image.name)[:80]}")


def reference_label(ref: dict) -> str:
    if ref.get("source") == "upload":
        return f"ảnh gương mặt anh tải lên ({ref.get('name') or 'ảnh'})"
    return f"khung {int(ref.get('frame_index') or 0) + 1} của video gốc"


def reference_view(cfg, job, state, file_url) -> dict | None:
    if profile_of(job)["values"].get("style") != REFERENCE_STYLE:
        return None
    folder = runner.job_dir(cfg, job["job_id"])
    ref = state.get("reference") or None
    frames = [{"index": i, "url": file_url(job["job_id"], f)} for i, f in enumerate(keyframes_of(folder))]
    chosen = None
    if ref:
        chosen = {"frame_index": ref.get("frame_index"), "url": file_url(job["job_id"], ref.get("file")),
                  "consent_at": ref.get("consent_at"), "source": ref.get("source") or "frame",
                  "name": ref.get("name"), "label": reference_label(ref)}
    return {"required": True, "frames": frames, "chosen": chosen, "face_scene_ids": state.get("face_scene_ids") or [],
            "note": "Flow không bảo đảm khuôn mặt giống hệt người trong ảnh; anh xem kỹ khi duyệt."}


# ---------- tạo trên Flow ----------
def _check_pause(conn, job_id):
    if conn.execute("SELECT pause_requested FROM jobs WHERE job_id=?", (job_id,)).fetchone()[0]:
        raise Paused()


def _after_runner(conn, job_id: str, step: str):
    """Bước Flow tự đặt trạng thái công việc. NEEDS_USER của nó = dừng (giữ mã lỗi); còn lại chạy tiếp."""
    status = jobs.get_job(conn, job_id)["status"]
    if status == "NEEDS_USER":
        raise Halt(None)
    if status != "RUNNING":
        jobs.start_running(conn, job_id, step)


def _cancel_queued_resumes(conn, attempt_id: str):
    conn.execute("UPDATE tasks SET status='CANCELLED', finished_at=? WHERE kind='flow_resume' AND attempt_id=? "
                 "AND status='QUEUED'", (now(), attempt_id))


def scene_progress(conn, job_id: str, ids: list[str]) -> tuple[int, int]:
    done = sum(1 for sid in ids if attempts.verified_attempt(conn, job_id, sid))
    return done, len(ids)


def submitted_count(conn, job_id: str, ids: list[str]) -> int:
    """Số cảnh đã GỬI lên Flow (đã gửi chưa chắc đã tải về)."""
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    return conn.execute(f"SELECT COUNT(DISTINCT scene_id) FROM generation_attempts WHERE job_id=? AND scene_id IN "
                        f"({marks}) AND submitted_at IS NOT NULL", (job_id, *ids)).fetchone()[0]


SCENE_STATUS = {"PREPARED": ("submitting", "Đang gửi lên Flow"), "SUBMITTING": ("submitting", "Đang gửi lên Flow"),
                "SUBMITTED": ("generating", "Flow đang tạo"), "GENERATING": ("generating", "Flow đang tạo"),
                "UNKNOWN": ("unknown", "Chưa rõ đã gửi hay chưa – cần đối chiếu"),
                "READY": ("downloading", "Đang tải về"), "DOWNLOADED": ("downloading", "Đang kiểm tra clip"),
                "QC_FAILED": ("failed", "Clip không đạt kiểm tra"), "FAILED_REMOTE": ("failed", "Flow báo lỗi"),
                "ABORTED_BEFORE_SUBMIT": ("pending", "Chưa gửi (đã huỷ trước khi bấm tạo)"),
                "REJECTED": ("failed", "Clip đã bị loại")}


def scene_states(conn, job_id: str, ids: list[str], plan: dict | None, file_url=None,
                 faces: set | None = None) -> list[dict]:
    out, faces = [], set(faces or ())
    timings = (plan or {}).get("scenes") or []
    for index, sid in enumerate(ids, start=1):
        timing = timings[index - 1] if index - 1 < len(timings) else {}
        verified = attempts.verified_attempt(conn, job_id, sid)
        last = conn.execute("SELECT status, error_code, error_message FROM generation_attempts WHERE job_id=? AND "
                            "scene_id=? ORDER BY created_at DESC LIMIT 1", (job_id, sid)).fetchone()
        if verified:
            status, label = "downloaded", "Đã tải, đạt kiểm tra"
        elif last:
            status, label = SCENE_STATUS.get(last["status"], ("pending", last["status"]))
        else:
            status, label = "pending", "Chưa tạo"
        item = {"scene_id": sid, "index": index, "status": status, "label": label, "face": sid in faces,
                "attempts": attempts.attempts_used(conn, job_id, sid),
                "error": (last["error_message"] or last["error_code"]) if last and status == "failed" else None,
                "gen_seconds": timing.get("gen_seconds"), "use_seconds": timing.get("use_seconds"),
                "start": timing.get("start"), "end": timing.get("end"), "clip_url": None}
        if verified and verified["output_file"] and file_url:
            item["clip_url"] = file_url(job_id, verified["output_file"])
        out.append(item)
    return out


def _stage_generate(cfg, conn, job_id, state, page, log):
    ids = state.get("scene_ids") or []
    budget_granted = bool(state.get("budget_granted"))
    current = {"sid": ids[0] if ids else None, "phase": "tạo"}

    def label():
        sid = current["sid"]
        index = ids.index(sid) + 1 if sid in ids else 0
        if current["phase"] == "tải":
            return f"Đang tải cảnh {index}"
        return f"Đang tạo cảnh {index}/{len(ids)}"

    _stage(conn, job_id, state, "generate", "running", label())
    for sid in ids:
        current.update(sid=sid, phase="tạo")
        while not attempts.verified_attempt(conn, job_id, sid):
            _check_pause(conn, job_id)
            job = jobs.get_job(conn, job_id)
            opened = attempts.open_attempt(conn, job_id, sid)
            if opened:
                current["phase"] = "tải" if opened["status"] in ("READY", "DOWNLOADED") else "tạo"
                _stage(conn, job_id, state, "generate", "running", label())
                aid = opened["generation_attempt_id"]
                _cancel_queued_resumes(conn, aid)
                log(f"{sid}: theo dõi tiếp lần tạo {aid} ({opened['status']}); không gửi lại.")
                out = runner.flow_resume(cfg, conn, page(), aid, log=log)
                if out is None:
                    _after_runner(conn, job_id, label())
                    raise Halt("GENERATE_BLOCKED", f"Không theo dõi tiếp được lần tạo {aid}.", label())
                _after_runner(conn, job_id, label())
                _stage(conn, job_id, state, "generate", "running", label())
                continue
            scene = scenes.get_scene(conn, job_id, sid)
            limit = min(int(job["max_attempts_per_scene"]), 1 + int(scene.get("retries") or 0))
            used = attempts.attempts_used(conn, job_id, sid)
            if used >= limit:
                raise Halt("RETRIES_EXHAUSTED", f"Cảnh {sid} đã tạo {used} lần (giới hạn {limit}) mà chưa có clip đạt "
                           "kiểm tra.", label())
            remaining = int(job["credit_budget"]) - attempts.credits_committed(conn, job_id)
            if budget_granted and remaining <= 0:
                raise Halt("BUDGET_EXCEEDED", f"Đã dùng hết ngân sách {job['credit_budget']} credit.", label())
            log(f"{sid}: kiểm tra trên Flow tới trước nút tạo (không tốn credit).")
            check = runner.check_scene(cfg, conn, page(), job_id, sid, log=log)
            if check is None:
                _after_runner(conn, job_id, label())
                raise Halt("GENERATE_BLOCKED", f"Kiểm tra cảnh {sid} không hoàn tất.", label())
            _after_runner(conn, job_id, label())
            cost = check["credit_cost_read"]
            state["last_check"] = {"scene_id": sid, "check_id": check["check_id"], "cost": cost,
                                   "screenshot": check.get("screenshot"), "actual": check.get("actual"),
                                   "config_line": genconfig.describe(check["config"]), "at": check["at"]}
            save_state(conn, job_id, state)
            if cost is None:
                raise Halt("CREDIT_UNREADABLE", "Không đọc được chi phí credit trên Flow; ứng dụng không coi là 0.",
                           label())
            if not budget_granted:
                raise Halt("NEED_CREDIT_BUDGET", _budget_message(cfg, conn, job_id, state, ids, sid, check, page, log),
                           label())
            if cost > remaining:
                raise Halt("BUDGET_EXCEEDED", f"Cảnh {sid} cần {cost} credit, ngân sách còn {remaining}.", label())
            log(f"{sid}: tạo thật, {cost} credit (còn {remaining} trong ngân sách).")
            report = runner.generate_scene(cfg, conn, page(), job_id, sid, allow_credits=remaining,
                                           approved_check_id=check["check_id"], log=log)
            if report is None:
                _after_runner(conn, job_id, label())
                raise Halt("GENERATE_BLOCKED", f"Không gửi được lần tạo cho cảnh {sid}.", label())
            status = jobs.get_job(conn, job_id)["status"]
            if not report.get("passed_automatic_checks"):
                log(f"{sid}: clip không đạt kiểm tra tự động: {report.get('errors')}. Thử lại nếu còn lượt.")
            if status != "RUNNING":
                jobs.start_running(conn, job_id, label())   # QC lỗi: vòng lặp tự thử lại hoặc báo hết lượt
            _stage(conn, job_id, state, "generate", "running", label())
    done, total = scene_progress(conn, job_id, ids)
    _stage(conn, job_id, state, "generate", "done", f"Đã tải {done}/{total} cảnh")


def _scene_duration(conn, job_id: str, sid: str) -> str | None:
    """Khóa ước tính chi phí: độ dài clip, thêm '+ảnh' khi cảnh gắn ảnh tham chiếu (chi phí có thể khác)."""
    try:
        scene = scenes.get_scene(conn, job_id, sid)
        seconds = int(scene.get("duration_seconds") or 0) or None
    except (scenes.SceneError, ValueError, TypeError):
        return None
    return f"{seconds}+ảnh" if scene.get("reference_image") else (str(seconds) if seconds else None)


def _budget_message(cfg, conn, job_id, state, ids, sid, check, page, log) -> str:
    """Ước tính chi phí cả video: kiểm tra (không tốn credit) một cảnh cho MỖI độ dài clip khác nhau trong kế hoạch."""
    costs = {_scene_duration(conn, job_id, sid): check["credit_cost_read"]}
    lines = [f"Kiểm tra cảnh {sid} đạt: {check['credit_cost_read']} credit mỗi lần tạo "
             f"({genconfig.describe(check['config'])})."]
    for other in ids:
        seconds = _scene_duration(conn, job_id, other)
        if seconds in costs:
            continue
        log(f"{other}: kiểm tra thêm cho loại cảnh {seconds} giây (không tốn credit).")
        extra = runner.check_scene(cfg, conn, page(), job_id, other, log=log)
        _after_runner(conn, job_id, "Ước tính chi phí")
        if extra is None or extra.get("credit_cost_read") is None:
            raise Halt("CREDIT_UNREADABLE", f"Không đọc được chi phí credit cho cảnh {other} ({seconds}); ứng "
                       "dụng không coi là 0.", "Ước tính chi phí")
        costs[seconds] = extra["credit_cost_read"]
        lines.append(f"Cảnh {other}: {extra['credit_cost_read']} credit ({genconfig.describe(extra['config'])}).")
    need = sum(costs[_scene_duration(conn, job_id, x)] for x in ids)
    state["cost_estimate"] = {"by_duration": {str(k): v for k, v in costs.items()}, "total": need, "at": now()}
    save_state(conn, job_id, state)
    lines.append(f"Cả video {len(ids)} cảnh cần khoảng {need} credit, chưa tính lần thử lại. "
                 "Anh cấp ngân sách để ứng dụng bắt đầu tạo.")
    return " ".join(lines)


# ---------- dựng + kiểm tra ----------
def _clip_seconds(path: Path) -> float:
    data = media.probe(path)
    return float(data.get("format", {}).get("duration") or 0)


def fit_uses(lengths: list[float], planned: list[float], target: float) -> list[float]:
    """Đoạn dùng thực tế: theo kế hoạch, nhưng không dài hơn clip thật. Clip nào ngắn hơn dự kiến thì phần thiếu
    được bù vào các cảnh còn dư (không kéo chậm, không lặp hình)."""
    uses = [max(0.0, min(c, p)) for c, p in zip(lengths, planned)]
    short = target - sum(uses)
    spare = [max(0.0, c - u) for c, u in zip(lengths, uses)]
    if short > 0.01 and sum(spare) > 0:
        add = min(short, sum(spare))
        uses = [u + add * sp / sum(spare) for u, sp in zip(uses, spare)]
    return [round(u, 3) for u in uses]


def _narration_tracks(state: dict, ids: list[str], lengths: list[float], uses: list[float]) -> list[Path | None]:
    """File lời đọc theo đúng thứ tự cảnh. Thiếu/cũ → đọc lại; clip thật ngắn hơn lời → dừng, không cắt câu."""
    info = state.get("narration") or {}
    rows = {r["scene_id"]: r for r in info.get("scenes") or []}
    texts = {s["scene_id"]: s["narration_vi"] for s in (state.get("script") or {}).get("scenes") or []}
    stale = not info.get("ok") or any(
        sid not in rows or rows[sid].get("text") != texts.get(sid)
        or (rows[sid].get("file") and not Path(rows[sid]["file"]).is_file()) for sid in ids)
    if stale:
        state["stages"].pop("narration", None)
        raise Halt("ASSEMBLE_FAILED", "Lời đọc không còn khớp kịch bản hoặc thiếu file. Bấm Chạy lại để đọc lại.",
                   LABELS["assemble"])
    tracks = []
    for sid, length, use in zip(ids, lengths, uses):
        row = rows[sid]
        if row.get("file") and NARRATION_LEAD + row["seconds"] > min(length, use) + 0.05:
            raise Halt("VOICE_DURATION_INFEASIBLE", f"Cảnh {sid}: lời đọc dài {row['seconds']:.1f}s nhưng clip thật chỉ "
                       f"dùng được {min(length, use):.1f}s. Ứng dụng không tăng tốc giọng và không cắt câu: tạo lại "
                       "cảnh này hoặc chọn giọng đọc nhanh hơn.", LABELS["assemble"])
        tracks.append(Path(row["file"]) if row.get("file") else None)
    return tracks


def _stage_assemble(cfg, conn, job, state, folder, log):
    job_id = job["job_id"]
    _stage(conn, job_id, state, "assemble", "running", LABELS["assemble"])
    ids = state.get("scene_ids") or []
    plan = state.get("duration_plan")
    clips, lengths = [], []
    for sid in ids:
        att = attempts.verified_attempt(conn, job_id, sid)
        if not att or not att["output_file"]:
            raise Halt("ASSEMBLE_FAILED", f"Cảnh {sid} chưa có clip đạt kiểm tra.", LABELS["assemble"])
        path = Path(att["output_file"])
        clips.append(path)
        lengths.append(_clip_seconds(path))
    if plan and len(plan["scenes"]) == len(ids):
        uses = fit_uses(lengths, [s["use_seconds"] for s in plan["scenes"]], plan["target_seconds"])
    else:
        uses = list(lengths)   # công việc cũ (trước khi có kế hoạch): dùng trọn clip
    segments = [{"in": 0.0, "use": u} for u in uses]
    start = sum(uses)
    placed = proof.place(state, ids, uses)
    lost = [p for p in placed["placements"] if p.get("file") and not Path(p["file"]).is_file()]
    if lost:
        raise Halt("ASSEMBLE_FAILED", "Không thấy file ảnh minh chứng " + ", ".join(p["id"] for p in lost)
                   + " trong thư mục công việc. Gỡ ảnh đó hoặc tải lại rồi dựng lại.", LABELS["assemble"])
    shown = [p for p in placed["placements"] if not p.get("skipped")]
    # Chính sách video cuối: KHÔNG phụ đề, KHÔNG chữ, KHÔNG nhạc nền. Ứng dụng chỉ nối clip Flow; tiếng trong clip
    # là tiếng do Flow tạo (prompt yêu cầu chỉ tiếng động bếp tự nhiên). Lời thuyết minh chỉ nằm trong kịch bản.
    # Riêng chế độ giọng cá nhân: tắt toàn bộ tiếng clip và chỉ đặt lời đọc theo hồ sơ giọng vào từng cảnh.
    voice_tracks = _narration_tracks(state, ids, lengths, uses) if dialogue_request(state)["mode"] == "voiceover" \
        else None
    extra = {"narration": voice_tracks, "narration_lead": NARRATION_LEAD} if voice_tracks else {}
    target = folder / "final" / "final.mp4"
    tolerance = (plan or {}).get("tolerance_seconds", DEFAULT_TOLERANCE)
    try:
        report = media.assemble(clips, target, subtitles=None,
                                work_dir=folder / "final" / "_work",
                                aspect_ratio=_job_config(job).get("aspect_ratio"),
                                segments=segments if plan else None, duration_tolerance=max(0.5, tolerance),
                                overlays=placed["overlays"] if shown else None, **extra)
    except media.MediaToolError as exc:
        raise Halt("ASSEMBLE_FAILED", str(exc), LABELS["assemble"]) from exc
    report["edit"] = [{"scene_id": sid, "clip_seconds": round(c, 3), "use_seconds": round(u, 3)}
                      for sid, c, u in zip(ids, lengths, uses)]
    report["overlays"] = {"subtitles": False, "text": False, "music": False, "evidence_images": len(shown)}
    report["proof_images"] = placed["placements"]
    if voice_tracks:
        report["narration"] = {"voice": state["narration"].get("voice_name"),
                               "scenes": sum(1 for t in voice_tracks if t), "clip_audio": "muted"}
    state["proof_sig"] = proof.signature(state)
    _write(folder / "reports" / "final_qc.json", report)
    _stage(conn, job_id, state, "assemble", "done", f"{len(clips)} clip, {start:.1f} giây")
    return report


def voice_files(conn, job_id: str, ids: list[str]) -> dict:
    """{scene_id: clip đạt kiểm tra hiện tại} theo thứ tự cảnh."""
    files = {}
    for sid in ids:
        att = attempts.verified_attempt(conn, job_id, sid)
        if att and att["output_file"] and Path(att["output_file"]).is_file():
            files[sid] = Path(att["output_file"])
    return files


def _voice_stage(cfg, conn, job, state, folder, log, embedder=None) -> dict:
    """Bước phụ (chỉ cảnh báo): các clip có cùng một giọng đọc không. Không chặn việc dựng, không tốn credit,
    và không bao giờ ném lỗi: thiếu mô hình/thư viện hoặc lỗi đọc tiếng chỉ được ghi lại là 'đã bỏ qua'."""
    from . import voice_check
    job_id = job["job_id"]
    settings = cfg.voice
    files = voice_files(conn, job_id, state.get("scene_ids") or [])
    if dialogue_request(state)["mode"] == "voiceover":
        result = {"verdict": "skipped", "message": "Tiếng của clip bị tắt (dùng lời đọc theo hồ sơ giọng) nên không so "
                  "giọng giữa các clip.", "clips": []}
    elif not settings.get("enabled", True):
        result = {"verdict": "skipped", "message": "Kiểm tra giọng đang tắt ([voice] enabled = false).", "clips": []}
    elif len(files) < 2:
        result = {"verdict": "not_enough", "message": "Chưa đủ clip để so giọng.", "clips": []}
    else:
        try:
            result = voice_check.check_files(files, cfg, threshold=float(settings.get("threshold", 0.55)),
                                             embedder=embedder)
        except voice_check.VoiceUnavailable as exc:
            result = {"verdict": "skipped", "message": f"Bỏ qua kiểm tra giọng: {exc}", "clips": []}
        except Exception as exc:  # noqa: BLE001 - bước phụ không được làm hỏng việc dựng
            result = {"verdict": "skipped", "message": f"Bỏ qua kiểm tra giọng: lỗi {type(exc).__name__}: {exc}"[:300],
                      "clips": []}
    result["at"] = now()
    state["voice_check"] = result
    save_state(conn, job_id, state)
    try:
        _write(folder / "reports" / "voice_check.json", result)
    except OSError:
        pass
    log(("CẢNH BÁO giọng: " if result["verdict"] == "mixed" else "Giọng: ") + result["message"])
    if result["verdict"] == "mixed":
        log_event(conn, "voice_mismatch", job_id=job_id, detail=result["message"][:300])
    return result


def voice_view(conn, job_id: str, state: dict) -> dict | None:
    """Kết quả so giọng để hiển thị; bỏ phần của clip đã bị thay bằng clip mới (kết quả cũ không còn đúng)."""
    vc = state.get("voice_check")
    if not vc:
        return None
    current = voice_files(conn, job_id, state.get("scene_ids") or [])
    clips = [c for c in vc.get("clips") or [] if c.get("file") and Path(c["file"]) == current.get(c["scene_id"])]
    stale = len(clips) != len(vc.get("clips") or [])
    return {**vc, "clips": clips, "stale": stale}


def report_seconds(report: dict) -> float | None:
    """Thời lượng thật đo bằng ffprobe trong báo cáo kiểm tra video."""
    value = (report.get("info") or {}).get("duration_seconds") or report.get("duration_seconds")
    return float(value) if value else None


def review_gate(conn, job_id: str, state: dict, report: dict) -> dict:
    """Điều kiện để chuyển sang Chờ duyệt: đủ cảnh, MP4 đọc được, đã đo thời lượng thật, không còn lỗi chặn."""
    blocking = []
    ids = state.get("scene_ids") or []
    done, total = scene_progress(conn, job_id, ids)
    if not total or done != total:
        blocking.append(f"mới có {done}/{total} cảnh đạt kiểm tra")
    path = Path(report.get("file") or "")
    if not path.is_file() or path.stat().st_size <= 0:
        blocking.append("file MP4 cuối không có hoặc rỗng")
    actual = report_seconds(report)
    if not actual:
        blocking.append("chưa đo được thời lượng thật của video cuối")
    plan, duration_off = state.get("duration_plan"), False
    if plan and actual:
        diff = abs(float(actual) - float(plan["target_seconds"]))
        if diff > float(plan.get("tolerance_seconds", DEFAULT_TOLERANCE)) + 1e-6:
            duration_off = True
            blocking.append(f"thời lượng thật {float(actual):.2f}s lệch mục tiêu {plan['target_seconds']:g}s "
                            f"quá ±{plan.get('tolerance_seconds', DEFAULT_TOLERANCE):g}s")
    if report.get("errors"):
        blocking.append("; ".join(report["errors"]))
    return {"blocking": blocking, "duration_off": duration_off, "scenes": f"{done}/{total}",
            "actual_seconds": actual, "target_seconds": (plan or {}).get("target_seconds"), "checked_at": now()}


def _stage_qc(conn, job, state, folder, report):
    job_id = job["job_id"]
    _stage(conn, job_id, state, "qc", "running", LABELS["qc"])
    if not report.get("passed_automatic_checks"):
        _stage(conn, job_id, state, "qc", "blocked", "; ".join(report.get("errors") or []))
        raise Halt("FINAL_QC_FAILED", "Video cuối không đạt kiểm tra tự động: " + "; ".join(report.get("errors") or []),
                   LABELS["qc"])
    gate = review_gate(conn, job_id, state, report)
    if gate["blocking"]:
        _stage(conn, job_id, state, "qc", "blocked", "; ".join(gate["blocking"]))
        code = "FINAL_DURATION_OFF" if gate.get("duration_off") else "FINAL_QC_FAILED"
        raise Halt(code, "Chưa đủ điều kiện chờ duyệt: " + "; ".join(gate["blocking"]), LABELS["qc"])
    script, analysis = state.get("script") or {}, state.get("analysis") or {}
    summary = {"title": script.get("title") or job["recipe_name"],
               "audience": script.get("audience") or analysis.get("audience", {}).get("text"),
               "benefit": script.get("benefit") or analysis.get("benefit", {}).get("text")}
    state["final"] = {"path": report["file"], "qc": report, "summary": summary, "at": now(),
                      "actual_seconds": report_seconds(report), "gate": gate}
    _write(folder / "final" / "summary.json", state["final"])
    _stage(conn, job_id, state, "qc", "done", "Đạt kiểm tra tự động")
    _stage(conn, job_id, state, "review", "running", LABELS["review"])
    conn.execute("UPDATE jobs SET final_video_path=?, review_status='PENDING' WHERE job_id=?",
                 (report["file"], job_id))
    jobs.set_status(conn, job_id, "REVIEW", step=LABELS["review"])


# ---------- chạy ----------
def run(cfg, conn, job_id: str, *, log=print, browser=None, hooks: dict | None = None) -> dict:
    """Chạy (hoặc chạy tiếp) toàn bộ chuỗi. browser: hàm trả context manager mở trang Flow (mở khi cần)."""
    hooks = hooks or {}
    job = jobs.get_job(conn, job_id)
    if not job["auto"]:
        raise jobs.JobError("Công việc này không phải công việc sản xuất tự động.")
    if job["status"] in ("REVIEW", "APPROVED", "REJECTED", "CANCELLED"):
        return {"status": job["status"], "message": "Không có gì để chạy."}
    folder = runner.job_dir(cfg, job_id)
    from .storage import ensure_job_dirs
    ensure_job_dirs(folder)
    state = load_state(job)
    with ExitStack() as stack:
        holder = {}

        def page():
            if "page" not in holder:
                if browser is None:
                    raise Halt("GENERATE_BLOCKED", "Không có trình duyệt để điều khiển Flow.")
                log("Mở cửa sổ Chrome của ứng dụng để điều khiển Flow.")
                holder["page"] = stack.enter_context(browser())
            return holder["page"]

        try:
            _check_pause(conn, job_id)
            jobs.start_running(conn, job_id, LABELS["source"])
            evidence = _stage_source(cfg, conn, job, state, folder, log, hooks)
            job = jobs.get_job(conn, job_id)
            _legacy_plan(conn, job_id, state)
            for key, fn in (("analyze", lambda: _stage_analyze(cfg, conn, job, state, folder, evidence, log, hooks)),
                            ("plan", lambda: _stage_plan(conn, job, state, folder, evidence, log)),
                            ("rules", lambda: _stage_rules(cfg, conn, job, state, log, hooks)),
                            ("script", lambda: _stage_script(cfg, conn, job, state, folder, log, hooks)),
                            ("narration", lambda: _stage_narration(cfg, conn, job, state, folder, log, hooks)),
                            ("scenes", lambda: _stage_scenes(conn, job, state, folder)),
                            ("references", lambda: _stage_references(conn, job, state, evidence))):
                _check_pause(conn, job_id)
                if not _done(state, key):
                    fn()
            _check_pause(conn, job_id)
            _stage_generate(cfg, conn, job_id, state, page, log)
            _check_pause(conn, job_id)
            job = jobs.get_job(conn, job_id)
            _voice_stage(cfg, conn, job, state, folder, log)
            report = _stage_assemble(cfg, conn, job, state, folder, log)
            _stage_qc(conn, job, state, folder, report)
            log("Xong. Video cuối đang chờ anh duyệt.")
            return {"status": "REVIEW", "final": state["final"]["path"]}
        except (Paused, MonitorPaused) as paused:
            _mark_running_stage(conn, job_id, state, "pending")
            jobs.set_status(conn, job_id, "PAUSED", step=PAUSED_WHILE_WAITING if isinstance(paused, MonitorPaused)
                            else "Đã tạm dừng theo yêu cầu")
            log("Đã tạm dừng theo yêu cầu. Bấm 'Chạy tiếp' để tiếp tục từ bước đang dở.")
            return {"status": "PAUSED"}
        except Halt as halt:
            _mark_running_stage(conn, job_id, state, "blocked", str(halt))
            current = jobs.get_job(conn, job_id)
            if current["status"] != "NEEDS_USER":
                jobs.set_status(conn, job_id, "NEEDS_USER", step=halt.step or current["current_step"],
                                error_code=halt.code, error_message=str(halt)[:600])
                current = jobs.get_job(conn, job_id)
            log(f"DỪNG: {current['error_code']}: {current['error_message']}")
            return {"status": "NEEDS_USER", "code": current["error_code"], "message": current["error_message"]}


def _legacy_plan(conn, job_id: str, state: dict):
    """Công việc tạo trước khi có kế hoạch thời lượng: chưa có lần tạo → lập lại kịch bản theo kế hoạch;
    đã có lần tạo → giữ số cảnh cũ (không bỏ clip đã tốn credit)."""
    if _done(state, "plan") or not _done(state, "script"):
        return
    if _has_attempts(conn, job_id):
        _stage(conn, job_id, state, "plan", "skipped", "Công việc tạo trước khi có kế hoạch thời lượng: giữ số cảnh "
               "và clip đã tạo.")
        return
    for key in ("rules", "script", "narration", "scenes", "references"):
        state["stages"].pop(key, None)
    state.pop("script", None)
    state.pop("rules_digest", None)
    save_state(conn, job_id, state)


def _mark_running_stage(conn, job_id, state, status, detail=""):
    for key, _ in STAGES:
        st = state["stages"].get(key)
        if st and st["status"] == "running":
            state["stages"][key] = {"status": status, "detail": detail or st.get("detail", ""), "at": now()}
    save_state(conn, job_id, state)


# ---------- duyệt / tạm dừng ----------
def request_pause(conn, job_id: str) -> str:
    """Tạm dừng an toàn: tác vụ đang chạy dừng ở điểm kiểm tra kế tiếp (không cắt ngang lúc đang gửi)."""
    job = jobs.get_job(conn, job_id)
    with transaction(conn):
        conn.execute("UPDATE jobs SET pause_requested=1 WHERE job_id=?", (job_id,))
        queued = conn.execute("SELECT task_id FROM tasks WHERE job_id=? AND kind='production_run' AND status='QUEUED'",
                              (job_id,)).fetchall()
        for row in queued:
            conn.execute("UPDATE tasks SET status='CANCELLED', finished_at=? WHERE task_id=?", (now(), row[0]))
        log_event(conn, "production_pause", job_id=job_id)
    running = conn.execute("SELECT 1 FROM tasks WHERE job_id=? AND status='RUNNING'", (job_id,)).fetchone()
    if not running and job["status"] in ("READY", "NEEDS_USER", "DRAFT"):
        if job["status"] == "DRAFT":
            return job["status"]
        jobs.set_status(conn, job_id, "PAUSED", step="Đã tạm dừng theo yêu cầu")
        return "PAUSED"
    return "PAUSING" if running else jobs.get_job(conn, job_id)["status"]


def clear_pause(conn, job_id: str):
    conn.execute("UPDATE jobs SET pause_requested=0 WHERE job_id=?", (job_id,))


def reset_content(conn, job_id: str):
    """Yêu cầu/hồ sơ đổi trước khi có lần tạo nào: bỏ phân tích, kịch bản, scene để chạy lại (giữ bằng chứng nguồn)."""
    job = jobs.get_job(conn, job_id)
    state = load_state(job)
    for key in ("analyze", "plan", "rules", "script", "narration", "scenes", "references"):
        state["stages"].pop(key, None)
    for key in ("analysis", "rules_digest", "script", "scene_ids", "duration_plan", "cost_estimate",
                "narration", "narration_feedback"):   # giữ voice_snapshot: giọng đã chốt cho công việc
        state.pop(key, None)
    save_state(conn, job_id, state)


def grant(conn, job_id: str, *, credit_budget: int | None = None, retries: int | None = None):
    job = jobs.get_job(conn, job_id)
    state = load_state(job)
    with transaction(conn):
        if credit_budget is not None:
            if credit_budget < attempts.credits_committed(conn, job_id):
                raise jobs.JobError("Ngân sách mới nhỏ hơn số credit đã dùng.")
            conn.execute("UPDATE jobs SET credit_budget=? WHERE job_id=?", (int(credit_budget), job_id))
            state["budget_granted"] = True
            log_event(conn, "credit_budget_granted", job_id=job_id, detail=str(credit_budget))
        if retries is not None:
            conn.execute("UPDATE jobs SET max_attempts_per_scene=? WHERE job_id=?", (1 + int(retries), job_id))
            cfg_values = _job_config(job)
            if cfg_values:
                cfg_values["retries"] = int(retries)
                conn.execute("UPDATE jobs SET gen_config_json=? WHERE job_id=?",
                             (json.dumps(cfg_values, ensure_ascii=False, sort_keys=True), job_id))
        save_state(conn, job_id, state)


PROOF_LOCKED = ("RUNNING", "APPROVED", "REJECTED", "CANCELLED")


def set_proof_images(cfg, conn, job_id: str, items: list[dict], resolve_upload) -> list[dict]:
    """Thay danh sách ảnh minh chứng. Không tốn credit, không mở Flow. Đang chờ duyệt thì cần bấm Dựng lại."""
    job = jobs.get_job(conn, job_id)
    if job["status"] in PROOF_LOCKED:
        raise jobs.JobError("Không sửa ảnh minh chứng lúc công việc đang chạy hoặc đã xong (đã duyệt/loại).")
    state = load_state(job)
    ids = set(state.get("scene_ids") or [])
    for item in items:
        if item.get("scene_id") and ids and item["scene_id"] not in ids:
            raise jobs.JobError(f"Không có cảnh {item['scene_id']} trong kịch bản.")
    folder = runner.job_dir(cfg, job_id)
    try:
        out = proof.set_images(state, folder, items, resolve_upload)
    except proof.ProofError as exc:
        raise jobs.JobError(str(exc)) from exc
    save_state(conn, job_id, state)
    log_event(conn, "proof_images_set", job_id=job_id, detail=f"{len(out)} ảnh")
    return out


def proof_view(cfg, job, state, file_url) -> dict:
    ids = state.get("scene_ids") or []
    plan = state.get("duration_plan")
    if plan and len(plan.get("scenes") or []) == len(ids):
        uses = [float(s["use_seconds"]) for s in plan["scenes"]]
    else:
        uses = [float(_job_config(job).get("duration_seconds") or 8)] * len(ids)
    planned = {p["id"]: p for p in proof.place(state, ids, uses)["placements"]} if ids else {}
    script = {s.get("scene_id"): s for s in (state.get("script") or {}).get("scenes") or []}
    out = []
    for img in proof.images(state):
        p = planned.get(img["id"]) or {}
        out.append({"id": img["id"], "name": img.get("name"), "note": img.get("note") or "",
                    "scene_id": img.get("scene_id"), "url": file_url(job["job_id"], img["file"]),
                    "exists": Path(img["file"]).is_file(), "planned_scene": p.get("scene_id"),
                    "planned_source": p.get("source"), "skipped": p.get("skipped"),
                    "at_seconds": p.get("at_seconds")})
    used = state.get("proof_sig") or proof.signature({})
    return {"images": out, "max": proof.MAX_IMAGES, "editable": job["status"] not in PROOF_LOCKED,
            "scenes": [{"id": sid, "label": ((script.get(sid) or {}).get("visual_vi") or "")[:80]} for sid in ids],
            "needs_reassemble": job["status"] == "REVIEW" and proof.signature(state) != used,
            "max_show_seconds": proof.MAX_SHOW}


def _backup_final(folder: Path) -> Path | None:
    """Chép video cuối hiện tại vào final/previous/ trước khi dựng đè (bản cũ không bị xóa)."""
    final = folder / "final" / "final.mp4"
    if not final.is_file():
        return None
    stamp = now().replace(":", "").replace("-", "").replace("+", "_")[:15]
    backup = folder / "final" / "previous" / f"final_{stamp}.mp4"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(final, backup)
    return backup


def reassemble(cfg, conn, job_id: str, *, log=print) -> dict:
    """Dựng lại video cuối từ các clip đã tải (không mở Flow, không tốn credit). Bản cũ được giữ lại, không xóa."""
    job = jobs.get_job(conn, job_id)
    if not job["auto"]:
        raise jobs.JobError("Công việc này không phải sản xuất tự động.")
    if job["status"] != "REVIEW":
        raise jobs.JobError("Chỉ dựng lại được video đang chờ duyệt.")
    state = load_state(job)
    saved = json.dumps(state, ensure_ascii=False, default=str)
    folder = runner.job_dir(cfg, job_id)
    final = folder / "final" / "final.mp4"
    backup = _backup_final(folder)
    try:
        _voice_stage(cfg, conn, job, state, folder, log)
        report = _stage_assemble(cfg, conn, job, state, folder, log)
        _stage_qc(conn, jobs.get_job(conn, job_id), state, folder, report)
    except Halt as exc:
        if backup:
            shutil.copy2(backup, final)
        conn.execute("UPDATE jobs SET production_json=? WHERE job_id=?", (saved, job_id))
        jobs.set_status(conn, job_id, "REVIEW", step=LABELS["review"])
        raise jobs.JobError(f"Dựng lại không đạt, đã giữ nguyên bản cũ: {exc}") from exc
    state = load_state(jobs.get_job(conn, job_id))
    state["final"]["previous_file"] = str(backup) if backup else None
    save_state(conn, job_id, state)
    log_event(conn, "final_reassembled", job_id=job_id,
              detail=f"không phụ đề/chữ/nhạc; {report['overlays'].get('evidence_images', 0)} ảnh minh chứng")
    return {"status": "REVIEW", "file": report["file"], "seconds": report_seconds(report),
            "previous_file": str(backup) if backup else None}


MAX_RETRIES = 5   # trần "Số lần thử lại" (genconfig)


def _scene_credit_estimate(conn, job_id: str, sid: str) -> int | None:
    """Ước tính credit của một lần tạo lại: lần tạo đắt nhất đã ghi cho cảnh (rồi tới cả công việc). None = chưa biết."""
    def top(sql, args):
        value = conn.execute(sql, args).fetchone()[0]
        return int(value) if value else None
    base = "SELECT MAX(estimated_credits) FROM generation_attempts WHERE job_id=? AND status<>'ABORTED_BEFORE_SUBMIT'"
    return top(base + " AND scene_id=?", (job_id, sid)) or top(base, (job_id,))


def voice_redo_plan(conn, job_id: str, only: list[str] | None = None) -> dict:
    """Kế hoạch tạo lại các cảnh lệch giọng (chỉ tính, không đổi gì, không mở Flow).
    Trả {"available": bool, "reason": lý do không dùng được, "scenes": [...], "estimated_credits": ...}."""
    job = jobs.get_job(conn, job_id)
    state = load_state(job)
    plan = {"available": False, "reason": None, "scenes": [], "estimated_credits": 0,
            "credits_used": attempts.credits_committed(conn, job_id), "budget": None, "new_budget": None}

    def no(reason):
        plan["reason"] = reason
        return plan
    if not job["auto"]:
        return no("Không phải công việc sản xuất tự động.")
    if job["status"] != "REVIEW":
        return no("Chỉ tạo lại được khi video đang chờ duyệt.")
    voice = voice_view(conn, job_id, state)
    if not voice or voice.get("verdict") != "mixed":
        return no("Chưa có kết quả so giọng báo lệch giọng.")
    if voice.get("stale"):
        return no("Kết quả so giọng đã cũ (clip đã đổi). Bấm Dựng lại để so giọng lại trước.")
    flagged = [c for c in voice["clips"] if c.get("status") == "different"]
    if not flagged:
        return no("Không có cảnh nào bị gắn 'Giọng khác'.")
    if only is not None:
        unknown = [s for s in only if s not in {c["scene_id"] for c in flagged}]
        if unknown or not only:
            extra = f" (không hợp lệ: {', '.join(unknown)})" if unknown else ""
            return no("Chỉ tạo lại được các cảnh đang bị gắn 'Giọng khác'" + extra + ".")
        flagged = [c for c in flagged if c["scene_id"] in only]
    ids = state.get("scene_ids") or []
    rows = []
    for clip in flagged:
        sid = clip["scene_id"]
        cost = _scene_credit_estimate(conn, job_id, sid)
        if cost is None:
            return no(f"Chưa biết chi phí credit của cảnh {sid} nên không ước tính được.")
        rows.append({"scene_id": sid, "index": ids.index(sid) + 1 if sid in ids else None, "score": clip.get("score"),
                     "credits": cost, "attempts": attempts.attempts_used(conn, job_id, sid)})
    total = sum(r["credits"] for r in rows)
    plan.update(available=True, scenes=rows, estimated_credits=total,
                budget=job["credit_budget"] if state.get("budget_granted") else None,
                new_budget=plan["credits_used"] + total)
    return plan


def _begin_redo(cfg, conn, job_id: str, rows: list[dict], *, credits_used: int, confirm: int, reason: str,
                prepare=None):
    """Chuẩn bị tạo lại các cảnh trong `rows` ({"scene_id", "attempts"}): kiểm tra giới hạn thử lại TRƯỚC khi đổi gì,
    nâng giới hạn và ngân sách, giữ bản video cũ, (tùy chọn) gọi `prepare()` rồi bỏ clip hiện tại của từng cảnh.
    Trả về đường dẫn bản video cũ (hoặc None). Nơi gọi tự ghi lịch sử và đặt READY."""
    job = jobs.get_job(conn, job_id)
    targets = [r["scene_id"] for r in rows]
    # Nâng giới hạn số lần thử để mỗi cảnh được thêm đúng một lần tạo (kiểm tra trước, chưa đổi gì).
    cur_retries = max(0, int(job["max_attempts_per_scene"]) - 1)
    new_retries = max([cur_retries] + [r["attempts"] for r in rows])
    if new_retries > MAX_RETRIES:
        raise jobs.JobError(f"Có cảnh đã tạo {new_retries} lần, hết giới hạn thử lại tối đa ({MAX_RETRIES}).")
    if new_retries != cur_retries:
        grant(conn, job_id, retries=new_retries)
    for sid in targets:
        scene = scenes.get_scene(conn, job_id, sid)
        used = attempts.attempts_used(conn, job_id, sid)
        if min(int(jobs.get_job(conn, job_id)["max_attempts_per_scene"]), 1 + int(scene.get("retries") or 0)) <= used:
            raise jobs.JobError(f"Cảnh {sid} đang đặt giới hạn thử lại riêng quá thấp (đã tạo {used} lần). "
                                "Nâng 'Số lần thử lại' của cảnh đó rồi thử lại.")
    used_job = attempts.attempts_used(conn, job_id)
    if int(job["max_attempts_per_job"]) < used_job + len(targets):
        conn.execute("UPDATE jobs SET max_attempts_per_job=? WHERE job_id=?", (used_job + len(targets), job_id))
    grant(conn, job_id, credit_budget=credits_used + confirm)
    folder = runner.job_dir(cfg, job_id)
    backup = _backup_final(folder)
    if prepare:
        prepare()
    for sid in targets:
        att = attempts.verified_attempt(conn, job_id, sid)
        runner.reject_clip(conn, att["generation_attempt_id"], reason)
    return backup


def voice_redo(cfg, conn, job_id: str, *, only: list[str] | None = None, confirm_credits: int | None = None) -> dict:
    """Bỏ clip các cảnh lệch giọng và đặt lại để chạy tạo lại ĐÚNG những cảnh đó trên Flow (TỐN CREDIT).
    Phải kèm `confirm_credits` >= ước tính. Hàm này chỉ chuẩn bị (loại clip, nâng giới hạn, giữ bản video cũ, đặt READY);
    nơi gọi phải xếp tác vụ production_run để chạy. Sau khi chạy, bước so giọng và dựng lại tự diễn ra."""
    plan = voice_redo_plan(conn, job_id, only)
    if not plan["available"]:
        raise jobs.JobError(plan["reason"])
    need = plan["estimated_credits"]
    if confirm_credits is None or int(confirm_credits) < need:
        raise jobs.JobError(f"Tạo lại {len(plan['scenes'])} cảnh ước tính {need} credit. Cần xác nhận ít nhất "
                            f"{need} credit mới bắt đầu.")
    confirm = int(confirm_credits)
    targets = [r["scene_id"] for r in plan["scenes"]]
    backup = _begin_redo(cfg, conn, job_id, plan["scenes"], credits_used=plan["credits_used"], confirm=confirm,
                         reason="Giọng lệch so với các cảnh còn lại: tạo lại")
    state = load_state(jobs.get_job(conn, job_id))
    history = state.get("voice_redo_history") or []
    history.append({"at": now(), "scenes": targets, "estimated_credits": need, "confirmed_credits": confirm,
                    "previous_file": str(backup) if backup else None})
    state["voice_redo_history"] = history
    state["voice_redo"] = history[-1]
    save_state(conn, job_id, state)
    log_event(conn, "voice_redo", job_id=job_id,
              detail=f"tạo lại {', '.join(targets)}; ước tính {need} credit, ngân sách {plan['credits_used'] + confirm}")
    clear_pause(conn, job_id)
    jobs.set_status(conn, job_id, "READY", step="Tạo lại cảnh lệch giọng")
    return {"scenes": targets, "estimated_credits": need, "budget": plan["credits_used"] + confirm,
            "previous_file": str(backup) if backup else None}


def scene_redo_plan(conn, job_id: str, scene_id: str) -> dict:
    """Kế hoạch sửa và tạo lại MỘT cảnh (chỉ tính, không đổi gì, không mở Flow).
    Trả {"available", "reason", "scene_id", "index", "prompt", "credits", "attempts", "credits_used", "new_budget"}."""
    job = jobs.get_job(conn, job_id)
    state = load_state(job)
    ids = state.get("scene_ids") or []
    plan = {"available": False, "reason": None, "scene_id": scene_id, "index": ids.index(scene_id) + 1 if scene_id in ids else None,
            "prompt": None, "credits": 0, "attempts": 0, "credits_used": attempts.credits_committed(conn, job_id),
            "budget": job["credit_budget"] if state.get("budget_granted") else None, "new_budget": None}

    def no(reason):
        plan["reason"] = reason
        return plan
    if not job["auto"]:
        return no("Không phải công việc sản xuất tự động.")
    if job["status"] != "REVIEW":
        return no("Chỉ sửa và tạo lại được một cảnh khi video đang chờ duyệt.")
    if scene_id not in ids:
        return no("Không có cảnh này trong công việc.")
    if not attempts.verified_attempt(conn, job_id, scene_id):
        return no("Cảnh này chưa có clip đạt kiểm tra để thay.")
    if attempts.open_attempt(conn, job_id, scene_id):
        return no("Cảnh đang có lần tạo chưa xong.")
    cost = _scene_credit_estimate(conn, job_id, scene_id)
    if cost is None:
        return no(f"Chưa biết chi phí credit của cảnh {scene_id} nên không ước tính được.")
    plan.update(available=True, prompt=scenes.get_scene(conn, job_id, scene_id)["prompt"], credits=cost,
                attempts=attempts.attempts_used(conn, job_id, scene_id), new_budget=plan["credits_used"] + cost)
    return plan


def revise_scene(cfg, conn, job_id: str, scene_id: str, instruction: str, model) -> dict:
    """AI viết lại prompt của một cảnh theo yêu cầu (chỉ xem trước, không lưu, không tốn credit)."""
    from . import scene_revise
    plan = scene_redo_plan(conn, job_id, scene_id)
    if not plan["available"]:
        raise jobs.JobError(plan["reason"])
    try:
        return scene_revise.revise(model, plan["prompt"], instruction)
    except scene_revise.ReviseError as exc:
        raise jobs.JobError(str(exc)) from exc


def scene_redo(cfg, conn, job_id: str, scene_id: str, *, prompt: str, instruction: str = "",
               confirm_credits: int | None = None) -> dict:
    """Lưu prompt mới cho MỘT cảnh, bỏ clip cảnh đó và đặt lại để chạy tạo lại ĐÚNG cảnh này trên Flow (TỐN CREDIT).
    Các cảnh khác giữ nguyên clip. Phải kèm `confirm_credits` >= ước tính. Chỉ chuẩn bị; nơi gọi xếp tác vụ
    production_run. Sau khi chạy, bước so giọng và dựng lại video tự diễn ra."""
    from . import scene_revise
    plan = scene_redo_plan(conn, job_id, scene_id)
    if not plan["available"]:
        raise jobs.JobError(plan["reason"])
    prompt = (prompt or "").strip()
    if not prompt:
        raise jobs.JobError("Prompt mới đang trống.")
    if len(prompt) > scene_revise.MAX_PROMPT:
        raise jobs.JobError(f"Prompt quá dài (tối đa {scene_revise.MAX_PROMPT} ký tự).")
    need = plan["credits"]
    if confirm_credits is None or int(confirm_credits) < need:
        raise jobs.JobError(f"Tạo lại cảnh {scene_id} ước tính {need} credit. Cần xác nhận ít nhất {need} credit "
                            "mới bắt đầu.")
    confirm = int(confirm_credits)
    folder = runner.job_dir(cfg, job_id)
    old_prompt = plan["prompt"]

    def prepare():
        scenes.update_prompt(conn, job_id, scene_id, prompt)
        _write(folder / "prompts" / f"{scene_id}.txt", prompt)

    try:
        backup = _begin_redo(cfg, conn, job_id, [{"scene_id": scene_id, "attempts": plan["attempts"]}],
                             credits_used=plan["credits_used"], confirm=confirm, prepare=prepare,
                             reason="Người dùng sửa prompt cảnh này: tạo lại")
    except scenes.SceneError as exc:
        raise jobs.JobError(str(exc)) from exc
    state = load_state(jobs.get_job(conn, job_id))
    history = state.get("scene_redo_history") or []
    history.append({"at": now(), "scene_id": scene_id, "instruction": (instruction or "").strip()[:1000],
                    "old_prompt": old_prompt, "new_prompt": prompt, "estimated_credits": need,
                    "confirmed_credits": confirm, "previous_file": str(backup) if backup else None})
    state["scene_redo_history"] = history[-20:]
    state["scene_redo"] = history[-1]
    save_state(conn, job_id, state)
    log_event(conn, "scene_redo", job_id=job_id,
              detail=f"sửa và tạo lại {scene_id}; ước tính {need} credit, ngân sách {plan['credits_used'] + confirm}")
    clear_pause(conn, job_id)
    jobs.set_status(conn, job_id, "READY", step=f"Tạo lại cảnh {scene_id} theo prompt đã sửa")
    return {"scene_id": scene_id, "estimated_credits": need, "budget": plan["credits_used"] + confirm,
            "previous_file": str(backup) if backup else None}


def review(cfg, conn, job_id: str, decision: str, note: str = "") -> dict:
    job = jobs.get_job(conn, job_id)
    if job["status"] != "REVIEW":
        raise jobs.JobError("Video này không ở bước chờ duyệt.")
    note = (note or "").strip()
    if decision == "approve":
        conn.execute("UPDATE jobs SET review_status='APPROVED', review_note=? WHERE job_id=?", (note, job_id))
        jobs.set_status(conn, job_id, "APPROVED", step="Đã duyệt (ứng dụng không tự đăng)")
        return {"status": "APPROVED"}
    if decision == "reject":
        conn.execute("UPDATE jobs SET review_status='REJECTED', review_note=? WHERE job_id=?", (note, job_id))
        jobs.set_status(conn, job_id, "REJECTED", step="Đã loại")
        return {"status": "REJECTED"}
    if decision != "change":
        raise jobs.JobError("Quyết định không hợp lệ.")
    if not note:
        raise jobs.JobError("Hãy ghi rõ cần sửa gì.")
    source = {"kind": job["source_kind"] or "sheet"}
    if source["kind"] == "sheet":
        source["stt"] = job["source_stt"]
    elif source["kind"] == "link":
        source.update(url=job["source_video_url"], name=job["recipe_name"])
    else:
        source.update(path=job["source_file"], name=job["recipe_name"])
    request = ((job["transformation_request"] or "") + f"\nYêu cầu sửa sau khi xem bản trước: {note}").strip()
    new_id = jobs.create_production_job(
        conn, cfg.limits, source=source, request=request, profile=profile_of(job), gen_config=_job_config(job),
        custom=bool(job["gen_config_custom"]), credit_budget=None,
        retries=max(0, int(job["max_attempts_per_scene"]) - 1), parent_job_id=job_id)
    if job["source_file"] and source["kind"] != "file":
        conn.execute("UPDATE jobs SET source_file=? WHERE job_id=?", (job["source_file"], new_id))
    old_req = load_state(job).get("duration_request")
    if old_req:
        set_duration_request(conn, new_id, target_seconds=old_req.get("target_seconds"),
                             tolerance_seconds=old_req.get("tolerance_seconds"),
                             scene_count=old_req.get("scene_count"))
    if load_state(job).get("dialogue_request"):   # giữ lựa chọn lời thoại/giọng của bản trước
        set_dialogue_request(conn, new_id, **dialogue_request(load_state(job)))
    snap = load_state(job).get("voice_snapshot")
    if snap:   # bản sửa giữ đúng giọng của bản trước, kể cả khi giọng mặc định đã đổi
        new_state = load_state(jobs.get_job(conn, new_id))
        new_state["voice_snapshot"] = snap
        save_state(conn, new_id, new_state)
    if proof.images(load_state(job)):
        new_state = load_state(jobs.get_job(conn, new_id))
        proof.copy_to(load_state(job), new_state, runner.job_dir(cfg, new_id))
        save_state(conn, new_id, new_state)
    old_src, new_src = runner.job_dir(cfg, job_id) / "source", runner.job_dir(cfg, new_id) / "source"
    if old_src.is_dir():   # dùng lại bằng chứng (bản ghi lời nói, khung hình); không đụng tới file của bản cũ
        shutil.copytree(old_src, new_src, dirs_exist_ok=True)
    conn.execute("UPDATE jobs SET review_status='CHANGES_REQUESTED', review_note=? WHERE job_id=?", (note, job_id))
    jobs.set_status(conn, job_id, "REJECTED", step=f"Yêu cầu sửa → {new_id}")
    return {"status": "REJECTED", "new_job_id": new_id}


# ---------- hiển thị ----------
def _voice_problem(cfg, conn, state: dict) -> str:
    """Vì sao công việc dùng giọng cá nhân chưa đọc lời được ("" nếu ổn hoặc không dùng)."""
    req = dialogue_request(state)
    if req["mode"] != "voiceover" or (state.get("narration") or {}).get("ok"):
        return ""
    try:
        snap = state.get("voice_snapshot") or voice_profiles.snapshot(conn, cfg, req["voice_profile_id"])
        if not snap:
            return "Chưa chọn giọng cho công việc và chưa có giọng mặc định đã nghe duyệt."
        record = voice_profiles.from_snapshot(conn, cfg, snap)
    except voice_profiles.VoiceProfileError as exc:
        return str(exc)
    info = voice_base.get_provider(cfg, record["provider"]).info()
    return "" if info.get("configured") else (info.get("message") or "Công cụ giọng chưa sẵn sàng.")


def readiness(cfg, conn, job, model_status: dict, gen_problems: dict | None) -> dict:
    missing = []
    state = load_state(job)
    if job["source_kind"] == "file" and not (job["source_file"] and Path(job["source_file"]).is_file()):
        missing.append({"field": "source_file", "label": "File video gốc không còn trên máy: tải lại file.",
                        "action": "upload", "blocking": True})
    elif state["stages"].get("source", {}).get("status") == "blocked" and not job["source_file"]:
        dl = state.get("source_download") or {}
        why = (f"tự tải từ link TikTok không được: {dl.get('error')}" if dl.get("status") == "failed"
               else "không có link TikTok để tự tải")
        missing.append({"field": "source_file", "label": f"Chưa lấy được video gốc ({why}). Bấm Chạy lại để thử "
                        "tải lại, hoặc tải file video lên thay thế; ứng dụng không phân tích chỉ từ tên công thức.",
                        "action": "upload", "blocking": True})
    if not model_status.get("configured"):
        missing.append({"field": "script_model", "label": "Chưa có mô hình viết kịch bản: "
                        + (model_status.get("message") or ""), "action": "open_settings", "blocking": True})
    for err in (gen_problems or {}).get("errors") or []:
        missing.append({"field": f"gen_config.{err['field']}", "label": err["message"], "action": "open_settings",
                        "blocking": True})
    voice_problem = _voice_problem(cfg, conn, state)
    if voice_problem:
        missing.append({"field": "voice_profile", "label": voice_problem + " Ứng dụng sẽ dừng ở bước đọc lời, không "
                        "tự thay giọng khác.", "action": "open_voices", "blocking": False})
    if not state.get("budget_granted"):
        missing.append({"field": "credit_budget", "label": "Chưa cấp ngân sách credit: ứng dụng sẽ chạy tới lần kiểm "
                        "tra trên Flow (không tốn credit) rồi dừng để anh cấp.", "action": "set_budget",
                        "blocking": False})
    return {"ready": not any(m["blocking"] for m in missing), "missing": missing}


def _evidence_summary(folder: Path) -> dict | None:
    path = folder / "source" / "evidence.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return {"has_content": bool(data.get("has_content")), "missing": data.get("missing") or [],
            "items_count": len(data.get("items") or []), "notes": data.get("notes") or [],
            "items": [{k: i.get(k) for k in ("id", "kind", "label")} | {"text": (i.get("text") or "")[:3000 if i.get("kind") == "frame_description" else 400]}
                      for i in data.get("items") or []]}


def progress_label(conn, job, state=None) -> str:
    state = state or load_state(job)
    status = job["status"]
    if status == "REVIEW":
        return "Chờ anh duyệt"
    if status == "APPROVED":
        return "Đã duyệt"
    if status == "REJECTED":
        return "Đã loại" if job["review_status"] != "CHANGES_REQUESTED" else "Đã yêu cầu sửa"
    if status == "NEEDS_USER":
        f = friendly(job["error_code"], job["error_message"] or "", job["current_step"])
        return "Cần can thiệp: " + (f["title"] if f else "xem chi tiết")
    if status == "PAUSED" and job["pause_requested"]:
        return "Đã tạm dừng"
    if status == "DRAFT":
        return "Bản nháp – chưa bắt đầu"
    if job["pause_requested"] and status == "RUNNING":
        return "Đang dừng ở bước an toàn kế tiếp…"
    for key, label in STAGES:
        st = state["stages"].get(key)
        if st and st["status"] == "running":
            return st.get("detail") or label
    if status in ("READY", "RUNNING"):
        return "Đang chờ tới lượt"
    return job["current_step"] or status


def view(cfg, conn, job, file_url) -> dict:
    state = load_state(job)
    folder = runner.job_dir(cfg, job["job_id"])
    ids = state.get("scene_ids") or []
    done, total = scene_progress(conn, job["job_id"], ids)
    stages, current = [], None
    mode = dialogue_request(state)["mode"]
    for key, label in STAGES:
        st = state["stages"].get(key) or {}
        if key == "narration" and mode != "voiceover":
            st = {"status": "skipped", "detail": "Không dùng: " + ("Flow tự đọc lời trong clip." if mode == "ai"
                                                                  else "video không có lời.")
                  + " Chọn “Giọng cá nhân” để đọc lời bằng giọng mặc định."}
        status = st.get("status", "pending")
        if key == "review" and job["status"] in ("APPROVED", "REJECTED"):
            status = "done"
        if status in ("running", "blocked") and current is None:
            current = key
        shown = f"Tạo cảnh trên Flow (đã tải {done}/{total})" if key == "generate" and total else label
        stages.append({"id": key, "key": key, "label": shown, "status": status, "detail": st.get("detail", "")})
    last_check = state.get("last_check")
    if last_check:
        last_check = dict(last_check, screenshot_url=file_url(job["job_id"], last_check.get("screenshot")))
    plan = state.get("duration_plan")
    voice = voice_view(conn, job["job_id"], state)
    by_scene = {c["scene_id"]: c for c in (voice or {}).get("clips") or []}
    states = scene_states(conn, job["job_id"], ids, plan, file_url, set(state.get("face_scene_ids") or []))
    for item in states:
        c = by_scene.get(item["scene_id"])
        item["voice"] = {"status": c["status"], "score": c.get("score")} if c else None
        item["redo"] = None
        if job["status"] == "REVIEW":
            r = scene_redo_plan(conn, job["job_id"], item["scene_id"])
            item["redo"] = {k: r[k] for k in ("available", "reason", "prompt", "credits", "new_budget")}
    return {"auto": True, "duration": duration_view(state, folder), "voice": voice,
            "voice_redo": voice_redo_plan(conn, job["job_id"]), "voice_redo_last": state.get("voice_redo"),
            "scene_redo_last": state.get("scene_redo"),
            "scene_states": states,
            "reference": reference_view(cfg, job, state, file_url), "dialogue": dialogue_view(state),
            "narration": _narration_card(cfg, conn, job, state, file_url),
            "proof": proof_view(cfg, job, state, file_url),
            "scenes_submitted": submitted_count(conn, job["job_id"], ids),
            "cost_estimate": state.get("cost_estimate"), "stages": stages, "current_stage": current, "progress_label": progress_label(conn, job, state),
            "scenes_total": total, "scenes_done": done, "credits_used": attempts.credits_committed(conn, job["job_id"]),
            "credit_budget": job["credit_budget"] if state.get("budget_granted") else None,
            "budget_granted": bool(state.get("budget_granted")),
            "retries": max(0, int(job["max_attempts_per_scene"]) - 1), "pause_requested": bool(job["pause_requested"]),
            "analysis": state.get("analysis"), "script": state.get("script"), "evidence": _evidence_summary(folder),
            "last_check": last_check, "source": {"kind": job["source_kind"], "stt": job["source_stt"],
                                                 "url": job["source_video_url"], "file": job["source_file"],
                                                 "name": job["recipe_name"]}}


def _stored_reference(folder: Path | None) -> dict | None:
    """Thời lượng file gốc đã đo bằng ffprobe lúc phân tích nguồn (lưu trong evidence.json). Không đo được → None."""
    if folder is None:
        return None
    try:
        data = json.loads((folder / "source" / "evidence.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return dplan.reference_from_probe(data.get("probe") if isinstance(data, dict) else None)


def duration_view(state: dict, folder: Path | None = None) -> dict:
    """Thời lượng tham chiếu / mục tiêu / thực tế — lưu riêng, không trộn lẫn."""
    plan = state.get("duration_plan") or {}
    req = duration_request(state)
    final = state.get("final") or {}
    actual = final.get("actual_seconds") or report_seconds(final.get("qc") or {})
    # Công việc lập cảnh trước khi có kế hoạch thời lượng: không có mục tiêu, chỉ hiện số đo thật của file gốc.
    legacy = not plan and bool(state.get("scene_ids"))
    target = plan.get("target_seconds") or req["target_seconds"]
    return {"reference": plan.get("reference") or _stored_reference(folder),
            "legacy_plan": legacy,
            "target_seconds": None if legacy and not req["target_seconds"] else target,
            "target_is_reference": not req["target_seconds"] and plan.get("target_source", "reference") == "reference",
            "target_source": plan.get("target_source") or ("user" if req["target_seconds"] else "reference"),
            "scene_count_requested": req["scene_count"],
            "tolerance_seconds": plan.get("tolerance_seconds", req["tolerance_seconds"]),
            "actual_seconds": actual, "planned_scenes": len(plan.get("scenes") or []) or None,
            "scenes": plan.get("scenes") or [], "trim_seconds": plan.get("trim_seconds"),
            "summary": plan_summary(plan) if plan else None, "history": state.get("plan_history") or []}


BUCKETS = {"DRAFT": "processing", "READY": "processing", "RUNNING": "processing", "PAUSED": "processing",
           "REVIEW": "review", "NEEDS_USER": "intervention", "FAILED": "intervention", "APPROVED": "approved",
           "REJECTED": "closed", "CANCELLED": "closed", "COMPLETED": "closed"}


def stage_text(conn, job, state) -> str:
    status = job["status"]
    if status == "NEEDS_USER" or status == "FAILED":
        return "Cần can thiệp"
    if status == "APPROVED":
        return "Đã duyệt"
    text = progress_label(conn, job, state)
    if job["parent_job_id"] and BUCKETS.get(status) == "processing" and not job["pause_requested"]             and status != "DRAFT":
        return f"Đang sửa theo nhận xét – {text}"
    return text


def list_item(cfg, conn, job, file_url) -> dict:
    """Một dòng của bảng "Mục sản xuất video" — chỉ số liệu thật đọc từ DB/file, không có % hay giờ ước tính."""
    state = load_state(job)
    job_id = job["job_id"]
    ids = state.get("scene_ids") or []
    done, total = scene_progress(conn, job_id, ids)
    folder = runner.job_dir(cfg, job_id)
    dur = duration_view(state, folder)
    thumb = None
    try:
        frames = json.loads((folder / "source" / "evidence.json").read_text(encoding="utf-8")).get("keyframes") or []
        if frames:
            thumb = file_url(job_id, frames[0])
    except (OSError, ValueError):
        pass
    bucket = BUCKETS.get(job["status"], "processing")
    paused = job["status"] == "PAUSED" or bool(job["pause_requested"])
    actions = ["detail"]
    if bucket == "processing" and not paused and job["status"] != "DRAFT":
        actions.append("pause")
    if paused or job["status"] in ("NEEDS_USER", "DRAFT"):
        actions.append("resume")
    if job["status"] == "REVIEW":
        actions.append("review")
    if job["final_video_path"] and state.get("final"):
        actions.append("download")
    if job["status"] != "RUNNING":
        actions.append("delete")   # máy chủ vẫn kiểm tra lại (tác vụ đang chạy, lần tạo Flow chưa xong)
    error = None
    if bucket == "intervention":
        f = friendly(job["error_code"], job["error_message"] or "", job["current_step"])
        error = {"title": f["title"] if f else "Cần anh xem chi tiết", "code": job["error_code"]}
    return {"job_id": job_id, "name": job["recipe_name"] or job_id,
            "thumbnail_url": thumb, "status": job["status"], "bucket": bucket,
            "stage": stage_text(conn, job, state), "reference_seconds": (dur["reference"] or {}).get("seconds"),
            "target_seconds": dur["target_seconds"], "actual_seconds": dur["actual_seconds"],
            "scenes_downloaded": done, "scenes_submitted": submitted_count(conn, job_id, ids),
            "scenes_total": total or dur["planned_scenes"], "plan_changes": len(dur["history"]),
            "updated_at": job["updated_at"], "is_revision": bool(job["parent_job_id"]), "paused": paused,
            "actions": actions, "error": error,
            "download_url": f"/api/jobs/{job_id}/final.mp4" if "download" in actions else None}


def final_view(cfg, job, file_url) -> dict | None:
    state = load_state(job)
    final = state.get("final")
    if not final or not job["final_video_path"]:
        return None
    url = file_url(job["job_id"], job["final_video_path"])
    stamp = "".join(ch for ch in str(final.get("at") or "") if ch.isalnum())
    overlays = (final.get("qc") or {}).get("overlays")
    if overlays is None:   # video dựng trước chính sách mới: xem có file phụ đề trong báo cáo không
        overlays = {"subtitles": bool((final.get("qc") or {}).get("subtitles_file"))}
    return {"video_url": f"{url}?v={stamp}" if url and stamp else url,
            "overlays": overlays, "previous_file": bool(final.get("previous_file")),
            "download_url": f"/api/jobs/{job['job_id']}/final.mp4",
            "mp4_url": f"/api/jobs/{job['job_id']}/final.mp4", "qc": final.get("qc"),
            "summary": final.get("summary"), "actual_seconds": final.get("actual_seconds"),
            "gate": final.get("gate")}
