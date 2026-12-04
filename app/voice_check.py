"""Kiểm tra các clip có cùng một giọng đọc hay không (nhận diện người nói).

Flow tạo tiếng riêng cho từng clip theo prompt, nên cùng yêu cầu "giọng nữ miền Bắc" vẫn có thể ra các giọng khác
nhau giữa các cảnh. Module này lấy "vân giọng" (speaker embedding) của từng clip rồi so với nhau:

1. FFmpeg tách tiếng của clip -> 16 kHz mono.
2. Silero VAD giữ lại đoạn có người nói (bỏ tiếng dao thớt, tiếng bếp...). Không có file VAD thì dùng ngưỡng năng
   lượng (kém chính xác hơn).
3. CAM++ (3D-Speaker, huấn luyện trên tiếng Trung + tiếng Anh, chạy CPU qua ONNX) cho ra vector 192 chiều.
4. So cosine giữa các clip, gom thành nhóm cùng giọng. Nhóm đông nhất là "giọng chủ đạo" (hoà thì nhóm có cảnh
   đầu tiên); clip nằm ngoài nhóm đó bị đánh dấu "khác giọng".

Chỉ cảnh báo, không tự tạo lại clip (tạo lại tốn credit). Mô hình tải một lần bằng `voice-model-install`;
chưa có mô hình thì bước này bỏ qua và nói rõ lý do, không làm hỏng việc dựng video.
"""
from __future__ import annotations

import hashlib
import subprocess
import shutil
import urllib.request
from pathlib import Path

MODEL_NAME = "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/" + MODEL_NAME)
MODEL_BYTES = 28281165
VAD_NAME = "silero_vad.onnx"
VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/" + VAD_NAME
VAD_BYTES = 643854

SAMPLE_RATE = 16000
MIN_SPEECH_SECONDS = 1.5     # ít hơn: vân giọng không đáng tin -> không kết luận
MAX_SPEECH_SECONDS = 20.0    # đủ để nhận giọng, tránh tính quá lâu
# Ngưỡng cosine "cùng người nói" cho CAM++. Hiệu chỉnh bằng `voice-compare` trên clip thật; chỉnh bằng tham số.
DEFAULT_THRESHOLD = 0.55


class VoiceUnavailable(Exception):
    """Chưa có thư viện hoặc file mô hình để nhận diện giọng."""


# ---------------------------------------------------------------------------
# Mô hình
# ---------------------------------------------------------------------------

def model_dir(cfg) -> Path:
    return Path(cfg.data_dir) / "models" / "speaker"


def model_path(cfg) -> Path:
    return model_dir(cfg) / MODEL_NAME


def vad_path(cfg) -> Path:
    return model_dir(cfg) / VAD_NAME


def status(cfg) -> dict:
    """Trạng thái cho `doctor` và giao diện."""
    try:
        import sherpa_onnx  # noqa: F401
        import numpy  # noqa: F401
        lib = True
    except ImportError:
        lib = False
    return {"library": lib, "model": model_path(cfg).is_file(), "vad": vad_path(cfg).is_file(),
            "model_file": str(model_path(cfg)), "ready": lib and model_path(cfg).is_file()}


def _download(url: str, target: Path, expected_bytes: int, log=print) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    log(f"Đang tải {target.name} (~{expected_bytes / 1e6:.1f} MB) từ {url}")
    with urllib.request.urlopen(url, timeout=60) as resp, open(part, "wb") as out:
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            digest.update(chunk)
            out.write(chunk)
    if part.stat().st_size != expected_bytes:
        size = part.stat().st_size
        part.unlink()
        raise VoiceUnavailable(f"{target.name}: tải về {size} byte, đúng ra là {expected_bytes}. Đã bỏ file hỏng.")
    part.replace(target)
    return digest.hexdigest()


def install_models(cfg, log=print) -> dict:
    """Tải mô hình nhận diện giọng + VAD (chỉ khi người dùng chủ động gọi). Trả sha256 để đối chiếu."""
    out = {}
    for url, target, size in ((MODEL_URL, model_path(cfg), MODEL_BYTES), (VAD_URL, vad_path(cfg), VAD_BYTES)):
        if target.is_file() and target.stat().st_size == size:
            log(f"{target.name}: đã có.")
            out[target.name] = "đã có"
            continue
        out[target.name] = _download(url, target, size, log)
    return out


# ---------------------------------------------------------------------------
# Âm thanh
# ---------------------------------------------------------------------------

def load_audio(path: Path):
    """Tiếng của file (video hoặc audio) -> numpy float32 mono 16 kHz. Không có tiếng -> mảng rỗng."""
    import numpy as np
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise VoiceUnavailable("Không tìm thấy ffmpeg trong PATH.")
    result = subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-i", str(path), "-vn", "-ac", "1",
                             "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"], capture_output=True, timeout=300)
    if result.returncode != 0 and not result.stdout:
        msg = result.stderr.decode("utf-8", "replace").strip()[:200]
        if "does not contain any stream" in msg or "Output file" in msg:
            return np.zeros(0, dtype=np.float32)
        raise RuntimeError(f"ffmpeg không đọc được tiếng của {Path(path).name}: {msg}")
    return np.frombuffer(result.stdout, dtype=np.float32).copy()


def _energy_speech(samples):
    """Dự phòng khi không có Silero VAD: giữ khung 30 ms to hơn 15% mức to nhất (thô, lẫn tiếng ồn lớn)."""
    import numpy as np
    frame = int(0.03 * SAMPLE_RATE)
    n = len(samples) // frame
    if n == 0:
        return samples[:0]
    frames = samples[:n * frame].reshape(n, frame)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    if rms.max() < 1e-3:
        return samples[:0]
    keep = rms >= max(1e-3, 0.15 * np.percentile(rms, 95))
    return frames[keep].reshape(-1)


def speech_only(samples, vad_model: Path | None):
    import numpy as np
    if len(samples) == 0:
        return samples
    if not vad_model or not Path(vad_model).is_file():
        return _energy_speech(samples)
    parts = [samples[a:b] for a, b in speech_spans(samples, vad_model)]
    return np.concatenate(parts) if parts else samples[:0]


def speech_spans(samples, vad_model: Path | None) -> list[tuple[int, int]]:
    """Các đoạn có người nói, tính bằng chỉ số mẫu 16 kHz [(bắt đầu, kết thúc), ...]. Dùng để cắt cùng đoạn đó
    ở tần số khác (lấy mẫu giọng chuẩn cho bước đổi giọng)."""
    import numpy as np
    if len(samples) == 0:
        return []
    if not vad_model or not Path(vad_model).is_file():
        frame = int(0.03 * SAMPLE_RATE)
        n = len(samples) // frame
        if n == 0:
            return []
        rms = np.sqrt((samples[:n * frame].reshape(n, frame) ** 2).mean(axis=1))
        if rms.max() < 1e-3:
            return []
        keep = rms >= max(1e-3, 0.15 * np.percentile(rms, 95))
        spans, start = [], None
        for i, k in enumerate(list(keep) + [False]):
            if k and start is None:
                start = i
            elif not k and start is not None:
                spans.append((start * frame, i * frame))
                start = None
        return spans
    import sherpa_onnx
    cfg = sherpa_onnx.VadModelConfig()
    cfg.silero_vad.model = str(vad_model)
    cfg.silero_vad.min_silence_duration = 0.25
    cfg.silero_vad.min_speech_duration = 0.25
    cfg.sample_rate = SAMPLE_RATE
    vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)
    window = cfg.silero_vad.window_size
    for i in range(0, len(samples) - window + 1, window):
        vad.accept_waveform(samples[i:i + window])
    vad.flush()
    spans = []
    while not vad.empty():
        seg = vad.front
        spans.append((int(seg.start), int(seg.start) + len(seg.samples)))
        vad.pop()
    return spans


# ---------------------------------------------------------------------------
# Vân giọng
# ---------------------------------------------------------------------------

class VoiceEmbedder:
    def __init__(self, model: Path, vad_model: Path | None = None, threads: int = 2):
        try:
            import sherpa_onnx
            import numpy  # noqa: F401
        except ImportError as exc:
            raise VoiceUnavailable("Chưa cài sherpa-onnx/numpy (pip install -r requirements.txt).") from exc
        if not Path(model).is_file():
            raise VoiceUnavailable("Chưa có mô hình nhận diện giọng. Chạy: .\\chay.ps1 voice-model-install")
        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(model), num_threads=threads)
        if not config.validate():
            raise VoiceUnavailable(f"Mô hình giọng không nạp được: {model}")
        self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        self.vad_model = Path(vad_model) if vad_model and Path(vad_model).is_file() else None

    def embed_samples(self, samples):
        import numpy as np
        stream = self._extractor.create_stream()
        stream.accept_waveform(sample_rate=SAMPLE_RATE, waveform=samples)
        stream.input_finished()
        vec = np.asarray(self._extractor.compute(stream), dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 0 else vec

    def embed_file(self, path: Path) -> dict:
        """-> {"speech_seconds", "embedding" | None, "reason" | None}"""
        samples = load_audio(path)
        if len(samples) == 0:
            return {"speech_seconds": 0.0, "embedding": None, "reason": "no_audio"}
        speech = speech_only(samples, self.vad_model)
        seconds = len(speech) / SAMPLE_RATE
        if seconds < MIN_SPEECH_SECONDS:
            return {"speech_seconds": round(seconds, 2), "embedding": None,
                    "reason": "no_speech" if seconds < 0.3 else "too_short"}
        speech = speech[:int(MAX_SPEECH_SECONDS * SAMPLE_RATE)]
        return {"speech_seconds": round(seconds, 2), "embedding": self.embed_samples(speech), "reason": None}


# ---------------------------------------------------------------------------
# So sánh
# ---------------------------------------------------------------------------

def cosine(a, b) -> float:
    import numpy as np
    return float(np.dot(a, b) / ((np.linalg.norm(a) * np.linalg.norm(b)) or 1.0))


def _centroid(vectors):
    import numpy as np
    c = np.mean(vectors, axis=0)
    n = float(np.linalg.norm(c))
    return c / n if n > 0 else c


def cluster(embeddings: dict, threshold: float) -> list[list[str]]:
    """Gom các clip cùng giọng (liên kết trung bình, dừng khi không cặp nhóm nào đạt ngưỡng).
    Trả các nhóm, nhóm đông nhất trước; hoà thì nhóm chứa clip đứng trước trong danh sách."""
    order = list(embeddings)
    groups = [[sid] for sid in order]
    while len(groups) > 1:
        best, pair = threshold, None
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                sims = [cosine(embeddings[a], embeddings[b]) for a in groups[i] for b in groups[j]]
                avg = sum(sims) / len(sims)
                if avg >= best:
                    best, pair = avg, (i, j)
        if pair is None:
            break
        i, j = pair
        groups[i] = groups[i] + groups[j]
        del groups[j]
    for g in groups:
        g.sort(key=order.index)
    groups.sort(key=lambda g: (-len(g), order.index(g[0])))
    return groups


def compare(items: dict, threshold: float = DEFAULT_THRESHOLD) -> dict:
    """items: {scene_id: {"speech_seconds", "embedding" | None, "reason" | None}} (đúng thứ tự cảnh).

    Trả báo cáo: từng clip "same"/"different"/"no_speech"/"too_short"/"no_audio" kèm điểm cosine với giọng chủ đạo.
    """
    embeddings = {sid: it["embedding"] for sid, it in items.items() if it.get("embedding") is not None}
    groups = cluster(embeddings, threshold) if embeddings else []
    dominant = groups[0] if groups else []
    clips = []
    for sid, it in items.items():
        rec = {"scene_id": sid, "speech_seconds": it.get("speech_seconds"), "score": None}
        if it.get("embedding") is None:
            rec["status"] = it.get("reason") or "no_speech"
        else:
            # cùng thước đo với việc gom nhóm: cosine trung bình với các clip còn lại của giọng chủ đạo
            others = [embeddings[s] for s in dominant if s != sid]
            if others:
                rec["score"] = round(sum(cosine(it["embedding"], o) for o in others) / len(others), 3)
            rec["status"] = "same" if sid in dominant else "different"
        clips.append(rec)
    judged = len(embeddings)
    different = [c["scene_id"] for c in clips if c["status"] == "different"]
    if judged < 2:
        message = "Chưa đủ clip có lời để so giọng."
        verdict = "not_enough"
    elif not different:
        message = f"Cả {judged} clip có lời đều cùng một giọng."
        verdict = "consistent"
    else:
        message = (f"{len(different)}/{judged} clip khác giọng chủ đạo: {', '.join(different)}. "
                   "Tạo lại riêng các cảnh đó rồi dựng lại.")
        if len(groups) > 1 and len(groups[0]) == len(groups[1]):
            message = (f"Có {len(groups)} nhóm giọng, nhóm đầu và nhóm hai ngang nhau ({len(groups[0])} clip) nên lấy "
                       f"nhóm chứa cảnh đầu tiên làm chuẩn ({', '.join(dominant)}). Clip lệch: {', '.join(different)}. "
                       "Nghe lại rồi chọn nhóm cần giữ, tạo lại các cảnh còn lại.")
        verdict = "mixed"
    return {"verdict": verdict, "message": message, "threshold": threshold,
            "dominant": dominant, "different": different, "groups": groups, "clips": clips}


def check_files(files: dict, cfg, threshold: float = DEFAULT_THRESHOLD, embedder: VoiceEmbedder | None = None) -> dict:
    """files: {scene_id: đường dẫn clip}. Ném VoiceUnavailable nếu chưa có thư viện/mô hình."""
    embedder = embedder or VoiceEmbedder(model_path(cfg), vad_path(cfg))
    items = {}
    for sid, path in files.items():
        try:
            items[sid] = embedder.embed_file(Path(path))
        except VoiceUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - một clip hỏng không làm hỏng cả lượt so
            items[sid] = {"speech_seconds": 0.0, "embedding": None, "reason": "error", "error": str(exc)[:200]}
    report = compare(items, threshold)
    for rec in report["clips"]:
        rec["file"] = str(files[rec["scene_id"]])
        if items[rec["scene_id"]].get("error"):
            rec["error"] = items[rec["scene_id"]]["error"]
    report["model"] = MODEL_NAME
    report["vad"] = "silero" if embedder.vad_model else "energy"
    return report
