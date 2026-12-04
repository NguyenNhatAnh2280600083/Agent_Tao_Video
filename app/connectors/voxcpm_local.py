"""Kết nối VoxCPM2 chạy trên card NVIDIA của máy, trong môi trường riêng .venv-voxcpm.

Chỉ coi là "đã kết nối" khi setup_voxcpm.ps1 đã cài xong VÀ chạy thử được ở chế độ không mạng
(ghi file đánh dấu data/voice_models/voxcpm.json). Mô hình nạp từ data/voice_models/voxcpm2, luôn đặt
HF_HUB_OFFLINE=1 và không tải bộ lọc nhiễu: không gửi bản thu hay lời thoại ra ngoài.
Thiếu card hoặc thiếu bộ nhớ thì báo lỗi; không tự chuyển sang CPU hay công cụ khác.
Nguồn tài liệu và những điểm chưa kiểm chứng: docs/GIONG_NOI.md.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

from .. import gpu_lock
from . import ollama, voice_base

PROVIDER_ID = "voxcpm"
MODEL = "VoxCPM2"
MAX_CHARS = 256          # ứng dụng tự đặt để đọc ổn định; tài liệu không nêu giới hạn
CFG_VALUE = 2.0
TIMESTEPS = 10
SEED = 42                # cố định để các cảnh của cùng một hồ sơ đọc ổn định hơn
LOAD_TIMEOUT = 900
CHUNK_TIMEOUT = 900      # đo trên RTX 3060 6 GB: đoạn ~250 ký tự mất ~160 giây
REFERENCE_SECONDS = 16.0  # thử trên máy: mẫu 36 s cần ~7,7 GB bộ nhớ card và chậm hơn mẫu ~15 s
CHECK_TEXT = "Xin chào, đây là giọng đọc thử."
WORKER = Path(__file__).resolve().parent.parent / "voice_worker" / "voxcpm_worker.py"


class VoxCPMProvider:
    id = PROVIDER_ID

    def __init__(self, cfg):
        self.cfg = cfg
        self.home = cfg.data_dir / "voice_models"
        self.model_dir = self.home / "voxcpm2"
        self.marker = self.home / "voxcpm.json"
        self.python = Path(os.environ.get("AGENT_VOXCPM_PYTHON")
                           or cfg.root / ".venv-voxcpm" / "Scripts" / "python.exe")

    def _installed(self) -> dict | None:
        if not self.python.is_file():
            return None
        try:
            data = json.loads(self.marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if data.get("ok") else None

    def info(self) -> dict:
        installed = self._installed()
        return {
            "id": PROVIDER_ID, "name": "VoxCPM2 (trên máy)", "kind": "local", "configured": bool(installed),
            "message": None if installed else
                "Chưa cài. Chạy setup_voxcpm.ps1 một lần (cần mạng và card NVIDIA, tải vài GB), rồi tải lại trang.",
            "sends_to": "Không gửi gì ra ngoài: bản thu và lời thoại được xử lý trên máy này.",
            "cost_note": "Không tính phí (chạy trên card đồ họa của máy).",
            "license_note": "Apache-2.0 (OpenBMB VoxCPM2). Chỉ nhân bản giọng khi chủ giọng cho phép.",
            "requires_transcript": False, "max_chars": MAX_CHARS, "remote_delete": False,
            "sample_note": "VoxCPM2 dùng tối đa khoảng 16 giây đầu của bản thu (cắt ở chỗ nghỉ). "
                           "Cần card NVIDIA; trên card 6 GB chạy rất chậm (17–32 giây xử lý cho mỗi giây lời đọc).",
            "verification_note": "Công cụ không tự xác minh chủ giọng; ứng dụng chỉ lưu xác nhận của bạn.",
        }

    def _run(self, request: dict, timeout: int) -> dict:
        if not self._installed():
            raise voice_base.VoiceError(self.info()["message"], voice_base.NOT_CONFIGURED)
        env = {**os.environ, "HF_HOME": str(self.home / "hf"), "HF_HUB_OFFLINE": "1",
               "HF_HUB_DISABLE_TELEMETRY": "1"}
        with tempfile.TemporaryDirectory(prefix="voxcpm_") as tmp:
            request = {**request, "model_dir": str(self.model_dir), "cfg_value": CFG_VALUE, "timesteps": TIMESTEPS,
                       "seed": SEED, "reference_seconds": REFERENCE_SECONDS, "work_dir": tmp}
            ask, answer = Path(tmp) / "request.json", Path(tmp) / "result.json"
            ask.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
            try:
                # Đợi mô hình viết (Ollama) xong rồi mới dùng card; giờ chờ của VoxCPM2 chỉ tính từ lúc được chạy.
                with gpu_lock.heavy_gpu("công cụ giọng (VoxCPM2)"):
                    ollama.unload_models()   # Ollama viết xong vẫn giữ mô hình trên card: bảo nó nhả trước
                    # -I bỏ qua biến PYTHON*, nên ép UTF-8 bằng -X utf8 (lỗi và nhật ký có tiếng Việt)
                    proc = subprocess.run([str(self.python), "-I", "-X", "utf8", str(WORKER), str(ask), str(answer)],
                                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                                          timeout=timeout, env=env, shell=False,
                                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired as exc:
                raise voice_base.VoiceError(f"VoxCPM2 chạy quá {timeout} giây.") from exc
            except OSError as exc:
                raise voice_base.VoiceError(f"Không chạy được môi trường giọng: {exc}") from exc
            try:
                result = json.loads(answer.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                tail = " | ".join((proc.stderr or proc.stdout or "").strip().splitlines()[-3:])
                raise voice_base.VoiceError(f"VoxCPM2 dừng đột ngột (mã {proc.returncode}): {tail[:300]}") from None
        if not result.get("ok"):
            raise voice_base.VoiceError(f"VoxCPM2 báo lỗi: {result.get('error')}")
        return result

    def create_voice(self, *, sample: Path, transcript=None, name: str, language: str, consent: dict) -> dict:
        """VoxCPM2 không có bước mã hóa giọng riêng: đọc thử một câu ngắn bằng bản thu để chắc nó dùng được."""
        if language != "vi":
            raise voice_base.VoiceError("Chỉ dùng cho tiếng Việt trong ứng dụng này.")
        with tempfile.TemporaryDirectory(prefix="voxcpm_check_") as tmp:
            result = self._run({"op": "synthesize", "sample": str(sample),
                                "items": [{"text": CHECK_TEXT, "target": str(Path(tmp) / "check.wav")}]},
                               LOAD_TIMEOUT + CHUNK_TIMEOUT)
        digest = hashlib.sha256(Path(sample).read_bytes()).hexdigest()[:16]
        return {"provider_voice_id": f"voxcpm_{digest}", "model": MODEL, "model_version": result.get("version"),
                "params": {"denoise": False, "device": "cuda", "cfg_value": CFG_VALUE, "timesteps": TIMESTEPS,
                           "seed": SEED, "reference_seconds": result.get("reference_seconds")},
                "verification": {"status": "not_required", "note": self.info()["verification_note"]}}

    def synthesize_batch(self, *, voice: dict, items: list[tuple[str, Path]]) -> dict:
        """Đọc nhiều đoạn trong một lần nạp mô hình."""
        sample = Path(voice["sample_path"])
        if not sample.is_file():
            raise voice_base.VoiceError("Không còn file mẫu của hồ sơ giọng.")
        self._run({"op": "synthesize", "sample": str(sample),
                   "items": [{"text": text, "target": str(target)} for text, target in items]},
                  LOAD_TIMEOUT + CHUNK_TIMEOUT * max(1, len(items)))
        return {"model": MODEL, "cost_text": "Không tính phí (chạy trên máy)."}

    def synthesize(self, *, voice: dict, text: str, target: Path) -> dict:
        return self.synthesize_batch(voice=voice, items=[(text, target)])

    def delete_voice(self, voice: dict) -> dict:
        return {"deleted": True, "message": "Công cụ chạy trên máy, không có dữ liệu nào ở ngoài."}
