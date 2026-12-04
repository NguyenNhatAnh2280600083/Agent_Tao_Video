"""Kết nối VieNeu-TTS v3 Turbo chạy trên máy (CPU/ONNX), trong môi trường riêng .venv-voice.

Chỉ coi là "đã kết nối" khi setup_voice.ps1 đã cài xong VÀ chạy thử được ở chế độ không mạng
(ghi file đánh dấu data/voice_models/vieneu.json). Lúc dùng luôn đặt HF_HUB_OFFLINE=1: không gửi
bản thu hay lời thoại ra ngoài, thiếu file mô hình thì báo lỗi chứ không tự tải.
Nguồn tài liệu và những điểm chưa kiểm chứng: docs/GIONG_NOI.md.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

from . import voice_base

PROVIDER_ID = "vieneu"
MODEL = "VieNeu-TTS v3 Turbo"
MAX_CHARS = 256          # độ dài mỗi đoạn thư viện tự chia; ứng dụng chia trước ở ranh giới câu
REF_SECONDS = 8          # thư viện chỉ dùng 8 giây đầu của bản thu (sau khi cắt lặng hai đầu)
ENCODE_TIMEOUT = 600
CHUNK_TIMEOUT = 600
WORKER = Path(__file__).resolve().parent.parent / "voice_worker" / "vieneu_worker.py"


class VieNeuProvider:
    id = PROVIDER_ID

    def __init__(self, cfg):
        self.cfg = cfg
        self.home = cfg.data_dir / "voice_models"
        self.marker = self.home / "vieneu.json"
        self.python = Path(os.environ.get("AGENT_VOICE_PYTHON") or cfg.root / ".venv-voice" / "Scripts" / "python.exe")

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
            "id": PROVIDER_ID, "name": "VieNeu-TTS (trên máy)", "kind": "local", "configured": bool(installed),
            "message": None if installed else
                "Chưa cài. Chạy setup_voice.ps1 một lần (cần mạng, tải thư viện và mô hình), rồi tải lại trang.",
            "sends_to": "Không gửi gì ra ngoài: bản thu và lời thoại được xử lý trên máy này.",
            "cost_note": "Không tính phí (chạy trên CPU của máy).",
            "license_note": "Apache-2.0 (ghi công VieNeu-TTS). Chỉ nhân bản giọng khi chủ giọng cho phép.",
            "requires_transcript": False, "max_chars": MAX_CHARS, "remote_delete": False,
            "verification_note": "Công cụ không tự xác minh chủ giọng; ứng dụng chỉ lưu xác nhận của bạn.",
            "sample_note": f"Chỉ {REF_SECONDS} giây đầu của bản thu được dùng làm mẫu giọng.",
        }

    def _run(self, request: dict, timeout: int) -> dict:
        if not self._installed():
            raise voice_base.VoiceError(self.info()["message"], voice_base.NOT_CONFIGURED)
        env = {**os.environ, "HF_HOME": str(self.home / "hf"), "HF_HUB_OFFLINE": "1"}
        with tempfile.TemporaryDirectory(prefix="vieneu_") as tmp:
            ask, answer = Path(tmp) / "request.json", Path(tmp) / "result.json"
            ask.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
            try:
                # -I bỏ qua biến PYTHON*, nên ép UTF-8 bằng -X utf8 (lỗi và nhật ký có tiếng Việt)
                proc = subprocess.run([str(self.python), "-I", "-X", "utf8", str(WORKER), str(ask), str(answer)],
                                      capture_output=True, text=True, encoding="utf-8", errors="replace",
                                      timeout=timeout, env=env, shell=False,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired as exc:
                raise voice_base.VoiceError(f"VieNeu chạy quá {timeout} giây.") from exc
            except OSError as exc:
                raise voice_base.VoiceError(f"Không chạy được môi trường giọng: {exc}") from exc
            try:
                result = json.loads(answer.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                tail = " | ".join((proc.stderr or proc.stdout or "").strip().splitlines()[-3:])
                raise voice_base.VoiceError(f"VieNeu dừng đột ngột (mã {proc.returncode}): {tail[:300]}") from None
        if not result.get("ok"):
            raise voice_base.VoiceError(f"VieNeu báo lỗi: {result.get('error')}")
        return result

    def create_voice(self, *, sample: Path, transcript=None, name: str, language: str, consent: dict) -> dict:
        if language != "vi":
            raise voice_base.VoiceError("Chỉ dùng cho tiếng Việt trong ứng dụng này.")
        result = self._run({"op": "encode", "sample": str(sample)}, ENCODE_TIMEOUT)
        digest = hashlib.sha256(Path(sample).read_bytes()).hexdigest()[:16]
        return {"provider_voice_id": f"vieneu_{digest}", "model": MODEL, "model_version": result.get("version"),
                "params": {"denoise": False, "backend": "onnx", "device": "cpu", "reference_seconds": REF_SECONDS},
                "verification": {"status": "not_required", "note": self.info()["verification_note"]}}

    def synthesize_batch(self, *, voice: dict, items: list[tuple[str, Path]]) -> dict:
        """Đọc nhiều đoạn trong một lần nạp mô hình."""
        sample = Path(voice["sample_path"])
        if not sample.is_file():
            raise voice_base.VoiceError("Không còn file mẫu của hồ sơ giọng.")
        self._run({"op": "synthesize", "sample": str(sample), "max_chars": MAX_CHARS,
                   "items": [{"text": text, "target": str(target)} for text, target in items]},
                  CHUNK_TIMEOUT * max(1, len(items)))
        return {"model": MODEL, "cost_text": "Không tính phí (chạy trên máy)."}

    def synthesize(self, *, voice: dict, text: str, target: Path) -> dict:
        return self.synthesize_batch(voice=voice, items=[(text, target)])

    def delete_voice(self, voice: dict) -> dict:
        return {"deleted": True, "message": "Công cụ chạy trên máy, không có dữ liệu nào ở ngoài."}
