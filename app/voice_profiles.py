"""Hồ sơ giọng cá nhân: bản thu, quyền sử dụng, tạo giọng, nghe thử, duyệt, mặc định, lưu trữ, xóa.

File nằm trong data/voices/<voice_profile_id>/ (sample/original.*, sample/processed.wav, previews/*.wav).
File gốc được chép nguyên vẹn và không bao giờ bị sửa. Trạng thái: draft → ready → approved.
Chỉ công cụ thật (connectors/voice_base) mới đưa được hồ sơ sang "ready"; chưa kết nối thì hồ sơ ở "draft".
"""
from __future__ import annotations

import hashlib
import json
import shutil
import threading
import uuid
from pathlib import Path

from . import narration, source_fetch, voice_audio, voice_check
from .connectors import voice_base
from .db import get_state, now, set_state, transaction
from .redact import redact

DEFAULT_KEY = "default_voice_profile"
LANGUAGES = {"vi": "Tiếng Việt"}
RELATIONS = {"own": "Đây là giọng của chính tôi",
             "permitted": "Tôi được chủ giọng cho phép sử dụng"}
CONSENT_TEXT = ("Tôi xác nhận bản thu là giọng của tôi, hoặc chủ giọng đã đồng ý cho tôi tạo giọng tổng hợp từ bản thu "
                "này và dùng cho video. Tôi không dùng nó để giả mạo người khác.")
TEST_TEXT = ("Hôm nay chúng ta làm sinh tố bơ chuối. Chuẩn bị 1 quả bơ, 2 quả chuối chín, 200 ml sữa tươi và 15 g mật ong. "
             "Bạn đã bao giờ thử món này chưa? Đầu tiên, gọt vỏ rồi cắt nhỏ trái cây, sau đó cho vào máy xay trong "
             "30 giây. Vậy là xong, chúc bạn ngon miệng!")
MAX_PREVIEW_CHARS = 2000
STATUS_LABELS = {"draft": "Chưa tạo giọng", "ready": "Chờ nghe duyệt", "approved": "Đã duyệt"}

_SYNTH_LOCK = threading.Lock()   # mỗi lúc chỉ một lượt tạo giọng / đọc lời (máy không đủ cho nhiều lượt)


class VoiceProfileError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def folder(cfg, profile_id: str) -> Path:
    return cfg.data_dir / "voices" / profile_id


def history(conn, profile_id: str, action: str, detail: str | None = None) -> None:
    conn.execute("INSERT INTO voice_history(voice_profile_id, at, action, detail) VALUES (?,?,?,?)",
                 (profile_id, now(), action, redact(detail) if detail else None))


def _row(conn, profile_id: str) -> dict:
    row = conn.execute("SELECT * FROM voice_profiles WHERE voice_profile_id=? AND deleted_at IS NULL",
                       (profile_id,)).fetchone()
    if not row:
        raise VoiceProfileError("Không có hồ sơ giọng này.", 404)
    return dict(row)


def _update(conn, profile_id: str, **fields) -> None:
    fields["updated_at"] = now()
    columns = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE voice_profiles SET {columns} WHERE voice_profile_id=?", (*fields.values(), profile_id))


# ---------- công cụ kiểm tra (đều tùy chọn) ----------
def check_tools(cfg) -> dict:
    """vad_model / embedder dùng cho kiểm tra bản thu; thiếu mô hình thì trả None."""
    vad = voice_check.vad_path(cfg)
    embedder = None
    if voice_check.status(cfg).get("ready"):
        try:
            embedder = voice_check.VoiceEmbedder(voice_check.model_path(cfg), vad if vad.is_file() else None)
        except Exception:
            embedder = None
    return {"vad_model": vad if vad.is_file() else None, "embedder": embedder}


def transcriber(work: Path):
    """Hàm nghe lại bằng faster-whisper trên máy; không có công cụ → None."""
    if not source_fetch.whisper_python():
        return None

    def run(audio: Path):
        out = work / f"{Path(audio).stem}.transcript.json"
        try:
            data = source_fetch.default_transcribe(Path(audio), out, language="vi")
            return None if data is None else data.get("text", "")
        finally:
            out.unlink(missing_ok=True)

    return run


# ---------- hồ sơ ----------
def create(conn, cfg, *, name: str, sample: Path, original_name: str, relation: str, owner: str = "",
           confirmed: bool = False, language: str = "vi", transcript: str = "", tools: dict | None = None) -> dict:
    """Nhận bản thu, ghi xác nhận quyền, kiểm tra và tạo hồ sơ nháp. Bản thu hỏng → không lưu gì."""
    name = (name or "").strip()
    if not name or len(name) > 80:
        raise VoiceProfileError("Cần tên hồ sơ (tối đa 80 ký tự).", 400)
    if language not in LANGUAGES:
        raise VoiceProfileError("Hiện chỉ hỗ trợ hồ sơ tiếng Việt.", 400)
    if relation not in RELATIONS or not confirmed:
        raise VoiceProfileError("Cần xác nhận quyền sử dụng giọng trước khi lưu bản thu.", 400)
    owner = (owner or "").strip()[:120]
    if relation == "permitted" and not owner:
        raise VoiceProfileError("Cần ghi tên chủ giọng đã cho phép.", 400)
    suffix = sample.suffix.lower()   # theo file thật đã nhận, không theo tên do trình duyệt gửi
    if suffix not in voice_audio.SAMPLE_SUFFIXES:
        raise VoiceProfileError("Chỉ nhận file âm thanh: " + ", ".join(sorted(voice_audio.SAMPLE_SUFFIXES)), 400)
    if sample.stat().st_size > voice_audio.MAX_SAMPLE_BYTES:
        raise VoiceProfileError("Bản thu quá lớn (tối đa 50 MB).", 400)

    profile_id = f"voice_{uuid.uuid4().hex[:12]}"
    home = folder(cfg, profile_id)
    original = home / "sample" / f"original{suffix}"
    original.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(sample, original)
        tools = tools if tools is not None else check_tools(cfg)
        report = voice_audio.analyze(original, vad_model=tools.get("vad_model"), embedder=tools.get("embedder"))
        if not report["usable"]:
            problems = "; ".join(f"{c['label']}: {c['detail']}" for c in report["checks"] if c["status"] == "fail")
            raise VoiceProfileError(f"Bản thu chưa dùng được. {problems}", 400)
        processed = voice_audio.make_processed(original, home / "sample" / "processed.wav", report)
    except voice_audio.SampleError as exc:
        shutil.rmtree(home, ignore_errors=True)
        raise VoiceProfileError(str(exc), 400) from exc
    except BaseException:
        shutil.rmtree(home, ignore_errors=True)
        raise

    sample_info = {"original": f"sample/{original.name}", "original_name": Path(original_name).name[:160],
                   "sha256": hashlib.sha256(original.read_bytes()).hexdigest(),
                   "processed": "sample/processed.wav", "processing": processed, "report": report, "use": "processed"}
    consent = {"relation": relation, "owner": owner or None, "statement": CONSENT_TEXT, "confirmed_at": now()}
    stamp = now()
    with transaction(conn):
        conn.execute(
            "INSERT INTO voice_profiles(voice_profile_id, name, language, status, sample_json, transcript, "
            "consent_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (profile_id, name, language, "draft", json.dumps(sample_info, ensure_ascii=False),
             (transcript or "").strip()[:4000] or None, json.dumps(consent, ensure_ascii=False), stamp, stamp))
        history(conn, profile_id, "created", f"Nhận bản thu “{sample_info['original_name']}”; "
                f"quyền sử dụng: {RELATIONS[relation]}" + (f" ({owner})" if owner else ""))
    return view(conn, cfg, profile_id)


def build(conn, cfg, profile_id: str, *, provider_id: str | None, confirm_send: bool = False,
          sample_use: str = "processed", transcript: str | None = None) -> dict:
    """Tạo giọng bằng công cụ đã chọn. Công cụ ngoài máy chỉ được gửi bản thu khi confirm_send."""
    row = _row(conn, profile_id)
    if row["archived_at"]:
        raise VoiceProfileError("Hồ sơ đang lưu trữ. Khôi phục trước khi tạo giọng.")
    provider = voice_base.get_provider(cfg, provider_id)
    info = provider.info()
    if not info.get("configured"):
        raise VoiceProfileError(info.get("message") or "Công cụ giọng chưa sẵn sàng.")
    if info.get("kind") != "local" and not confirm_send:
        raise VoiceProfileError(f"Cần đồng ý gửi bản thu ra ngoài trước khi tạo giọng. {info.get('sends_to')}", 400)
    if sample_use not in ("original", "processed"):
        raise VoiceProfileError("Chọn bản gốc hoặc bản đã xử lý.", 400)
    text = (transcript if transcript is not None else row["transcript"] or "").strip()
    if info.get("requires_transcript") and not text:
        raise VoiceProfileError("Công cụ này cần lời đọc trong bản thu: hãy gõ đúng những gì đã nói.", 400)
    sample_info = json.loads(row["sample_json"])
    sample = folder(cfg, profile_id) / sample_info[sample_use]
    consent = json.loads(row["consent_json"])
    if info.get("kind") != "local":
        history(conn, profile_id, "sample_sent", info.get("sends_to"))
    try:
        with _SYNTH_LOCK:
            made = provider.create_voice(sample=sample, transcript=text or None, name=row["name"],
                                         language=row["language"], consent=consent)
    except voice_base.VoiceError as exc:
        _update(conn, profile_id, last_error=redact(str(exc)))
        history(conn, profile_id, "build_failed", str(exc))
        raise
    verification = made.get("verification") or {"status": "not_required",
                                                "note": info.get("verification_note")}
    pending = verification.get("status") in ("pending", "rejected")
    sample_info["use"] = sample_use
    _update(conn, profile_id, status="draft" if pending else "ready", provider=info["id"], provider_kind=info["kind"],
            provider_voice_id=made.get("provider_voice_id"), model=made.get("model"),
            model_version=made.get("model_version"), params_json=json.dumps(made.get("params") or {}, ensure_ascii=False),
            verification_json=json.dumps(verification, ensure_ascii=False), transcript=text or None,
            sample_json=json.dumps(sample_info, ensure_ascii=False), last_error=None, approved_at=None)
    history(conn, profile_id, "built", f"{info['name']} · model {made.get('model') or 'không rõ'}")
    if get_state(conn, DEFAULT_KEY) == profile_id:   # giọng đã đổi: phải nghe duyệt lại mới làm mặc định
        set_state(conn, DEFAULT_KEY, "")
    return view(conn, cfg, profile_id)


def _voice_record(row: dict, cfg) -> dict:
    sample_info = json.loads(row["sample_json"])
    return {"voice_profile_id": row["voice_profile_id"], "name": row["name"], "language": row["language"],
            "provider": row["provider"], "provider_kind": row["provider_kind"],
            "provider_voice_id": row["provider_voice_id"], "model": row["model"],
            "model_version": row["model_version"], "params": json.loads(row["params_json"] or "{}"),
            "transcript": row["transcript"],
            "sample_path": str(folder(cfg, row["voice_profile_id"]) / sample_info[sample_info.get("use", "processed")])}


def preview(conn, cfg, profile_id: str, text: str, *, tools: dict | None = None, transcribe="auto") -> dict:
    """Đọc một đoạn văn bản mới bằng hồ sơ này, kiểm tra và lưu file để nghe/tải."""
    row = _row(conn, profile_id)
    if row["status"] not in ("ready", "approved"):
        raise VoiceProfileError("Hồ sơ chưa tạo giọng nên chưa nghe thử được.")
    if row["archived_at"]:
        raise VoiceProfileError("Hồ sơ đang lưu trữ.")
    text = (text or "").strip()
    if not text or len(text) > MAX_PREVIEW_CHARS:
        raise VoiceProfileError(f"Nhập văn bản nghe thử (tối đa {MAX_PREVIEW_CHARS} ký tự).", 400)
    provider = voice_base.get_provider(cfg, row["provider"])
    info = provider.info()
    if not info.get("configured"):
        raise VoiceProfileError(info.get("message") or "Công cụ giọng chưa sẵn sàng.")
    synthesis_id = f"syn_{uuid.uuid4().hex[:12]}"
    previews = folder(cfg, profile_id) / "previews"
    target = previews / f"{synthesis_id}.wav"
    record = _voice_record(row, cfg)
    try:
        with _SYNTH_LOCK:
            made = narration.synthesize(provider, record, text, target)
    except voice_base.VoiceError as exc:
        _update(conn, profile_id, last_error=redact(str(exc)))
        history(conn, profile_id, "preview_failed", str(exc))
        raise
    tools = tools if tools is not None else check_tools(cfg)
    listen = transcriber(previews) if transcribe == "auto" else transcribe
    result = narration.check(target, text, vad_model=tools.get("vad_model"), embedder=tools.get("embedder"),
                             sample=Path(record["sample_path"]), transcribe=listen)
    result["joins"] = made["joins"]
    cost = "; ".join(dict.fromkeys(made["cost"])) or info.get("cost_note")
    with transaction(conn):
        conn.execute("INSERT INTO voice_syntheses(synthesis_id, voice_profile_id, text, file, seconds, provider, "
                     "model, cost_text, check_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (synthesis_id, profile_id, text, f"previews/{target.name}", made["seconds"], row["provider"],
                      made["model"] or row["model"], cost,
                      json.dumps({**result, "provider_voice_id": row["provider_voice_id"]}, ensure_ascii=False), now()))
        _update(conn, profile_id, last_error=None)
        history(conn, profile_id, "preview", f"{made['seconds']:.1f} giây")
    return view(conn, cfg, profile_id)


def approve(conn, cfg, profile_id: str, synthesis_id: str) -> dict:
    """Người dùng đã nghe một bản thử của đúng giọng hiện tại và đồng ý dùng."""
    row = _row(conn, profile_id)
    if row["status"] not in ("ready", "approved"):
        raise VoiceProfileError("Hồ sơ chưa tạo giọng.")
    made = conn.execute("SELECT check_json, provider FROM voice_syntheses WHERE synthesis_id=? AND voice_profile_id=?",
                        (synthesis_id, profile_id)).fetchone()
    if not made or made["provider"] != row["provider"] \
            or json.loads(made["check_json"] or "{}").get("provider_voice_id") != row["provider_voice_id"]:
        raise VoiceProfileError("Hãy tạo và nghe một bản thử của giọng hiện tại rồi mới duyệt.")
    _update(conn, profile_id, status="approved", approved_at=now())
    history(conn, profile_id, "approved", f"Duyệt sau khi nghe bản thử {synthesis_id}")
    return view(conn, cfg, profile_id)


def default_id(conn) -> str | None:
    value = get_state(conn, DEFAULT_KEY)
    if not value:
        return None
    row = conn.execute("SELECT 1 FROM voice_profiles WHERE voice_profile_id=? AND status='approved' "
                       "AND archived_at IS NULL AND deleted_at IS NULL", (value,)).fetchone()
    return value if row else None


def set_default(conn, profile_id: str | None) -> None:
    if profile_id:
        row = _row(conn, profile_id)
        if row["status"] != "approved" or row["archived_at"]:
            raise VoiceProfileError("Chỉ hồ sơ đã nghe duyệt và đang dùng mới đặt mặc định được.")
    previous = get_state(conn, DEFAULT_KEY)
    set_state(conn, DEFAULT_KEY, profile_id or "")
    if previous and previous != profile_id:
        history(conn, previous, "default_removed")
    if profile_id:
        history(conn, profile_id, "default_set")


def rename(conn, cfg, profile_id: str, name: str) -> dict:
    row = _row(conn, profile_id)
    name = (name or "").strip()
    if not name or len(name) > 80:
        raise VoiceProfileError("Cần tên hồ sơ (tối đa 80 ký tự).", 400)
    _update(conn, profile_id, name=name)
    history(conn, profile_id, "renamed", f"{row['name']} → {name}")
    return view(conn, cfg, profile_id)


def archive(conn, cfg, profile_id: str, archived: bool) -> dict:
    _row(conn, profile_id)
    if archived and get_state(conn, DEFAULT_KEY) == profile_id:
        set_state(conn, DEFAULT_KEY, "")
    _update(conn, profile_id, archived_at=now() if archived else None)
    history(conn, profile_id, "archived" if archived else "restored")
    return view(conn, cfg, profile_id)


def delete(conn, cfg, profile_id: str) -> str:
    """Xóa vĩnh viễn bản thu và bản nghe thử trên máy; xóa phía công cụ nếu công cụ hỗ trợ.
    Công cụ hỗ trợ xóa mà xóa lỗi → giữ nguyên hồ sơ. Trả câu mô tả đã xóa được gì."""
    row = _row(conn, profile_id)
    message = "Đã xóa bản thu và bản nghe thử trên máy này."
    if row["provider_voice_id"]:
        provider = voice_base.get_provider(cfg, row["provider"])
        info = provider.info()
        if info.get("configured") and info.get("remote_delete"):
            done = provider.delete_voice(_voice_record(row, cfg))   # lỗi → VoiceError, không xóa gì
            if not done.get("deleted"):
                raise VoiceProfileError("Công cụ chưa xóa được giọng: " + str(done.get("message") or "không rõ lý do"))
            message += " " + (done.get("message") or "Đã yêu cầu công cụ xóa giọng.")
        elif row["provider_kind"] != "local":
            message += (f" Giọng đã tạo ở “{row['provider']}” (mã {row['provider_voice_id']}) CHƯA được xóa: "
                        "hãy xóa trực tiếp tại trang của nhà cung cấp.")
    if get_state(conn, DEFAULT_KEY) == profile_id:
        set_state(conn, DEFAULT_KEY, "")
    shutil.rmtree(folder(cfg, profile_id), ignore_errors=True)
    if folder(cfg, profile_id).exists():
        raise VoiceProfileError("Không xóa được hết file (có thể đang được mở). Đóng trình phát rồi xóa lại.")
    with transaction(conn):
        conn.execute("DELETE FROM voice_syntheses WHERE voice_profile_id=?", (profile_id,))
        _update(conn, profile_id, deleted_at=now(), transcript=None, sample_json="{}", provider_voice_id=None)
        history(conn, profile_id, "deleted", message)
    return message


# ---------- xem ----------
def view(conn, cfg, profile_id: str, *, full: bool = True) -> dict:
    row = _row(conn, profile_id)
    sample_info = json.loads(row["sample_json"])
    base = f"/api/voices/{profile_id}"
    syntheses = [dict(r) for r in conn.execute(
        "SELECT * FROM voice_syntheses WHERE voice_profile_id=? ORDER BY created_at DESC, rowid DESC", (profile_id,))]
    for item in syntheses:
        item["check"] = json.loads(item.pop("check_json") or "{}")
        item["current_voice"] = item["check"].pop("provider_voice_id", None) == row["provider_voice_id"]
        item["url"] = f"{base}/syntheses/{item['synthesis_id']}.wav"
        item.pop("file")
    info = voice_base.get_provider(cfg, row["provider"]).info() if row["provider"] else None
    out = {"voice_profile_id": profile_id, "name": row["name"], "language": row["language"],
           "status": row["status"], "status_label": STATUS_LABELS.get(row["status"], row["status"]),
           "archived": bool(row["archived_at"]), "is_default": default_id(conn) == profile_id,
           "provider": row["provider"], "provider_name": info["name"] if info and info.get("id") else row["provider"],
           "provider_kind": row["provider_kind"], "provider_ready": bool(info and info.get("configured")),
           "provider_voice_id": row["provider_voice_id"], "model": row["model"],
           "model_version": row["model_version"], "created_at": row["created_at"], "updated_at": row["updated_at"],
           "approved_at": row["approved_at"], "last_error": row["last_error"],
           "last_preview": syntheses[0] if syntheses else None}
    if full:
        out.update({
            "params": json.loads(row["params_json"] or "{}"), "transcript": row["transcript"],
            "consent": json.loads(row["consent_json"]), "verification": json.loads(row["verification_json"] or "{}"),
            "sample": {"original_name": sample_info.get("original_name"), "report": sample_info.get("report"),
                       "processing": sample_info.get("processing"), "use": sample_info.get("use"),
                       "original_url": f"{base}/sample/original", "processed_url": f"{base}/sample/processed"},
            "syntheses": syntheses,
            "history": [dict(r) for r in conn.execute(
                "SELECT at, action, detail FROM voice_history WHERE voice_profile_id=? ORDER BY id DESC LIMIT 50",
                (profile_id,))]})
    return out


def list_profiles(conn, cfg) -> list[dict]:
    ids = [r["voice_profile_id"] for r in conn.execute(
        "SELECT voice_profile_id FROM voice_profiles WHERE deleted_at IS NULL "
        "ORDER BY archived_at IS NOT NULL, created_at DESC")]
    return [view(conn, cfg, i) for i in ids]


def choices(conn, cfg) -> list[dict]:
    """Hồ sơ giọng chọn được cho công việc: đã nghe duyệt, chưa lưu trữ."""
    return [{"id": p["voice_profile_id"], "name": p["name"], "is_default": p["is_default"],
             "ready": p["provider_ready"], "provider_kind": p["provider_kind"]}
            for p in list_profiles(conn, cfg) if p["status"] == "approved" and not p["archived"]]


def sample_file(conn, cfg, profile_id: str, which: str) -> Path:
    sample_info = json.loads(_row(conn, profile_id)["sample_json"])
    if which not in ("original", "processed"):
        raise VoiceProfileError("Không có file này.", 404)
    path = folder(cfg, profile_id) / sample_info[which]
    if not path.is_file():
        raise VoiceProfileError("Không có file này.", 404)
    return path


def synthesis_file(conn, cfg, profile_id: str, synthesis_id: str) -> Path:
    _row(conn, profile_id)
    row = conn.execute("SELECT file FROM voice_syntheses WHERE synthesis_id=? AND voice_profile_id=?",
                       (synthesis_id, profile_id)).fetchone()
    path = folder(cfg, profile_id) / row["file"] if row else None
    if not path or not path.is_file():
        raise VoiceProfileError("Không có file này.", 404)
    return path


# ---------- dùng cho công việc ----------
def snapshot(conn, cfg, job_choice: str | None = None) -> dict | None:
    """Bản chụp giọng cho một công việc: giọng riêng của công việc → giọng mặc định hệ thống.
    Chỉ nhận hồ sơ đã duyệt và đang dùng. Không có hồ sơ nào → None; chọn hồ sơ không dùng được → lỗi."""
    chosen = job_choice or default_id(conn)
    if not chosen:
        return None
    row = _row(conn, chosen)
    if row["status"] != "approved" or row["archived_at"]:
        raise VoiceProfileError(f"Hồ sơ giọng “{row['name']}” chưa được duyệt hoặc đang lưu trữ.")
    record = _voice_record(row, cfg)
    record.pop("sample_path")
    record.update({"source": "job" if job_choice else "default", "taken_at": now(),
                   "sample_use": json.loads(row["sample_json"]).get("use", "processed")})
    return record


def from_snapshot(conn, cfg, snap: dict) -> dict:
    """Bản ghi giọng để đọc lời theo bản chụp của công việc. Hồ sơ đã xóa hoặc đã tạo lại giọng khác → lỗi,
    không bao giờ tự lấy giọng khác."""
    row = conn.execute("SELECT * FROM voice_profiles WHERE voice_profile_id=? AND deleted_at IS NULL",
                       (snap["voice_profile_id"],)).fetchone()
    if not row:
        raise VoiceProfileError(f"Hồ sơ giọng “{snap.get('name')}” của công việc này đã bị xóa.")
    if row["provider"] != snap.get("provider") or row["provider_voice_id"] != snap.get("provider_voice_id"):
        raise VoiceProfileError(f"Hồ sơ giọng “{row['name']}” đã được tạo lại sau khi công việc chụp cấu hình.")
    record = _voice_record(dict(row), cfg)
    sample_info = json.loads(row["sample_json"])
    record.update({k: snap.get(k) for k in ("model", "model_version", "params", "name")})
    record["sample_path"] = str(folder(cfg, row["voice_profile_id"]) / sample_info[snap.get("sample_use", "processed")])
    return record


def synth_lock() -> threading.Lock:
    return _SYNTH_LOCK
