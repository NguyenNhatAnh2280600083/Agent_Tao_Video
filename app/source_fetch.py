"""Thu thập BẰNG CHỨNG về video nguồn trước khi phân tích/viết kịch bản.

Module này CHỈ thu thập, không tự viết phân tích:
- Dòng trong Sheet (bản sao source_videos): lượt xem là giá trị LƯU TRONG SHEET, không phải lượt xem hiện tại.
- TikTok oEmbed chính thức (https://www.tiktok.com/oembed) cho link tiktok.com: tiêu đề/chú thích, tác giả.
  File video gốc do production._ensure_source_file tự tải từ link (link_download, yt-dlp) và gán vào source_file.
- File video (tự tải từ link hoặc người dùng tải lên): thông số (ffprobe), khung hình mẫu, lời nói (faster-whisper chạy local),
  diễn biến hình ảnh: mô hình đọc ảnh chạy local (vision.py, qwen2.5vl qua Ollama) tự mô tả khung hình — cần cho video
  không lời/không chú thích. Mô tả này là TỰ ĐỘNG, có thể nhầm chi tiết.
- Yêu cầu biến đổi của người dùng.
Kết quả ghi vào <job>/source/evidence.json.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from . import media
from .db import now

UPLOAD_SUFFIXES = {".mp4", ".mov", ".webm", ".mkv"}
OEMBED_URL = "https://www.tiktok.com/oembed"
MAX_KEYFRAMES = 6            # khung hình để anh chọn ảnh người tham chiếu (images/ref_NN.jpg)
VISION_FRAMES = 12           # khung hình dày hơn cho mô hình đọc ảnh (source/frames/), phủ đủ các bước
MIN_TRANSCRIPT_CHARS = 20
MIN_DESCRIBED_FRAMES = 3
WHISPER_SCRIPT = Path(__file__).resolve().parent / "tools" / "transcribe_whisper.py"
DEFAULT_WHISPER_PYTHON = Path(r"C:\Users\Admin\AppData\Local\Programs\Python\Python312\python.exe")
WHISPER_TIMEOUT = 1800

MISSING_SPEECH = "Chưa có lời nói/chú thích của video gốc: cần tải file video gốc lên"
MISSING_SPEECH_FILE = ("Chưa có nội dung của video gốc: không nhận dạng được lời nói (video chỉ có nhạc/không lời, "
                       "hoặc phiên âm thất bại) và chưa mô tả được khung hình bằng mô hình đọc ảnh — xem ghi chú")
MISSING_FRAMES = "Chưa có khung hình của video gốc: cần tải file video gốc lên"
MISSING_FRAMES_FILE = "Chưa trích được khung hình từ file video đã tải lên (xem ghi chú)"


# Câu Whisper hay "bịa" trên đoạn chỉ có nhạc (học từ phụ đề YouTube), không phải lời trong video
HALLUCINATION_MARKERS = ("subscribe", "đăng ký kênh", "đăng kí kênh", "ghiền mì gõ", "thanks for watching",
                         "thank you for watching", "cảm ơn các bạn đã theo dõi", "hẹn gặp lại các bạn",
                         "amara.org", "like và share")


def is_hallucination(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in HALLUCINATION_MARKERS)


class TranscribeUnavailable(Exception):
    """Không có Python/faster-whisper để phiên âm."""


# ---------- phiên âm mặc định ----------
def whisper_python() -> str | None:
    env = (os.environ.get("AGENT_WHISPER_PYTHON") or "").strip().strip('"')
    if env:
        return env if Path(env).is_file() else None
    return str(DEFAULT_WHISPER_PYTHON) if DEFAULT_WHISPER_PYTHON.is_file() else None


def default_transcribe(path: Path, out_json: Path, *, model: str = "small", language: str = "auto") -> dict | None:
    python = whisper_python()
    if not python:
        raise TranscribeUnavailable("không tìm thấy Python có faster-whisper (đặt biến môi trường AGENT_WHISPER_PYTHON)")
    out_json = Path(out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "PYTHONIOENCODING": "utf-8"}
    args = [python, "-I", str(WHISPER_SCRIPT), str(path), str(out_json), "--model", model, "--language", language]
    result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=WHISPER_TIMEOUT, env=env, shell=False)
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()[-3:]
        raise RuntimeError(f"faster-whisper thoát mã {result.returncode}: {' | '.join(tail)[:400]}")
    data = json.loads(out_json.read_text(encoding="utf-8"))
    data.setdefault("model", model)
    return data


def default_fetch_oembed(url: str) -> dict | None:
    import httpx
    res = httpx.get(OEMBED_URL, params={"url": url}, timeout=15, follow_redirects=True)
    res.raise_for_status()
    data = res.json()
    return data if isinstance(data, dict) else None


# ---------- tiện ích ----------
def is_tiktok_url(url: str | None) -> bool:
    try:
        host = (urlparse(url or "").hostname or "").lower()
    except ValueError:
        return False
    return host == "tiktok.com" or host.endswith(".tiktok.com")


def file_signature(path: str | Path | None) -> str | None:
    if not path:
        return None
    p = Path(path)
    try:
        st = p.stat()
    except OSError:
        return f"{p}|missing"
    return f"{p.resolve()}|{st.st_size}|{st.st_mtime_ns}"


def _inputs_signature(job: dict, kind: str, file_sig: str | None) -> str:
    keys = (kind, job.get("source_stt"), job.get("source_video_url"), file_sig,
            job.get("transformation_request"))
    return hashlib.sha256(json.dumps(keys, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def source_kind_of(job: dict) -> str:
    kind = job.get("source_kind")
    if kind in ("sheet", "link", "file"):
        return kind
    return "sheet" if job.get("source_stt") else "link"


def _sheet_row(conn, stt) -> dict | None:
    if stt in (None, ""):
        return None
    row = conn.execute("SELECT * FROM source_videos WHERE stt=? ORDER BY duplicate_of_row IS NOT NULL, row_number "
                       "LIMIT 1", (str(stt),)).fetchone()
    return dict(row) if row else None


def _sheet_text(row: dict) -> str:
    lines = [f"STT trong Sheet: {row['stt']} (dòng {row['row_number']})"]
    for key, label in (("category", "Nhóm"), ("recipe_name", "Tên công thức (ghi trong Sheet)"),
                       ("channel", "Kênh TikTok"), ("posted_date", "Ngày đăng (ghi trong Sheet)"),
                       ("video_url", "Link video"), ("reference_url", "Nguồn đối chiếu")):
        if row.get(key):
            lines.append(f"{label}: {row[key]}")
    if row.get("views_raw"):
        col = row.get("views_label") or "lượt xem"
        lines.append(f"Lượt xem LƯU TRONG SHEET (cột \"{col}\", bản sao đồng bộ lúc {row.get('synced_at')}): "
                     f"{row['views_raw']} — đây là con số ghi trong Sheet, KHÔNG phải lượt xem hiện tại")
    return "\n".join(lines)


def _probe_summary(data: dict) -> dict:
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = float(data.get("format", {}).get("duration") or (video or {}).get("duration") or 0)
    rotation = 0
    if video:
        rotation = next((d.get("rotation") for d in video.get("side_data_list", []) if "rotation" in d), 0) or 0
    width, height = (video or {}).get("width"), (video or {}).get("height")
    if width and height and abs(int(rotation)) % 180 == 90:
        width, height = height, width
    return {"duration_seconds": round(duration, 3), "width": width, "height": height,
            "fps": media._rate((video or {}).get("avg_frame_rate")),
            "video_codec": (video or {}).get("codec_name"), "has_video": video is not None,
            "has_audio": audio is not None, "audio_codec": (audio or {}).get("codec_name"),
            "size_bytes": int(data.get("format", {}).get("size") or 0) or None}


def extract_keyframes(path: Path, images_dir: Path, duration: float, count: int = MAX_KEYFRAMES) -> list[tuple[float, Path]]:
    ffmpeg = media._tool("ffmpeg")
    images_dir.mkdir(parents=True, exist_ok=True)
    if duration <= 0:
        times = [0.0]
    else:
        n = max(1, min(count, int(duration // 0.5) or 1))
        times = [round(duration * (i + 0.5) / n, 3) for i in range(n)]
    out = []
    for i, t in enumerate(times, start=1):
        target = images_dir / f"ref_{i:02d}.jpg"
        result = media._run([ffmpeg, "-y", "-v", "error", "-ss", f"{t}", "-i", str(path), "-frames:v", "1",
                             "-q:v", "2", str(target)], timeout=120)
        if result.returncode == 0 and target.is_file() and target.stat().st_size > 0:
            out.append((t, target))
    return out


# ---------- chính ----------
def _assess(evidence: dict, uploaded: bool) -> None:
    """Tính lại has_content / missing từ chú thích, lời nói và mô tả khung hình."""
    caption = ((evidence.get("oembed") or {}).get("title") or "").strip()
    transcript = evidence.get("transcript") or {}
    described = [f for f in (evidence.get("visual") or {}).get("frames") or [] if f.get("text")]
    evidence["has_content"] = (bool(caption) or len((transcript.get("text") or "").strip()) >= MIN_TRANSCRIPT_CHARS
                               or len(described) >= MIN_DESCRIBED_FRAMES)
    missing = []
    if not evidence["has_content"]:
        missing.append(MISSING_SPEECH_FILE if uploaded else MISSING_SPEECH)
    if not evidence.get("keyframes"):
        missing.append(MISSING_FRAMES_FILE if uploaded else MISSING_FRAMES)
    evidence["missing"] = missing


def _needs_visual(evidence: dict, file_path: Path | None) -> bool:
    return bool(file_path and file_path.is_file() and (evidence.get("probe") or {}).get("has_video")
                and (evidence.get("visual") or {}).get("status") != "done")


def _add_visual(evidence: dict, file_path: Path, source_dir: Path, describe, log) -> None:
    """Trích khung hình dày hơn rồi nhờ mô hình đọc ảnh (local) mô tả; thêm 1 mục bằng chứng "frame_description"."""
    from .vision import VisionUnavailable
    notes = [n for n in evidence.get("notes") or [] if not n.startswith("Chưa mô tả khung hình")]
    evidence["notes"] = notes
    evidence["items"] = [i for i in evidence.get("items") or [] if i.get("kind") != "frame_description"]
    duration = (evidence.get("probe") or {}).get("duration_seconds") or 0
    try:
        frames = extract_keyframes(file_path, source_dir / "frames", duration, count=VISION_FRAMES)
    except (media.MediaToolError, subprocess.TimeoutExpired) as exc:
        frames = []
        notes.append(f"Chưa mô tả khung hình: không trích được khung hình ({str(exc)[:150]}).")
    if not frames:
        evidence["visual"] = {"status": "failed", "frames": []}
        return
    log(f"Đang nhờ mô hình đọc ảnh (chạy trên máy) mô tả {len(frames)} khung hình...")
    try:
        result = describe(frames, log=log)
    except VisionUnavailable as exc:
        evidence["visual"] = {"status": "unavailable", "frames": [], "error": str(exc)}
        notes.append(f"Chưa mô tả khung hình: {exc}")
        log(f"Chưa mô tả khung hình: {exc}")
        return
    except Exception as exc:  # lỗi bất ngờ của bộ mô tả: ghi chú, không dừng
        evidence["visual"] = {"status": "failed", "frames": [], "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        notes.append(f"Chưa mô tả khung hình: {evidence['visual']['error']}")
        return
    described = [f for f in result.get("frames") or [] if (f.get("text") or "").strip()]
    model = result.get("model") or "mô hình đọc ảnh"
    evidence["visual"] = {"status": "done" if described else "failed", "model": model, "at": now(),
                          "frames": result.get("frames") or []}
    if not described:
        notes.append("Chưa mô tả khung hình: mô hình đọc ảnh không trả lời được khung nào.")
        return
    if len(described) < len(frames):
        notes.append(f"Mô hình đọc ảnh bỏ trống {len(frames) - len(described)}/{len(frames)} khung hình.")
    items = evidence["items"]
    items.append({"id": f"E{len(items) + 1}", "kind": "frame_description",
                  "label": (f"Diễn biến hình ảnh: {model} tự mô tả {len(described)} khung hình theo thời gian "
                            "(tự động, tiếng Anh, có thể nhầm chi tiết)"),
                  "text": "\n".join(f"{f['t']:.1f}s: {f['text'].strip()}" for f in described),
                  "path": str(source_dir / "frames")})
    log(f"Đã mô tả {len(described)} khung hình.")


def _save(target: Path, evidence: dict) -> None:
    tmp = target.with_name(target.name + ".part")
    tmp.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)


def _default_describe(frames, log=print):
    from . import vision
    return vision.describe_frames(frames, log=log)


def gather_evidence(cfg, conn, job: dict, job_dir: Path, *, log=print, force: bool = False,
                    transcribe=None, fetch_oembed=None, describe_frames=None) -> dict:
    job_dir = Path(job_dir)
    source_dir = job_dir / "source"
    source_dir.mkdir(parents=True, exist_ok=True)
    target = source_dir / "evidence.json"
    kind = source_kind_of(job)
    file_path = Path(job["source_file"]) if job.get("source_file") else None
    file_sig = file_signature(file_path)
    inputs_sig = _inputs_signature(job, kind, file_sig)

    if target.is_file() and not force:
        try:
            cached = json.loads(target.read_text(encoding="utf-8"))
            if cached.get("source_file_sig") == file_sig and cached.get("inputs_sig") == inputs_sig:
                log("Dùng lại bằng chứng nguồn đã thu thập (nguồn không đổi).")
                if _needs_visual(cached, file_path):   # bằng chứng cũ chưa có mô tả khung hình → bổ sung
                    _add_visual(cached, file_path, source_dir, describe_frames or _default_describe, log)
                    _assess(cached, True)
                    _save(target, cached)
                return cached
        except (OSError, ValueError):
            pass

    transcribe = transcribe or default_transcribe
    fetch_oembed = fetch_oembed or default_fetch_oembed
    items: list[dict] = []
    notes: list[str] = []
    missing: list[str] = []
    keyframes: list[str] = []
    transcript = probe_info = oembed = None

    def add(item_kind, label, text, path=None):
        items.append({"id": f"E{len(items) + 1}", "kind": item_kind, "label": label, "text": text,
                      "path": str(path) if path else None})

    # 1) Dòng trong Sheet
    row = _sheet_row(conn, job.get("source_stt"))
    if row:
        add("sheet_metadata", f"Dòng Sheet STT {row['stt']}", _sheet_text(row))
        log(f"Đã đọc dòng Sheet STT {row['stt']}.")
    elif job.get("source_stt"):
        notes.append(f"Không thấy STT {job['source_stt']} trong bản sao Sheet (cần đồng bộ Sheet).")

    # 2) TikTok oEmbed chính thức
    url = job.get("source_video_url") or (row or {}).get("video_url")
    if url and is_tiktok_url(url):
        failed = False
        try:
            data = fetch_oembed(url)
        except Exception as exc:  # mạng/HTTP/JSON: chỉ ghi chú, không dừng
            data, failed = None, True
            notes.append(f"Không đọc được TikTok oEmbed: {type(exc).__name__}: {str(exc)[:200]}")
        if data:
            oembed = {k: data.get(k) for k in ("title", "author_name", "author_url", "thumbnail_url")
                      if data.get(k) not in (None, "")}
            caption = (data.get("title") or "").strip()
            parts = [f"Chú thích (title): {caption}" if caption else "Chú thích (title): (oEmbed không trả về chú thích)"]
            if oembed.get("author_name"):
                parts.append(f"Tác giả: {oembed['author_name']}")
            if oembed.get("thumbnail_url"):
                parts.append("Có ảnh bìa (thumbnail_url) từ oEmbed")
            add("oembed", "TikTok oEmbed (chính thức)", "\n".join(parts))
            if not caption:
                notes.append("TikTok oEmbed không có chú thích cho video này.")
            log("Đã đọc TikTok oEmbed." + ("" if caption else " Không có chú thích."))
        elif not failed:
            notes.append("TikTok oEmbed không trả về dữ liệu.")
    elif url:
        notes.append("Link không phải tiktok.com: không đọc oEmbed, không tải video từ link.")

    # 3) File video tải lên
    if file_path:
        if not file_path.is_file():
            notes.append(f"Không thấy file video đã tải lên: {file_path}")
        elif file_path.suffix.lower() not in UPLOAD_SUFFIXES:
            notes.append(f"Định dạng {file_path.suffix} không hỗ trợ (chỉ {', '.join(sorted(UPLOAD_SUFFIXES))}).")
        else:
            try:
                probe_info = _probe_summary(media.probe(file_path))
                add("probe", "Thông số file video (ffprobe)",
                    f"Thời lượng {probe_info['duration_seconds']}s, {probe_info['width']}x{probe_info['height']}, "
                    f"{probe_info['fps']} fps, hình {probe_info['video_codec']}, "
                    f"tiếng: {probe_info['audio_codec'] if probe_info['has_audio'] else 'không có'}", file_path)
                log(f"Đã đọc thông số file: {probe_info['duration_seconds']}s.")
            except (media.MediaToolError, ValueError, subprocess.TimeoutExpired) as exc:
                notes.append(f"Không đọc được thông số file video: {str(exc)[:200]}")
            if probe_info and probe_info["has_video"]:
                try:
                    for t, frame in extract_keyframes(file_path, job_dir / "images", probe_info["duration_seconds"]):
                        keyframes.append(str(frame))
                        add("keyframe", f"Khung hình tại {t:.1f}s", f"Khung hình trích từ video gốc tại {t:.1f}s", frame)
                    log(f"Đã trích {len(keyframes)} khung hình.")
                except (media.MediaToolError, subprocess.TimeoutExpired) as exc:
                    notes.append(f"Không trích được khung hình: {str(exc)[:200]}")
            if probe_info and not probe_info["has_audio"]:
                notes.append("File video không có luồng âm thanh: không phiên âm.")
            elif probe_info:
                out_json = source_dir / "transcript.json"
                log("Đang phiên âm lời nói bằng faster-whisper (chạy trên máy, có thể mất vài phút)...")
                try:
                    data = transcribe(file_path, out_json)
                except TranscribeUnavailable as exc:
                    data = None
                    notes.append(f"Chưa phiên âm: {exc}")
                except Exception as exc:
                    data = None
                    notes.append(f"Phiên âm thất bại: {type(exc).__name__}: {str(exc)[:300]}")
                if data:
                    segments = [{"start": s.get("start"), "end": s.get("end"), "text": (s.get("text") or "").strip()}
                                for s in data.get("segments") or []]
                    fake = [s for s in segments if is_hallucination(s["text"])]
                    if fake:
                        segments = [s for s in segments if s not in fake]
                        notes.append("Bỏ câu phiên âm nghi bịa (Whisper hay tự sinh trên đoạn chỉ có nhạc): "
                                     + " | ".join(s["text"] for s in fake)[:200])
                    if data.get("dropped_no_speech"):
                        notes.append(f"Bỏ {len(data['dropped_no_speech'])} đoạn Whisper đánh giá là không có lời nói.")
                    text = " ".join(s["text"] for s in segments).strip() if (fake or not data.get("text"))                         else data["text"].strip()
                    transcript = {"text": text, "segments": segments, "path": str(out_json) if out_json.is_file() else None,
                                  "model": data.get("model")}
                    if text:
                        lang = f", ngôn ngữ {data['language']}" if data.get("language") else ""
                        add("transcript", f"Lời nói trong video (phiên âm tự động, {data.get('model') or 'whisper'}{lang})",
                            text, transcript["path"])
                    else:
                        notes.append("Phiên âm xong nhưng không nhận ra lời nói nào (video có thể chỉ có nhạc/tiếng nền).")
                    log(f"Phiên âm xong: {len(text)} ký tự.")

    # 4) Yêu cầu của người dùng
    request = (job.get("transformation_request") or "").strip()
    if request:
        add("user_request", "Yêu cầu biến đổi của người dùng", request)

    uploaded = bool(file_path and file_path.is_file())
    evidence = {"at": now(), "source_kind": kind, "items": items, "has_content": False, "missing": missing,
                "keyframes": keyframes, "transcript": transcript, "probe": probe_info, "oembed": oembed,
                "visual": None, "notes": notes, "source_file_sig": file_sig, "inputs_sig": inputs_sig}
    if _needs_visual(evidence, file_path):
        _add_visual(evidence, file_path, source_dir, describe_frames or _default_describe, log)
    _assess(evidence, uploaded)
    _save(target, evidence)
    for line in evidence["missing"]:
        log(f"Thiếu: {line}")
    return evidence

