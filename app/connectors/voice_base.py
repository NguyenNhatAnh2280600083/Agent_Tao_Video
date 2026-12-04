"""Giao diện chung cho công cụ tạo giọng và đọc lời bằng giọng đã tạo.

Mỗi công cụ là một lớp theo VoiceProvider, đăng ký bằng register(). Chưa chọn công cụ → NotConfigured:
mọi lệnh tạo giọng / đọc lời đều báo lỗi thật, không bao giờ trả file giả.
Khóa API (nếu công cụ cần) đọc từ biến môi trường, không lưu vào cơ sở dữ liệu, giao diện hay nhật ký.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Protocol

STATE_KEY = "voice_provider"

# Mã lỗi dùng cho giao diện (xem app/flow/errors.py)
NOT_CONFIGURED = "VOICE_NOT_CONFIGURED"
FAILED = "VOICE_FAILED"
QUOTA = "VOICE_QUOTA"
AUTH = "VOICE_AUTH"


class VoiceError(Exception):
    """Công cụ giọng không làm được việc được yêu cầu. code là một trong các mã VOICE_*."""

    def __init__(self, message: str, code: str = FAILED):
        super().__init__(message)
        self.code = code


class VoiceProvider(Protocol):
    id: str

    def info(self) -> dict:
        """Mô tả trung thực về công cụ, gồm các khóa:
        id, name, kind ("local" | "api"), configured (bool), message (còn thiếu gì),
        sends_to (gửi gì đi đâu), cost_note, license_note, requires_transcript (bool),
        max_chars (None = không giới hạn đã biết), remote_delete (bool: xóa được dữ liệu ở nhà cung cấp),
        verification_note (nhà cung cấp yêu cầu xác minh chủ giọng thế nào)."""
        ...

    def create_voice(self, *, sample: Path, transcript: str | None, name: str, language: str,
                     consent: dict) -> dict:
        """Trả {provider_voice_id, model, model_version, params, verification}."""
        ...

    def synthesize(self, *, voice: dict, text: str, target: Path) -> dict:
        """Ghi âm thanh WAV vào target. voice là bản ghi hồ sơ/bản chụp. Trả {model, cost_text}."""
        ...

    def delete_voice(self, voice: dict) -> dict:
        """Xóa dữ liệu giọng phía công cụ. Trả {deleted: bool, message}."""
        ...


class NotConfigured:
    id = None

    def __init__(self, message: str | None = None):
        self.message = message or ("Chưa kết nối công cụ tạo giọng nào. Hồ sơ và bản thu vẫn lưu được, nhưng "
                                   "chưa tạo được giọng và chưa đọc được lời.")

    def info(self) -> dict:
        return {"id": None, "name": "Chưa kết nối", "kind": None, "configured": False, "message": self.message,
                "sends_to": "Không gửi gì ra ngoài.", "cost_note": None, "license_note": None,
                "requires_transcript": False, "max_chars": None, "remote_delete": False, "verification_note": None}

    def create_voice(self, **_) -> dict:
        raise VoiceError(self.message, NOT_CONFIGURED)

    def synthesize(self, **_) -> dict:
        raise VoiceError(self.message, NOT_CONFIGURED)

    def delete_voice(self, voice: dict) -> dict:
        raise VoiceError(self.message, NOT_CONFIGURED)


def _vieneu(cfg):
    from .vieneu_local import VieNeuProvider
    return VieNeuProvider(cfg)


def _voxcpm(cfg):
    from .voxcpm_local import VoxCPMProvider
    return VoxCPMProvider(cfg)


# id công cụ → hàm tạo (nhận cfg). Có mặt ở đây chưa có nghĩa là đã cài: xem info()["configured"].
_REGISTRY: dict[str, Callable] = {"vieneu": _vieneu, "voxcpm": _voxcpm}


def register(provider_id: str, factory: Callable) -> None:
    _REGISTRY[provider_id] = factory


def provider_ids() -> list[str]:
    return list(_REGISTRY)


def get_provider(cfg, provider_id: str | None) -> VoiceProvider:
    """Công cụ theo mã. Không có mã hoặc mã không còn được hỗ trợ → NotConfigured (không đổi sang công cụ khác)."""
    if not provider_id:
        return NotConfigured()
    factory = _REGISTRY.get(provider_id)
    if factory is None:
        return NotConfigured(f"Công cụ giọng “{provider_id}” chưa được cài trong ứng dụng này.")
    return factory(cfg)


def selected_id(conn) -> str | None:
    """Công cụ người dùng đã chọn cho hồ sơ mới. Ứng dụng không tự chọn thay."""
    from ..db import get_state
    chosen = get_state(conn, STATE_KEY)
    return chosen if chosen in _REGISTRY else None


def select(conn, provider_id: str | None) -> None:
    from ..db import set_state
    if provider_id and provider_id not in _REGISTRY:
        raise ValueError(f"Công cụ giọng không hợp lệ: {provider_id}")
    set_state(conn, STATE_KEY, provider_id or "")
