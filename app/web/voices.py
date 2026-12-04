"""API của trang "Giọng nói". Được gắn vào ứng dụng bởi create_app (cùng lớp bảo vệ Host/Origin/mã phiên)."""
from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from .. import source_fetch, voice_audio, voice_check, voice_profiles
from ..connectors import voice_base
from ..redact import redact

PROFILE_ID_RE = re.compile(r"^voice_[0-9a-f]{12}$")
SYNTHESIS_ID_RE = re.compile(r"^syn_[0-9a-f]{12}$")
INCOMING_ID_RE = re.compile(r"^smp_[0-9a-f]{12}$")
MEDIA_TYPES = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac",
               ".ogg": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac", ".webm": "audio/webm"}


class CreateVoiceBody(BaseModel):
    file_id: str = Field(max_length=20)
    name: str = Field(min_length=1, max_length=80)
    relation: Literal["own", "permitted"]
    owner: str = Field(default="", max_length=120)
    confirmed: bool
    transcript: str = Field(default="", max_length=4000)
    original_name: str = Field(default="", max_length=200)   # tên file trên máy người dùng, chỉ để hiển thị


class BuildVoiceBody(BaseModel):
    provider_id: str = Field(max_length=40)
    confirm_send: bool = False
    sample_use: Literal["original", "processed"] = "processed"
    transcript: str | None = Field(default=None, max_length=4000)


class PreviewBody(BaseModel):
    text: str = Field(min_length=1, max_length=voice_profiles.MAX_PREVIEW_CHARS)


class ApproveBody(BaseModel):
    synthesis_id: str = Field(pattern=r"^syn_[0-9a-f]{12}$")


class DefaultBody(BaseModel):
    voice_profile_id: str | None = Field(default=None, max_length=20)


class RenameBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class ArchiveBody(BaseModel):
    archived: bool


class DeleteBody(BaseModel):
    confirm: bool


class ProviderBody(BaseModel):
    provider_id: str | None = Field(default=None, max_length=40)


def register(app: FastAPI, cfg, open_db) -> None:
    incoming = cfg.data_dir / "voices" / "_incoming"

    def error(status: int, message: str, code: str | None = None):
        return JSONResponse({"detail": redact(message), "code": code}, status_code=status)

    app.add_exception_handler(voice_profiles.VoiceProfileError, lambda request, exc: error(exc.status, str(exc)))
    app.add_exception_handler(voice_base.VoiceError, lambda request, exc: error(409, str(exc), exc.code))
    app.add_exception_handler(voice_audio.SampleError, lambda request, exc: error(400, str(exc)))

    def checked(profile_id: str) -> str:
        if not PROFILE_ID_RE.match(profile_id or ""):
            raise voice_profiles.VoiceProfileError("Mã hồ sơ giọng không hợp lệ.", 400)
        return profile_id

    @app.get("/api/voices")
    def voices():
        model_status = voice_check.status(cfg)
        with open_db() as conn:
            return {
                "profiles": voice_profiles.list_profiles(conn, cfg),
                "default_id": voice_profiles.default_id(conn),
                "providers": [voice_base.get_provider(cfg, i).info() for i in voice_base.provider_ids()],
                "selected_provider": voice_base.selected_id(conn),
                "not_configured": voice_base.NotConfigured().info()["message"],
                "relations": voice_profiles.RELATIONS, "consent_text": voice_profiles.CONSENT_TEXT,
                "test_text": voice_profiles.TEST_TEXT, "max_preview_chars": voice_profiles.MAX_PREVIEW_CHARS,
                "sample_suffixes": sorted(voice_audio.SAMPLE_SUFFIXES),
                "tools": {"vad": bool(model_status.get("vad")), "speaker_model": bool(model_status.get("ready")),
                          "transcriber": bool(source_fetch.whisper_python())}}

    @app.post("/api/voices/provider")
    def choose_provider(body: ProviderBody):
        with open_db() as conn:
            try:
                voice_base.select(conn, body.provider_id)
            except ValueError as exc:
                raise voice_profiles.VoiceProfileError(str(exc), 400) from exc
        return {"ok": True}

    @app.post("/api/voices/uploads")
    async def upload_sample(file: UploadFile = File(...)):
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in voice_audio.SAMPLE_SUFFIXES:
            raise voice_profiles.VoiceProfileError(
                "Chỉ nhận file âm thanh: " + ", ".join(sorted(voice_audio.SAMPLE_SUFFIXES)), 400)
        incoming.mkdir(parents=True, exist_ok=True)
        file_id = f"smp_{uuid.uuid4().hex[:12]}"
        target, size = incoming / f"{file_id}{suffix}", 0
        with open(target, "wb") as fh:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > voice_audio.MAX_SAMPLE_BYTES:
                    break
                fh.write(chunk)
        if size == 0 or size > voice_audio.MAX_SAMPLE_BYTES:
            target.unlink(missing_ok=True)
            raise voice_profiles.VoiceProfileError("Bản thu quá lớn (tối đa 50 MB)." if size else "File rỗng.", 400)
        return {"file_id": file_id, "name": Path(file.filename).name, "size": size}

    @app.post("/api/voices")
    def create_voice(body: CreateVoiceBody):
        found = list(incoming.glob(f"{body.file_id}.*")) if INCOMING_ID_RE.match(body.file_id) else []
        if not found:
            raise voice_profiles.VoiceProfileError("Không thấy bản thu đã tải lên. Hãy tải lại.", 400)
        with open_db() as conn:
            made = voice_profiles.create(
                conn, cfg, name=body.name, sample=found[0], original_name=body.original_name or found[0].name,
                relation=body.relation,
                owner=body.owner, confirmed=body.confirmed, transcript=body.transcript)
        found[0].unlink(missing_ok=True)   # đã có bản gốc trong thư mục hồ sơ
        return made

    @app.post("/api/voices/default")
    def make_default(body: DefaultBody):
        with open_db() as conn:
            voice_profiles.set_default(conn, checked(body.voice_profile_id) if body.voice_profile_id else None)
        return {"ok": True}

    @app.get("/api/voices/{profile_id}")
    def voice_detail(profile_id: str):
        with open_db() as conn:
            return voice_profiles.view(conn, cfg, checked(profile_id))

    @app.post("/api/voices/{profile_id}/build")
    def build(profile_id: str, body: BuildVoiceBody):
        with open_db() as conn:
            return voice_profiles.build(conn, cfg, checked(profile_id), provider_id=body.provider_id,
                                        confirm_send=body.confirm_send, sample_use=body.sample_use,
                                        transcript=body.transcript)

    @app.post("/api/voices/{profile_id}/preview")
    def preview(profile_id: str, body: PreviewBody):
        with open_db() as conn:
            return voice_profiles.preview(conn, cfg, checked(profile_id), body.text)

    @app.post("/api/voices/{profile_id}/approve")
    def approve(profile_id: str, body: ApproveBody):
        with open_db() as conn:
            return voice_profiles.approve(conn, cfg, checked(profile_id), body.synthesis_id)

    @app.post("/api/voices/{profile_id}/rename")
    def rename(profile_id: str, body: RenameBody):
        with open_db() as conn:
            return voice_profiles.rename(conn, cfg, checked(profile_id), body.name)

    @app.post("/api/voices/{profile_id}/archive")
    def archive(profile_id: str, body: ArchiveBody):
        with open_db() as conn:
            return voice_profiles.archive(conn, cfg, checked(profile_id), body.archived)

    @app.post("/api/voices/{profile_id}/delete")
    def delete(profile_id: str, body: DeleteBody):
        if not body.confirm:
            raise voice_profiles.VoiceProfileError("Cần xác nhận trước khi xóa.", 400)
        with open_db() as conn:
            return {"ok": True, "message": voice_profiles.delete(conn, cfg, checked(profile_id))}

    @app.get("/api/voices/{profile_id}/sample/{which}")
    def sample(profile_id: str, which: str, download: bool = False):
        with open_db() as conn:
            path = voice_profiles.sample_file(conn, cfg, checked(profile_id), which)
        return FileResponse(path, media_type=MEDIA_TYPES.get(path.suffix.lower()),
                            filename=f"{profile_id}_{which}{path.suffix}" if download else None)

    @app.get("/api/voices/{profile_id}/syntheses/{name}")
    def synthesis(profile_id: str, name: str, download: bool = False):
        synthesis_id = name.removesuffix(".wav")
        if not SYNTHESIS_ID_RE.match(synthesis_id):
            raise voice_profiles.VoiceProfileError("Không có file này.", 404)
        with open_db() as conn:
            path = voice_profiles.synthesis_file(conn, cfg, checked(profile_id), synthesis_id)
        return FileResponse(path, media_type="audio/wav", filename=f"{synthesis_id}.wav" if download else None)
