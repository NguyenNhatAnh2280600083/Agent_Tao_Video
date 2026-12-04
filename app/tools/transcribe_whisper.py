"""Phiên âm một file video/âm thanh bằng faster-whisper (chạy CPU, offline).

Chạy như script độc lập bằng một Python có cài faster-whisper (không import gói `app`):
    python -I transcribe_whisper.py <input> <output.json> --model small --language auto
Ghi ra JSON UTF-8: {"model", "language", "text", "segments": [{"start", "end", "text"}]}.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phiên âm bằng faster-whisper")
    parser.add_argument("input")
    parser.add_argument("output")
    parser.add_argument("--model", default="small")
    parser.add_argument("--language", default="vi")
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--compute", default="int8")
    args = parser.parse_args(argv)

    from faster_whisper import WhisperModel

    language = None if args.language in ("", "auto") else args.language
    model = WhisperModel(args.model, device=args.device, compute_type=args.compute)
    segments_iter, info = model.transcribe(args.input, language=language, vad_filter=True,
                                           condition_on_previous_text=False)
    segments, dropped = [], []
    for seg in segments_iter:
        text = (seg.text or "").strip()
        if not text:
            continue
        item = {"start": round(float(seg.start), 2), "end": round(float(seg.end), 2), "text": text,
                "no_speech_prob": round(float(getattr(seg, "no_speech_prob", 0) or 0), 3),
                "avg_logprob": round(float(getattr(seg, "avg_logprob", 0) or 0), 3)}
        # Whisper hay "bịa" câu trên đoạn chỉ có nhạc: mô hình tự đánh giá không có lời + độ tin thấp → bỏ
        if item["no_speech_prob"] >= 0.8 or (item["no_speech_prob"] > 0.6 and item["avg_logprob"] < -0.7):
            dropped.append(item)
        else:
            segments.append(item)
    result = {
        "model": args.model,
        "language": getattr(info, "language", None) or language,
        "language_probability": round(float(getattr(info, "language_probability", 0) or 0), 3),
        "text": " ".join(s["text"] for s in segments).strip(),
        "segments": segments,
        "dropped_no_speech": dropped,
    }
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
