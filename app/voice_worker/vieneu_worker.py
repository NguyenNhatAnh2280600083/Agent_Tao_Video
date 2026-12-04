"""Chạy VieNeu-TTS trong môi trường Python riêng (.venv-voice), tách khỏi ứng dụng.

Gọi: python -I vieneu_worker.py <yêu_cầu.json> <kết_quả.json>
yêu cầu: {"op": "encode" | "synthesize" | "selftest", "sample": ..., "items": [{"text", "target"}], "max_chars": 256}
kết quả: {"ok": true, "version": ...} hoặc {"ok": false, "error": ...}
File này không import mã của ứng dụng.
"""
import json
import sys
import traceback


def build_engine():
    from vieneu import Vieneu
    # CPU + ONNX: không cần PyTorch, không tranh VRAM.
    return Vieneu(backend="onnx", device="cpu")


def version() -> str:
    from importlib.metadata import version as installed
    return installed("vieneu")


def selftest_sample(path: str) -> None:
    """Âm thanh tổng hợp ngắn, chỉ để nạp đủ mô hình (kể cả mô hình nhận giọng) khi cài đặt."""
    import numpy as np
    import soundfile as sf
    rate = 48000
    t = np.arange(rate * 4) / rate
    tone = sum(np.sin(2 * np.pi * f * t) / k for k, f in enumerate((140, 280, 420, 560), 1))
    sf.write(path, (0.2 * tone * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))).astype("float32"), rate)


def run(request: dict) -> dict:
    op = request["op"]
    tts = build_engine()
    if op == "selftest":
        selftest_sample(request["sample"])
    if op in ("encode", "selftest"):
        tts.encode_reference(request["sample"], denoise=False)
    if op in ("synthesize", "selftest"):
        import numpy as np
        for item in request["items"]:
            audio = tts.infer(item["text"], ref_audio=request["sample"], denoise=False,
                              max_chars=int(request.get("max_chars") or 256))
            if audio is None or len(audio) == 0:
                raise RuntimeError("VieNeu trả về âm thanh rỗng")
            tts.save(np.asarray(audio), item["target"])
    return {"ok": True, "version": version()}


def main() -> int:
    request_path, result_path = sys.argv[1], sys.argv[2]
    with open(request_path, encoding="utf-8") as fh:
        request = json.load(fh)
    try:
        result = run(request)
    except BaseException as exc:   # báo lại cho ứng dụng thay vì chỉ in ra màn hình
        traceback.print_exc()
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]}
    with open(result_path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
