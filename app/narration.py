"""Đọc một đoạn văn bản bằng một hồ sơ giọng rồi kiểm tra file tạo ra.

- Ưu tiên đọc cả bài một lần; công cụ giới hạn độ dài thì chia tại ranh giới đoạn/câu, mọi phần dùng cùng hồ sơ.
- Không tăng tốc, không cắt bớt lời.
- Lỗi của công cụ (VoiceError) được ném nguyên ra ngoài: không thay bằng giọng khác.
- Kiểm tra là dấu hiệu tự động (đo âm thanh, máy nghe lại, so giọng), không thay cho việc người nghe duyệt.
"""
from __future__ import annotations

import os
import shutil
import wave
from pathlib import Path

from . import duration_plan, vi_text, voice_audio, voice_check
from .connectors import voice_base

RATE = 48000
JOIN_PAUSE = 0.25
MIN_MATCH_WARN, MIN_MATCH_FAIL = 0.9, 0.5
MIN_RATE, MAX_RATE = 1.0, 8.0      # âm tiết/giây trong đoạn có lời; ngoài khoảng này là đọc hỏng


def _write_wav(target: Path, samples) -> None:
    import numpy as np
    temp = target.with_name(target.stem + ".part.wav")
    with wave.open(str(temp), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes((np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes())
    os.replace(temp, target)


def _part_samples(part: Path, index: int, total: int):
    """Âm thanh của một phần công cụ vừa tạo; thiếu, rỗng hoặc gần như im lặng đều là lỗi."""
    import numpy as np
    if not part.is_file() or part.stat().st_size == 0:
        raise voice_base.VoiceError(f"Công cụ không tạo ra âm thanh cho phần {index}/{total}.")
    try:
        samples = voice_audio._decode(part, rate=RATE, mono=True)
    except voice_audio.SampleError as exc:
        raise voice_base.VoiceError(f"Âm thanh phần {index} không đọc được: {exc}") from exc
    if len(samples) < RATE // 5 or float(np.max(np.abs(samples))) < 0.005:
        raise voice_base.VoiceError(f"Công cụ trả về âm thanh rỗng ở phần {index}/{total}.")
    return samples


def _render(provider, voice: dict, scripts: list[tuple[str, Path]], work: Path) -> list[dict]:
    """Đọc nhiều đoạn văn bản (mỗi đoạn một file đích) bằng cùng một hồ sơ. Công cụ có synthesize_batch thì mọi
    phần của mọi đoạn được đọc trong một lần gọi. Văn bản không còn gì để đọc → lỗi."""
    import numpy as np
    info = provider.info()
    plans = []
    for text, target in scripts:
        spoken = vi_text.normalize(text)
        chunks = vi_text.split_chunks(spoken, info.get("max_chars"))
        if not chunks:
            raise voice_base.VoiceError("Không có lời nào để đọc.")
        plans.append((spoken, chunks, Path(target)))
    work.mkdir(parents=True, exist_ok=True)
    try:
        items = []
        for _, chunks, _target in plans:
            for chunk in chunks:
                items.append((chunk, work / f"part_{len(items) + 1:03d}.wav"))
        for _, part in items:
            part.unlink(missing_ok=True)
        batch = getattr(provider, "synthesize_batch", None)   # công cụ nạp mô hình lâu: đọc mọi đoạn một lần
        batched = (batch(voice=voice, items=items) or {}) if batch else None

        out, index = [], 0
        for spoken, chunks, target in plans:
            pieces, done, joins, costs, model, position = [], [], [], [], None, 0.0
            for chunk in chunks:
                part = items[index][1]
                index += 1
                if batched is None:
                    result = provider.synthesize(voice=voice, text=chunk, target=part) or {}
                else:
                    result = {"model": batched.get("model"),
                              "cost_text": batched.get("cost_text") if index == 1 else None}
                samples = _part_samples(part, index, len(items))
                if pieces:
                    joins.append(round(position, 2))
                    pieces.append(np.zeros(int(JOIN_PAUSE * RATE), dtype=np.float32))
                    position += JOIN_PAUSE
                pieces.append(samples)
                done.append({"text": chunk, "start": round(position, 3),
                             "end": round(position + len(samples) / RATE, 3)})
                position += len(samples) / RATE
                model = result.get("model") or model
                if result.get("cost_text"):
                    costs.append(result["cost_text"])
            target.parent.mkdir(parents=True, exist_ok=True)
            _write_wav(target, np.concatenate(pieces))
            out.append({"seconds": round(position, 3), "chunks": done, "joins": joins, "model": model, "cost": costs,
                        "spoken_text": spoken})
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def synthesize(provider, voice: dict, text: str, target: Path, *, work_dir: Path | None = None) -> dict:
    """Ghi lời đọc vào target (WAV một kênh 48 kHz).
    Trả {"seconds", "chunks": [{text, start, end}], "joins": [giây], "model", "cost": [..], "spoken_text"}."""
    target = Path(target)
    return _render(provider, voice, [(text, target)], work_dir or target.parent / f"_{target.stem}_parts")[0]


def synthesize_scenes(provider, voice: dict, texts: list[str], targets: list[Path]) -> list[dict | None]:
    """Đọc lời từng cảnh bằng cùng một hồ sơ, mỗi cảnh một file. Cảnh không có lời → None (không tạo file)."""
    wanted = [(i, text, Path(target)) for i, (text, target) in enumerate(zip(texts, targets))
              if duration_plan.syllables(vi_text.normalize(text or ""))]
    if not wanted:
        raise voice_base.VoiceError("Kịch bản không có lời nào để đọc.")
    made = _render(provider, voice, [(text, target) for _, text, target in wanted],
                   wanted[0][2].parent / "_parts")
    out: list[dict | None] = [None] * len(texts)
    for (i, _, target), result in zip(wanted, made):
        out[i] = {**result, "file": str(target)}
    return out


def check(audio: Path, text: str, *, vad_model: Path | None = None, embedder=None, sample: Path | None = None,
          transcribe=None, threshold: float = voice_check.DEFAULT_THRESHOLD) -> dict:
    """Kiểm tra lời đọc. Trả {"checks": [...], "blocking": [lý do], "match", "transcript", "similarity", "seconds"}."""
    checks, blocking = [], []
    report = voice_audio.analyze(audio, vad_model=vad_model, embedder=None)
    metrics = report["metrics"]
    speech = metrics["speech_seconds"]
    syllables = duration_plan.syllables(vi_text.normalize(text))

    def add(check_id, label, status, detail):
        checks.append({"id": check_id, "label": label, "status": status, "detail": detail})

    if speech <= 0:
        add("pace", "Nhịp đọc", "fail", "Không nhận thấy lời nói trong file.")
        blocking.append("File tạo ra không có lời nói.")
    else:
        pace = syllables / speech
        bad = syllables >= 6 and not MIN_RATE <= pace <= MAX_RATE
        add("pace", "Nhịp đọc", "fail" if bad else "ok",
            f"{pace:.1f} âm tiết/giây, tổng {metrics['seconds']:.1f} giây")
        if bad:
            blocking.append(f"Nhịp đọc bất thường ({pace:.1f} âm tiết/giây): có thể thiếu hoặc lặp lời.")
    clip = next(c for c in report["checks"] if c["id"] == "clipping")
    add("clipping", clip["label"], "warn" if clip["status"] != "ok" else "ok", clip["detail"])
    if metrics["longest_pause"] > 2.0:
        add("pause", "Khoảng lặng", "warn", f"Có chỗ ngừng {metrics['longest_pause']:.1f} giây.")

    match, transcript = None, None
    if transcribe is None:
        add("words", "Thiếu/lặp từ", "unknown", "Chưa kiểm tra bằng máy nghe.")
    else:
        try:
            heard = transcribe(audio)
        except Exception as exc:   # công cụ nghe là phần phụ: lỗi thì ghi "chưa kiểm tra"
            heard = None
            add("words", "Thiếu/lặp từ", "unknown", f"Chưa kiểm tra được: {str(exc)[:160]}")
        if heard is not None:
            transcript = heard
            diff = vi_text.compare(text, heard)
            match = diff["match"]
            detail = f"Máy nghe khớp {match * 100:.0f}% số từ"
            if diff["missing"]:
                detail += "; có thể thiếu: " + ", ".join(diff["missing"][:6])
            if diff["extra"]:
                detail += "; có thể thừa/lặp: " + ", ".join(diff["extra"][:6])
            if diff["changed"]:
                detail += "; nghe khác: " + ", ".join(f"{c['expected']} → {c['heard']}" for c in diff["changed"][:5])
            looping = diff["expected_words"] >= 5 and diff["heard_words"] > 1.6 * diff["expected_words"]
            if match < MIN_MATCH_FAIL or looping:
                add("words", "Thiếu/lặp từ", "fail", detail)
                blocking.append("Lời đọc khác xa văn bản (thiếu hoặc lặp nhiều).")
            else:
                add("words", "Thiếu/lặp từ", "ok" if match >= MIN_MATCH_WARN and not diff["missing"] else "warn",
                    detail + ". Máy nghe cũng có thể nghe sai: hãy nghe lại chỗ được nêu.")

    similarity = None
    if embedder is None or sample is None:
        add("voice", "Giống giọng mẫu", "unknown", "Chưa so: chưa cài mô hình nhận diện giọng.")
    else:
        a, b = embedder.embed_file(sample), embedder.embed_file(audio)
        if a["embedding"] is None or b["embedding"] is None:
            add("voice", "Giống giọng mẫu", "unknown", "Chưa so được: đoạn có lời quá ngắn.")
        else:
            similarity = round(voice_check.cosine(a["embedding"], b["embedding"]), 3)
            add("voice", "Giống giọng mẫu", "ok" if similarity >= threshold else "warn",
                f"Điểm so giọng {similarity} (ngưỡng {threshold}). Chỉ là chỉ số tham khảo, "
                "không khẳng định giống tuyệt đối.")
    return {"checks": checks, "blocking": blocking, "match": match, "transcript": transcript,
            "similarity": similarity, "seconds": metrics["seconds"]}
