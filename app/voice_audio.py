"""Kiểm tra bản thu mẫu giọng và tạo bản xử lý nhẹ. File gốc không bao giờ bị sửa.

Chỉ báo điều đã đo được:
- định dạng, thời lượng (ffprobe); clipping, âm lượng (đọc mẫu âm thanh);
- khoảng lặng và mức tiếng nền trong chỗ nghỉ (Silero VAD, thiếu mô hình thì ngưỡng năng lượng);
- nghi nhiều người nói (mô hình nhận diện giọng của voice_check, thiếu mô hình thì ghi "chưa kiểm tra").
Ứng dụng KHÔNG có công cụ nhận diện nhạc và không bao giờ kết luận bản thu "sạch tạp âm".

Bản xử lý chỉ: gộp về một kênh, bỏ khoảng lặng đầu/cuối, chỉnh âm lượng bằng một hệ số cố định.
Không lọc nhiễu, không nén, không đổi cao độ — những thứ đó dễ làm mất đặc điểm giọng.
"""
from __future__ import annotations

import math
import os
import shutil
import subprocess
from pathlib import Path

from . import media, voice_check

SAMPLE_SUFFIXES = {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".webm"}
MAX_SAMPLE_BYTES = 50 * 1024 * 1024
MIN_SECONDS = 3.0               # ngắn hơn thì không đủ để tạo giọng với bất kỳ công cụ nào
MAX_SECONDS = 600.0
CLIP_LEVEL = 0.999              # biên độ coi là chạm đỉnh
CLIP_WARN, CLIP_FAIL = 0.0005, 0.01   # tỉ lệ mẫu chạm đỉnh
QUIET_DBFS, LOUD_DBFS = -32.0, -9.0   # âm lượng trung bình của đoạn có lời
MIN_SNR_DB = 20.0
SPEAKER_WINDOW = 3.0
SPEAKER_THRESHOLD = 0.45        # thấp hơn ngưỡng so clip vì cửa sổ ngắn dao động nhiều hơn; chỉ để "nghi"
TARGET_PEAK_DB = -3.0
EDGE_PAD = 0.2


class SampleError(ValueError):
    """Bản thu không dùng được (sai định dạng, quá lớn, không đọc được)."""


def _db(value: float) -> float:
    return round(20 * math.log10(value), 1) if value > 1e-6 else -120.0


def _rms(samples) -> float:
    import numpy as np
    return float(np.sqrt(np.mean(np.square(samples, dtype=np.float64)))) if len(samples) else 0.0


def _decode(path: Path, *, rate: int | None = None, mono: bool = False):
    import numpy as np
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SampleError("Không tìm thấy ffmpeg trong PATH.")
    args = [ffmpeg, "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0"]
    if mono:
        args += ["-ac", "1"]
    if rate:
        args += ["-ar", str(rate)]
    result = subprocess.run(args + ["-f", "f32le", "-"], capture_output=True, timeout=300)
    if result.returncode != 0:
        raise SampleError("Không đọc được tiếng trong file: " + result.stderr.decode("utf-8", "replace").strip()[:200])
    return np.frombuffer(result.stdout, dtype=np.float32).copy()


def describe(path: Path) -> dict:
    """Thông số file âm thanh theo ffprobe. File không có đường tiếng → SampleError."""
    try:
        data = media.probe(path)
    except media.MediaToolError as exc:
        raise SampleError(f"File không phải âm thanh đọc được: {exc}") from exc
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not audio:
        raise SampleError("File không có đường tiếng.")
    return {"format": (data.get("format") or {}).get("format_name"), "codec": audio.get("codec_name"),
            "sample_rate": int(audio.get("sample_rate") or 0), "channels": int(audio.get("channels") or 0)}


def _check(check_id: str, label: str, status: str, detail: str) -> dict:
    return {"id": check_id, "label": label, "status": status, "detail": detail}


def _speaker_check(speech, embedder) -> dict:
    label = "Nhiều người nói"
    if embedder is None:
        return _check("speakers", label, "unknown", "Chưa kiểm tra: chưa cài mô hình nhận diện giọng.")
    size = int(SPEAKER_WINDOW * voice_check.SAMPLE_RATE)
    count = len(speech) // size
    if count < 3:
        return _check("speakers", label, "unknown", "Chưa kiểm tra được: cần ít nhất khoảng 9 giây có lời.")
    vectors = [embedder.embed_samples(speech[i * size:(i + 1) * size]) for i in range(min(count, 40))]
    groups = voice_check.cluster({str(i): v for i, v in enumerate(vectors)}, SPEAKER_THRESHOLD)
    outside = len(vectors) - len(groups[0])
    if outside >= 2 or (outside and outside / len(vectors) >= 0.25):
        return _check("speakers", label, "warn", f"Nghi có hơn một người nói (hoặc giọng đổi nhiều): {outside}/"
                      f"{len(vectors)} đoạn khác giọng chính. Nghe lại bản thu.")
    return _check("speakers", label, "ok", "Không phát hiện giọng thứ hai (kiểm tra tự động, vẫn có thể sót).")


def analyze(path: Path, *, vad_model: Path | None = None, embedder=None) -> dict:
    """Đo bản thu. Trả {"info", "metrics", "checks", "usable", "trim"}; không sửa file."""
    path = Path(path)
    info = describe(path)
    channels = max(1, info["channels"])
    raw = _decode(path)
    if len(raw) == 0:
        raise SampleError("File không có dữ liệu âm thanh.")
    seconds = len(raw) / channels / (info["sample_rate"] or 1)
    import numpy as np
    peak = float(np.max(np.abs(raw)))
    clipped = float(np.mean(np.abs(raw) >= CLIP_LEVEL))
    mono = _decode(path, rate=voice_check.SAMPLE_RATE, mono=True)
    rate = voice_check.SAMPLE_RATE
    vad = vad_model if vad_model and Path(vad_model).is_file() else None
    spans = voice_check.speech_spans(mono, vad)
    speech = np.concatenate([mono[a:b] for a, b in spans]) if spans else mono[:0]
    speech_seconds = len(speech) / rate
    mask = np.ones(len(mono), dtype=bool)
    for a, b in spans:   # bỏ thêm 100 ms quanh lời để đuôi âm không bị tính là tiếng nền
        mask[max(0, a - rate // 10):min(len(mono), b + rate // 10)] = False
    noise = mono[mask]
    speech_db = _db(_rms(speech))
    noise_db = _db(_rms(noise)) if len(noise) >= rate // 2 else None
    lead = spans[0][0] / rate if spans else seconds
    tail = max(0.0, (len(mono) - spans[-1][1]) / rate) if spans else seconds
    gaps = [(b[0] - a[1]) / rate for a, b in zip(spans, spans[1:])]
    longest = max(gaps, default=0.0)

    checks = [_check("format", "Định dạng", "ok",
                     f"{info['codec']} · {info['sample_rate']} Hz · {channels} kênh")]
    if info["sample_rate"] < 16000:
        checks[0] = _check("format", "Định dạng", "warn",
                           f"Tần số lấy mẫu thấp ({info['sample_rate']} Hz): giọng tạo ra sẽ đục.")
    if seconds < MIN_SECONDS:
        checks.append(_check("duration", "Thời lượng", "fail", f"{seconds:.1f} giây, quá ngắn (cần ít nhất "
                             f"{MIN_SECONDS:g} giây)."))
    elif seconds > MAX_SECONDS:
        checks.append(_check("duration", "Thời lượng", "fail", f"{seconds:.0f} giây, quá dài (tối đa 10 phút)."))
    else:
        checks.append(_check("duration", "Thời lượng", "ok", f"{seconds:.1f} giây"))
    if speech_seconds < MIN_SECONDS:
        checks.append(_check("speech", "Có lời nói", "fail", f"Chỉ nhận thấy {speech_seconds:.1f} giây có lời."))
    else:
        checks.append(_check("speech", "Có lời nói", "ok", f"{speech_seconds:.1f} giây có lời"))
    level = "fail" if clipped >= CLIP_FAIL else "warn" if clipped >= CLIP_WARN else "ok"
    checks.append(_check("clipping", "Clipping (vỡ tiếng)", level,
                         f"{clipped * 100:.2f}% mẫu chạm đỉnh" + ("" if level == "ok" else " — nên thu lại, xa mic hơn")))
    if speech_seconds:
        if speech_db < QUIET_DBFS:
            checks.append(_check("loudness", "Âm lượng", "warn", f"Nhỏ ({speech_db} dBFS). Nên thu gần mic hơn."))
        elif speech_db > LOUD_DBFS:
            checks.append(_check("loudness", "Âm lượng", "warn", f"Rất to ({speech_db} dBFS), dễ vỡ tiếng."))
        else:
            checks.append(_check("loudness", "Âm lượng", "ok", f"{speech_db} dBFS"))
    silent = max(0.0, seconds - speech_seconds)
    quiet_detail = f"đầu {lead:.1f}s, cuối {tail:.1f}s, nghỉ dài nhất {longest:.1f}s, tổng {silent:.1f}s không lời"
    long_silence = lead > 2 or tail > 2 or longest > 3 or (seconds and silent / seconds > 0.4)
    checks.append(_check("silence", "Khoảng lặng", "warn" if long_silence else "ok", quiet_detail))
    snr = None
    if noise_db is None or not speech_seconds:
        checks.append(_check("noise", "Tiếng nền", "unknown",
                             "Chưa kiểm tra được: bản thu không có đủ chỗ nghỉ để đo."))
    else:
        snr = round(speech_db - noise_db, 1)
        if snr < MIN_SNR_DB:
            checks.append(_check("noise", "Tiếng nền", "warn", f"Chỗ nghỉ vẫn có tiếng đáng kể (lời hơn nền {snr} dB):"
                                 " nghi có tạp âm, tiếng vang hoặc nhạc. Nghe lại bản thu."))
        else:
            checks.append(_check("noise", "Tiếng nền", "ok", f"Chỗ nghỉ yên (lời hơn nền {snr} dB). Chưa kiểm tra "
                                 "tạp âm lẫn trong lúc đang nói."))
    checks.append(_speaker_check(speech, embedder))
    checks.append(_check("music", "Nhạc nền", "unknown",
                         "Chưa kiểm tra: ứng dụng không có công cụ nhận diện nhạc. Hãy tự nghe lại."))
    start = max(0.0, lead - EDGE_PAD) if spans else 0.0
    end = min(seconds, seconds - tail + EDGE_PAD) if spans else seconds
    return {"info": info,
            "metrics": {"seconds": round(seconds, 2), "speech_seconds": round(speech_seconds, 2),
                        "peak_dbfs": _db(peak), "speech_dbfs": speech_db if speech_seconds else None,
                        "noise_dbfs": noise_db, "snr_db": snr, "clipped_ratio": round(clipped, 5),
                        "lead_silence": round(lead, 2), "tail_silence": round(tail, 2),
                        "longest_pause": round(longest, 2)},
            "checks": checks, "usable": not any(c["status"] == "fail" for c in checks),
            "vad": "silero" if vad else "energy",
            "trim": {"start": round(start, 3), "end": round(end, 3)}}


def make_processed(source: Path, target: Path, report: dict) -> dict:
    """Bản xử lý nhẹ (WAV một kênh): cắt lặng đầu/cuối + một hệ số âm lượng để đỉnh về khoảng -3 dBFS."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SampleError("Không tìm thấy ffmpeg trong PATH.")
    trim, peak_db = report["trim"], report["metrics"]["peak_dbfs"]
    gain = round(min(24.0, TARGET_PEAK_DB - peak_db), 1) if peak_db > -90 else 0.0
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.stem + ".part.wav")
    filters = f"atrim=start={trim['start']}:end={trim['end']},asetpts=PTS-STARTPTS,volume={gain}dB"
    result = subprocess.run([ffmpeg, "-y", "-v", "error", "-nostdin", "-i", str(source), "-map", "0:a:0", "-ac", "1",
                             "-af", filters, "-c:a", "pcm_s16le", str(temp)], capture_output=True, timeout=300)
    if result.returncode != 0:
        temp.unlink(missing_ok=True)
        raise SampleError("Không tạo được bản xử lý: " + result.stderr.decode("utf-8", "replace").strip()[:200])
    os.replace(temp, target)
    return {"trim": trim, "gain_db": gain,
            "steps": ["gộp một kênh", "bỏ lặng đầu/cuối", f"chỉnh âm lượng {gain:+.1f} dB"]}
