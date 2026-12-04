"""Chạy VoxCPM2 trong môi trường riêng .venv-voxcpm. Không import mã của ứng dụng.

Cách gọi: python voxcpm_worker.py <yêu_cầu.json> <kết_quả.json>
op: "synthesize" (đọc các đoạn bằng giọng của file mẫu) | "selftest" (đọc một câu, rồi nhân bản chính câu đó).
Chỉ dùng card NVIDIA: thiếu card hoặc thiếu bộ nhớ thì báo lỗi, không tự chuyển sang CPU.
Không tải bộ lọc nhiễu (load_denoiser=False) và chỉ nạp mô hình từ thư mục trên máy.
"""
import json
import sys
import time
from importlib import metadata
from pathlib import Path


def trim_reference(sample: str, limit: float, folder: Path) -> str:
    """Mẫu dài hơn `limit` giây: cắt ở chỗ nghỉ dài nhất trong khoảng 9 s..limit (không có thì cắt đúng limit).
    Mẫu dài làm VoxCPM2 tốn bộ nhớ card và chậm hơn nhiều; file gốc không bị sửa."""
    import numpy as np
    import soundfile

    audio, rate = soundfile.read(sample, dtype="float32", always_2d=True)
    audio = audio.mean(axis=1)
    if len(audio) <= limit * rate:
        return sample
    hop = int(rate * 0.02)
    rms = np.sqrt(np.mean(audio[: len(audio) // hop * hop].reshape(-1, hop) ** 2, axis=1))
    quiet = rms < max(float(np.percentile(rms, 15)), 1e-4)
    best, start = None, None
    for i, q in enumerate(list(quiet) + [False]):
        if q and start is None:
            start = i
        elif not q and start is not None:
            middle, length = (start + i) / 2 * 0.02, (i - start) * 0.02
            if length >= 0.2 and 9 <= middle <= limit and (best is None or length > best[1]):
                best = (middle, length)
            start = None
    cut = best[0] if best else limit
    target = folder / "reference.wav"
    soundfile.write(str(target), audio[: int(cut * rate)], rate)
    return str(target)


def run(request: dict) -> dict:
    import soundfile
    import torch
    from voxcpm import VoxCPM

    if not torch.cuda.is_available():
        raise RuntimeError("Không dùng được card NVIDIA (CUDA).")
    model_dir = Path(request["model_dir"])
    if not (model_dir / "model.safetensors").is_file():
        raise RuntimeError("Thiếu file mô hình VoxCPM2. Chạy lại setup_voxcpm.ps1.")
    started = time.time()
    model = VoxCPM.from_pretrained(str(model_dir), load_denoiser=False, optimize=False, device="cuda")
    rate = model.tts_model.sample_rate
    load_seconds = time.time() - started
    torch.cuda.reset_peak_memory_stats()

    options = {"cfg_value": float(request.get("cfg_value", 2.0)),
               "inference_timesteps": int(request.get("timesteps", 10))}
    items = list(request["items"])
    reference = request.get("sample")
    transcript = request.get("transcript")
    if request["op"] == "selftest":
        reference, transcript = None, None
        items = [items[0], {"text": items[0]["text"], "target": items[0]["target"] + ".clone.wav"}]
    reference_seconds = None
    if reference and request.get("reference_seconds"):
        reference = trim_reference(reference, float(request["reference_seconds"]), Path(request["work_dir"]))
        reference_seconds = round(soundfile.info(reference).duration, 2)
        transcript = None  # lời chép là của cả file mẫu, không còn khớp đoạn đã cắt

    made = []
    for index, item in enumerate(items):
        call = {"text": item["text"], **options}
        if request.get("seed") is not None:   # bản 2.0.3 không có tham số seed: đặt trực tiếp cho torch
            torch.manual_seed(int(request["seed"]))
        if reference:
            call["reference_wav_path"] = reference
            if transcript:  # chế độ có chép lời: lời phải đúng với chính file mẫu
                call["prompt_wav_path"] = reference
                call["prompt_text"] = transcript
        started = time.time()
        audio = model.generate(**call)
        soundfile.write(item["target"], audio, rate)
        made.append({"seconds": round(len(audio) / rate, 2), "took": round(time.time() - started, 1)})
        if request["op"] == "selftest" and index == 0:
            reference = item["target"]
    if request["op"] == "selftest":
        Path(items[1]["target"]).unlink()

    return {"ok": True, "version": metadata.version("voxcpm"), "torch": torch.__version__,
            "sample_rate": rate, "load_seconds": round(load_seconds, 1), "items": made,
            "reference_seconds": reference_seconds,
            "gpu": torch.cuda.get_device_name(0),
            "peak_vram_mb": round(torch.cuda.max_memory_reserved() / 1024 ** 2)}


def main() -> int:
    ask, answer = Path(sys.argv[1]), Path(sys.argv[2])
    try:
        result = run(json.loads(ask.read_text(encoding="utf-8")))
    except Exception as exc:  # noqa: BLE001 - mọi lỗi phải trả về ứng dụng
        import traceback
        traceback.print_exc()
        message = f"{type(exc).__name__}: {exc}"
        if "out of memory" in str(exc).lower():
            message = "Card đồ họa không đủ bộ nhớ cho VoxCPM2. Đóng bớt ứng dụng đang dùng card rồi thử lại."
        result = {"ok": False, "error": message[:500]}
    answer.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
