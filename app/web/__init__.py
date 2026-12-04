"""Ứng dụng web chạy trên máy của bạn (chỉ 127.0.0.1).

Bảo vệ:
- Chỉ nhận Host 127.0.0.1:<cổng> / localhost:<cổng> (chống DNS rebinding).
- Mọi yêu cầu thay đổi dữ liệu phải có mã X-App-Token sinh ngẫu nhiên mỗi lần chạy và đúng Origin.
- Chặn yêu cầu từ trang web khác (Sec-Fetch-Site) trừ khi chỉ là mở trang chủ.
- Không có trang tài liệu API công khai.
"""
from __future__ import annotations

import importlib.metadata
import json
import os
import re
import secrets
import shutil
import threading
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import attempts, db, genconfig, jobs, production, proof, prompt_library, scenes, sheets, storage, taskqueue, trash
from .. import voice_profiles
from .. import schedule as autosched
from .. import duration_plan as dplan
from ..config import LOCAL_SETTINGS, read_local_settings
from ..connectors import get_script_model, set_script_model
from ..connectors.ollama import clear_status_cache as clear_ollama_status
from ..flow import runner, window
from ..flow.errors import USER_ACTIONS, friendly
from ..flow.selectors import Selectors
from ..lock import LockBusy, controller_lock
from ..redact import redact
from ..source_fetch import UPLOAD_SUFFIXES
from . import voices as voice_routes

STATIC = Path(__file__).parent / "static"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
EXPORT_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}_\d{8}-\d{6}\.zip$")
SAFE_METHODS = {"GET", "HEAD"}
VIDEO_SUFFIXES = {".mp4", ".webm", ".mov"}
MAX_UPLOAD_BYTES = 4 * 1024 ** 3
FILE_ID_RE = re.compile(r"^upl_[0-9a-f]{12}$")

DATA_FLOWS = [
    {"service": "Google Sheets", "sent": "Một yêu cầu đọc (tải bản xuất CSV) của tab nguồn. Không gửi nội dung gì "
                                         "lên Sheet và không ghi vào tab 'Trang tính1'.",
     "when": "Khi bạn bấm 'Đồng bộ Sheet'."},
    {"service": "Google Flow", "sent": "Prompt và thiết lập (model, độ phân giải, tỉ lệ, thời lượng), gửi qua cửa sổ "
                                       "Chrome riêng của ứng dụng bằng tài khoản bạn tự đăng nhập. Clip tạo ra được "
                                       "tải về máy. Chưa gửi ảnh tham chiếu.",
     "when": "Khi kiểm tra (chỉ điền, không bấm tạo) và khi tạo (bấm tạo, tốn credit, chỉ trong ngân sách bạn cấp)."},
    {"service": "Mô hình đọc ảnh (Ollama, qwen2.5vl:3b)", "sent": "Khung hình trích từ video gốc, để mô hình tự mô "
                                                                  "tả các bước làm (cho video không lời). Chỉ gửi tới "
                                                                  "Ollama trên máy này, không ra Internet.",
     "when": "Ở bước lấy nguồn, sau khi có file video gốc."},
    {"service": "Mô hình viết kịch bản", "sent": "Bằng chứng từ video nguồn (lời nói đã nhận dạng, chú thích, thông "
                                                 "tin file, mô tả khung hình) và yêu cầu thay đổi của bạn. Mặc định là Ollama chạy "
                                                 "trên máy này (không ra Internet); chỉ gửi tới Anthropic nếu bạn "
                                                 "chọn Claude trong Cài đặt.",
     "when": "Ở bước phân tích và viết kịch bản của sản xuất tự động."},
    {"service": "TikTok", "sent": "Hỏi endpoint oEmbed công khai (tiêu đề/chú thích) và tải video gốc từ link "
                                  "trong Sheet bằng yt-dlp (công cụ không chính thức, bạn đã cho phép) — không cookie, "
                                  "không đăng nhập, không vượt CAPTCHA. Video chỉ dùng để phân tích trên máy, không "
                                  "đăng lại. TikTok chặn thì ứng dụng dừng và báo; khi đó có thể tải file lên.",
     "when": "Ở bước lấy nguồn khi công việc có link TikTok và chưa có file video gốc."},
    {"service": "Công cụ tạo giọng", "sent": "Bản thu giọng mẫu và lời cần đọc. Công cụ chạy trên máy thì không gửi "
                                             "ra ngoài; công cụ qua API chỉ nhận bản thu sau khi bạn đồng ý, kèm nơi "
                                             "nhận và mục đích. Chưa kết nối công cụ thì không gửi gì.",
     "when": "Khi bạn tạo giọng, nghe thử, hoặc công việc dùng giọng riêng đọc lời."},
    {"service": "Máy của bạn", "sent": "Cơ sở dữ liệu,file tải lên, bản ghi lời nói (Whisper chạy trên máy), clip, "
                                       "ảnh chụp, báo cáo và profile đăng nhập Flow nằm trong thư mục dữ liệu.",
     "when": "Luôn luôn."},
]


class AppError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---------- thân yêu cầu ----------
class SceneBody(BaseModel):
    """Cảnh: prompt + (tùy chọn) giá trị riêng. Không truyền giá trị nào = kế thừa cấu hình của công việc."""
    scene_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    prompt: str = Field(min_length=1, max_length=6000)
    model: str | None = Field(default=None, min_length=1, max_length=80)
    resolution: str | None = Field(default=None, min_length=1, max_length=20)
    duration_seconds: int | None = Field(default=None, ge=1, le=60, strict=True)
    aspect_ratio: str | None = Field(default=None, pattern=r"^\d{1,2}:\d{1,2}$")
    outputs: int | None = Field(default=None, ge=1, le=4, strict=True)
    expect_audio: bool | None = None
    override: dict | None = None


class GenConfigBody(BaseModel):
    values: dict


class CheckConfigBody(BaseModel):
    values: dict | None = None


class JobConfigBody(BaseModel):
    values: dict
    custom: bool = True


class OverrideBody(BaseModel):
    override: dict
    prompt: str | None = Field(default=None, max_length=6000)


class GenerateBody(BaseModel):
    allow_credits: int = Field(ge=1, le=100000, strict=True)
    approved_check_id: str = Field(pattern=r"^chk_[0-9a-f]{12}$")
    confirm: bool
    assume_cost: int | None = Field(default=None, ge=0, le=100000, strict=True)


class JobBody(BaseModel):
    stt: str = Field(min_length=1, max_length=20)
    request: str = Field(default="", max_length=4000)
    # custom=False: chụp cấu hình mặc định hệ thống lúc tạo. custom=True: dùng gen_config riêng (đủ mọi trường).
    custom: bool = False
    gen_config: dict | None = None


class ResolveBody(BaseModel):
    outcome: str


class RejectBody(BaseModel):
    reason: str = Field(default="Người dùng muốn tạo lại", max_length=500)


class PathBody(BaseModel):
    path: str = Field(min_length=1, max_length=500)


class PauseBody(BaseModel):
    reason: str = Field(default="Người dùng tạm dừng hàng đợi.", max_length=300)


class WindowModeBody(BaseModel):
    mode: Literal["hidden", "visible"]


class WindowActionBody(BaseModel):
    action: Literal["show", "hide"]


class SourceBody(BaseModel):
    kind: Literal["sheet", "link", "file"]
    stt: str | None = Field(default=None, max_length=20)
    url: str | None = Field(default=None, max_length=2000)
    file_id: str | None = Field(default=None, max_length=40)
    name: str | None = Field(default=None, max_length=200)


class ProofItem(BaseModel):
    file_id: str = Field(max_length=40)
    note: str = Field(default="", max_length=300)


class FaceImage(BaseModel):
    """Ảnh gương mặt anh tải lên cho hồ sơ 'có thêm góc mặt người tham chiếu' (gắn vào Flow làm thành phần)."""
    file_id: str = Field(max_length=40)
    consent: bool = Field(strict=True)


class ProofEdit(BaseModel):
    id: str | None = Field(default=None, max_length=8, pattern=r"^P\d{1,3}$")
    file_id: str | None = Field(default=None, max_length=40)
    note: str = Field(default="", max_length=300)
    scene_id: str | None = Field(default=None, max_length=8, pattern=r"^S\d{2,3}$")


class ProofBody(BaseModel):
    items: list[ProofEdit] = Field(default_factory=list, max_length=5)


class ProductionBody(BaseModel):
    source: SourceBody
    request: str = Field(default="", max_length=4000)
    profile_id: str = Field(default=production.DEFAULT_PROFILE, max_length=40)
    custom: bool = False
    gen_config: dict | None = None
    # None = chưa cấp ngân sách: chạy tới lần kiểm tra không tốn credit rồi dừng hỏi.
    credit_budget: int | None = Field(default=None, ge=1, le=100000, strict=True)
    retries: int = Field(default=1, ge=0, le=5, strict=True)
    # None = mục tiêu bằng đúng thời lượng video gốc (đo bằng ffprobe).
    target_seconds: float | None = Field(default=None, ge=1, le=600)
    tolerance_seconds: float = Field(default=production.DEFAULT_TOLERANCE, ge=0, le=10)
    # None = tự tính số cảnh theo thời lượng và độ dài clip của model.
    scene_count: int | None = Field(default=None, ge=1, le=dplan.MAX_SCENES, strict=True)
    # Lời thoại do mô hình viết kịch bản soạn, Flow đọc thành tiếng (không chèn chữ lên video).
    # "voiceover": ứng dụng đọc lời bằng hồ sơ giọng. voice_profile_id trống = giọng mặc định hệ thống.
    dialogue: Literal["ai", "none", "voiceover"] = production.DEFAULT_DIALOGUE
    voice: Literal["female_north", "female_south", "male_north", "male_south"] = production.DEFAULT_VOICE
    voice_profile_id: str | None = Field(default=None, max_length=40)
    # Ảnh minh chứng (không bắt buộc): chèn nguyên ảnh lên video lúc dựng, không gửi lên Flow.
    proof_images: list[ProofItem] = Field(default_factory=list, max_length=5)
    # Ảnh gương mặt tham chiếu (chỉ cho hồ sơ có góc mặt người). Không có = chọn sau trong trang công việc.
    reference_image: FaceImage | None = None


class JobVoiceBody(BaseModel):
    voice_profile_id: str | None = Field(default=None, max_length=40)


class VoiceRedoBody(BaseModel):
    # Số credit người dùng xác nhận (phải >= ước tính hiện tại); là trần ngân sách thêm cho lần tạo lại.
    confirm_credits: int = Field(ge=1, le=100000, strict=True)
    scenes: list[str] | None = Field(default=None, min_length=1, max_length=40)


class SceneReviseBody(BaseModel):
    instruction: str = Field(min_length=1, max_length=1000)


class SceneRedoBody(BaseModel):
    prompt: str = Field(min_length=1, max_length=8000)
    instruction: str = Field(default="", max_length=1000)
    confirm_credits: int = Field(ge=1, le=100000, strict=True)


class JobStartBody(BaseModel):
    credit_budget: int | None = Field(default=None, ge=1, le=100000, strict=True)
    retries: int | None = Field(default=None, ge=0, le=5, strict=True)
    profile_id: str | None = Field(default=None, max_length=40)
    request: str | None = Field(default=None, max_length=4000)
    file_id: str | None = Field(default=None, max_length=40)


class DeleteBody(BaseModel):
    confirm: bool = Field(strict=True)


class ReferenceBody(BaseModel):
    frame_index: int = Field(ge=0, le=200, strict=True)
    consent: bool = Field(strict=True)


class ReviewBody(BaseModel):
    decision: Literal["approve", "change", "reject"]
    note: str = Field(default="", max_length=4000)


class ScriptModelBody(BaseModel):
    provider: Literal["ollama", "anthropic"]
    model: str | None = Field(default=None, max_length=80)


class PromptItemBody(BaseModel):
    id: str | None = Field(default=None, max_length=40)
    title: str = Field(default="", max_length=prompt_library.MAX_TITLE)
    kind: Literal["rule", "example"]
    content: str = Field(min_length=1, max_length=prompt_library.MAX_CONTENT)
    enabled: bool = True


class PromptToggleBody(BaseModel):
    enabled: bool


class PromptRewriteBody(BaseModel):
    text: str = Field(min_length=1, max_length=prompt_library.MAX_CONTENT)
    instruction: str = Field(default="", max_length=1000)


class LoginBody(BaseModel):
    timeout_minutes: int = Field(default=30, ge=5, le=180, strict=True)
    # plain: Chrome thường, không tự động hóa (Google cho phép đăng nhập); automated: cửa sổ Playwright.
    mode: Literal["plain", "automated", "verify"] = "plain"


def _row(row):
    return dict(row) if row is not None else None


def _check_id(value: str, what: str = "mã"):
    if not ID_RE.match(value or ""):
        raise AppError(f"{what} không hợp lệ", 404)
    return value


def _tools() -> dict:
    chrome = [Path(os.environ.get(v, "")) / "Google/Chrome/Application/chrome.exe"
              for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.environ.get(v)]
    try:
        playwright = importlib.metadata.version("playwright")
    except importlib.metadata.PackageNotFoundError:
        playwright = None
    return {"ffmpeg": shutil.which("ffmpeg"), "ffprobe": shutil.which("ffprobe"), "playwright": playwright,
            "chrome": next((str(p) for p in chrome if p.exists()), None)}


def create_app(cfg, *, worker: taskqueue.Worker | None = None, start_worker: bool = True,
               token: str | None = None, allowed_hosts: set[str] | None = None,
               local_settings_path: Path = LOCAL_SETTINGS) -> FastAPI:
    port = cfg.web["port"]
    token = token or secrets.token_urlsafe(32)
    allowed_hosts = allowed_hosts or {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}
    worker = worker or taskqueue.Worker(cfg)
    tools = _tools()

    @contextmanager
    def open_db():
        conn = db.connect(cfg.db_path)
        try:
            yield conn
        finally:
            conn.close()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        with open_db() as conn:
            app.state.recovery = taskqueue.startup_recovery(conn)
        scheduler = None
        if start_worker:
            worker.start()
            scheduler = autosched.Scheduler(open_db, scheduled_create, sync_fn=sheet_sync)
            scheduler.start()
        app.state.scheduler = scheduler
        yield
        if scheduler:
            scheduler.request_stop()
        worker.request_stop()
        worker.join(timeout=10)

    app = FastAPI(title="Agent Tạo Video", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.token = token
    app.state.worker = worker
    app.state.server = None
    app.state.shutting_down = False
    app.state.recovery = {}

    # ---------- bảo vệ ----------
    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.get("host", "") not in allowed_hosts:
            return JSONResponse({"detail": "Địa chỉ Host không hợp lệ. Mở ứng dụng qua http://127.0.0.1:"
                                           f"{port}"}, status_code=421)
        site = request.headers.get("sec-fetch-site")
        opening_home = request.method == "GET" and request.url.path == "/" \
            and request.headers.get("sec-fetch-mode") == "navigate"
        if site in ("cross-site", "same-site") and not opening_home:
            return JSONResponse({"detail": "Chặn yêu cầu đến từ trang web khác."}, status_code=403)
        if request.method not in SAFE_METHODS:
            origin = request.headers.get("origin")
            if origin and origin not in allowed_origins:
                return JSONResponse({"detail": "Origin không hợp lệ."}, status_code=403)
            if not secrets.compare_digest(request.headers.get("x-app-token", ""), token):
                return JSONResponse({"detail": "Thiếu hoặc sai mã phiên của trang. Tải lại trang."}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/static/"):
            # Luôn hỏi lại máy chủ (dùng ETag) để bản cập nhật giao diện có hiệu lực ngay.
            response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self'; script-src 'self'; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        return response

    def error_json(status: int, message: str):
        return JSONResponse({"detail": redact(message)}, status_code=status)

    @app.exception_handler(AppError)
    async def _app_error(request, exc: AppError):
        return error_json(exc.status, str(exc))

    for kind in (taskqueue.QueueError, jobs.JobError, scenes.SceneError, attempts.AttemptError, sheets.SheetError,
                 genconfig.ConfigError):
        app.add_exception_handler(kind, lambda request, exc: error_json(400, str(exc)))
    app.add_exception_handler(LockBusy, lambda request, exc: error_json(
        409, "Flow đang được điều khiển (một tác vụ đang chạy hoặc cửa sổ đăng nhập đang mở). Thử lại sau. "
             f"Chi tiết: {exc}"))

    # ---------- tiện ích ----------
    def job_dir(job_id: str) -> Path:
        return runner.job_dir(cfg, _check_id(job_id, "Mã công việc"))

    def file_url(job_id: str, path: str | None) -> str | None:
        if not path:
            return None
        base = job_dir(job_id).resolve()
        try:
            rel = Path(path).resolve().relative_to(base)
        except ValueError:
            return None
        return f"/files/{job_id}/{quote(rel.as_posix())}"

    def script_status() -> dict:
        with open_db() as conn:
            return get_script_model(cfg, conn).status()

    def upload_meta(file_id: str) -> dict:
        if not FILE_ID_RE.match(file_id or ""):
            raise AppError("Mã file tải lên không hợp lệ.")
        meta = cfg.data_dir / "uploads" / f"{file_id}.json"
        if not meta.is_file():
            raise AppError("Không thấy file đã tải lên. Hãy tải lại file.")
        info = json.loads(meta.read_text(encoding="utf-8"))
        if info.get("kind") == "image":
            raise AppError("File này là ảnh minh chứng, không dùng làm video nguồn.")
        path = cfg.data_dir / "uploads" / info["stored"]
        if not path.is_file():
            raise AppError("File đã tải lên không còn trên máy. Hãy tải lại.")
        return {"path": path, "name": info.get("name") or "Video tải lên"}

    def image_meta(file_id: str) -> dict:
        if not FILE_ID_RE.match(file_id or ""):
            raise AppError("Mã ảnh tải lên không hợp lệ.")
        meta = cfg.data_dir / "uploads" / f"{file_id}.json"
        if not meta.is_file():
            raise AppError("Không thấy ảnh đã tải lên. Hãy tải lại ảnh.")
        info = json.loads(meta.read_text(encoding="utf-8"))
        path = cfg.data_dir / "uploads" / info["stored"]
        if info.get("kind") != "image" or not path.is_file():
            raise AppError("Ảnh đã tải lên không còn trên máy hoặc không phải ảnh. Hãy tải lại.")
        return {"path": path, "name": info.get("name") or path.name}

    def login_status() -> dict:
        status_file = cfg.data_dir / "flow_inspect" / "session_status.json"
        try:
            data = json.loads(status_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"state": "CHƯA MỞ", "at": None, "window_open": False,
                    "note": "Chưa mở cửa sổ đăng nhập lần nào với thư mục dữ liệu này."}
        state = data.get("state", "")
        with open_db() as conn:
            running = conn.execute("SELECT 1 FROM tasks WHERE kind='flow_login' AND status='RUNNING'").fetchone()
        return {"state": state, "at": data.get("at"), "window_open": bool(running),
                "note": "Trạng thái đọc từ cửa sổ đăng nhập gần nhất; không phải kiểm tra trực tiếp lúc này."}

    def under_lock(action):
        with controller_lock(cfg.data_dir):
            with open_db() as conn:
                notes = taskqueue.recover_under_lock(conn)
                if notes:
                    taskqueue.queue_resumes(conn)
                    taskqueue.set_paused(conn, True, "Phát hiện lần tạo bị gián đoạn: " + "; ".join(notes))
                    raise AppError("Vừa phát hiện lần tạo/công việc bị gián đoạn và đã tạm dừng hàng đợi: "
                                   + "; ".join(notes) + ". Xem lại rồi thử lại.", 409)
                return action(conn)

    def attempt_dict(row) -> dict:
        data = _row(row)
        data["settings"] = json.loads(data.pop("settings_json"))
        for key in ("requested_config_json", "actual_config_json"):
            raw = data.pop(key, None)
            data[key[:-5]] = json.loads(raw) if raw else None
        data["output_url"] = file_url(data["job_id"], data["output_file"])
        data["qc"] = None
        if data["qc_report_path"]:
            try:
                data["qc"] = json.loads(Path(data["qc_report_path"]).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        return data

    def scene_detail(conn, job_id: str, scene: dict, selectors: Selectors) -> dict:
        sid = scene["scene_id"]
        check = runner.latest_check(conn, job_id, sid)
        check_data = None
        if check is not None:
            check_data = _row(check)
            check_data["settings"] = json.loads(check_data.pop("settings_json"))
            check_data["passed_steps"] = json.loads(check_data.pop("passed_steps_json"))
            check_data["screenshot_url"] = file_url(job_id, check_data["screenshot"])
            check_data["problem"] = runner.check_problem(check, selectors, scene)
        open_row = attempts.open_attempt(conn, job_id, sid)
        verified = attempts.verified_attempt(conn, job_id, sid)
        blockers = []
        if check_data is None or check_data["problem"]:
            blockers.append((check_data or {}).get("problem") or "Chưa có lần kiểm tra.")
        if open_row:
            blockers.append(f"Đang có lần tạo {open_row['generation_attempt_id']} ({open_row['status']}).")
        if verified:
            blockers.append("Đã có clip đạt kiểm tra. Bấm 'Bỏ clip này' nếu muốn tạo lại.")
        values = scene["config"]["values"]
        sources = scene["config"]["sources"]
        config = {"line": genconfig.describe(values), "values": values, "sources": sources,
                  "source_text": {k: genconfig.SOURCE_TEXT.get(v, v) for k, v in sources.items()},
                  "overridden": sorted(scene["override"]), "problems": genconfig.problems(conn, values)}
        if check_data is not None:
            for key in ("config_json", "actual_json"):
                raw = check_data.pop(key, None)
                check_data[key[:-5]] = json.loads(raw) if raw else None
        return {**scene, "settings": scenes.settings_of(scene), "gen": config, "check": check_data,
                "open_attempt": attempt_dict(open_row) if open_row else None,
                "verified_attempt": attempt_dict(verified) if verified else None,
                "attempts_used": attempts.attempts_used(conn, job_id, sid),
                "can_generate": not blockers, "generate_blockers": blockers}

    def write_prompt_file(job_id: str, scene: dict):
        folder = storage.ensure_job_dirs(job_dir(job_id)) / "prompts"
        text = scene["prompt"].strip() + "\n\n---\n" + json.dumps(scenes.settings_of(scene), ensure_ascii=False,
                                                                  indent=2) + "\n"
        (folder / f"{scene['scene_id']}.txt").write_text(text, encoding="utf-8")
        history = folder / "history"
        history.mkdir(exist_ok=True)
        (history / f"{scene['scene_id']}_{datetime.now():%Y%m%d-%H%M%S}.txt").write_text(text, encoding="utf-8")

    # ---------- trang ----------
    @app.get("/", response_class=HTMLResponse)
    def index():
        html = (STATIC / "index.html").read_text(encoding="utf-8").replace("__APP_TOKEN__", token)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/api/health")
    def health():
        return {"ok": True, "app": "agent-tao-video", "shutting_down": app.state.shutting_down}

    @app.get("/api/status")
    def status():
        with open_db() as conn:
            counts = {r["status"]: r["n"] for r in conn.execute(
                "SELECT status, COUNT(*) n FROM tasks GROUP BY status")}
            unknown = conn.execute("SELECT COUNT(*) FROM generation_attempts WHERE status='UNKNOWN'").fetchone()[0]
            queue = {"paused": taskqueue.is_paused(conn), "reason": taskqueue.pause_reason(conn),
                     "counts": counts, "unknown_attempts": unknown}
            flow_window = {"mode": window.get_mode(conn), **window.status()}
        data_dir = cfg.data_dir
        return {
            "data_dir": str(data_dir), "free_gb": storage.free_gb(data_dir),
            "on_system_drive": storage.drive_of(data_dir) == storage.system_drive(),
            "queue": queue, "worker": worker.state(), "flow_window": flow_window, "shutting_down": app.state.shutting_down,
            "login": login_status(), "tools": tools, "connector": script_status(),
            "data_flows": DATA_FLOWS, "recovery": app.state.recovery,
            "flow_url": cfg.flow["url"], "limits": cfg.limits,
        }

    # ---------- nguồn ----------
    @app.post("/api/sheet/sync")
    def sheet_sync():
        text = sheets.fetch_csv(cfg.sheet["spreadsheet_id"], cfg.sheet["gid"])
        records = sheets.parse_csv(text)
        with open_db() as conn:
            count = sheets.store(conn, records)
        return {"rows": count, "duplicates": sum(1 for r in records if r["duplicate_of_row"]),
                "missing_links": sum(1 for r in records if not r["video_url"]),
                "views_label": records[0]["views_label"] if records else None}

    # ---------- lịch tự động ----------
    FORM_CARRY = ("custom", "gen_config", "retries", "target_seconds", "tolerance_seconds", "scene_count",
                  "dialogue", "voice", "voice_profile_id", "profile_id", "request")

    def scheduled_create(source: dict, settings: dict, budget: int | None) -> dict:
        with open_db() as conn:
            last = production.form_last(conn) or {}
        data = {k: last[k] for k in FORM_CARRY if last.get(k) is not None}
        with open_db() as conn:
            # có giọng mặc định đã nghe duyệt → đọc lời bằng giọng đó thay cho giọng Flow
            data["dialogue"] = production.preferred_dialogue(conn, cfg, data.get("dialogue"))
        data["source"] = source
        data["credit_budget"] = budget
        if settings.get("request"):
            data["request"] = settings["request"]
        for k in ("profile_id", "dialogue", "voice", "voice_profile_id"):
            if settings.get(k):
                data[k] = settings[k]
        ref = settings.get("reference_image")
        prof = production.profile(data.get("profile_id") or production.DEFAULT_PROFILE)
        if ref and prof["values"].get("style") == production.REFERENCE_STYLE:
            data["reference_image"] = {"file_id": ref["file_id"], "consent": True}
        return start_production(ProductionBody.model_validate(data), remember=False)

    def voice_choices(conn) -> list[dict]:
        return voice_profiles.choices(conn, cfg)

    def schedule_view(conn):
        out = autosched.view(conn)
        last = production.form_last(conn) or {}
        out["form_last"] = {k: last.get(k) for k in ("profile_id", "request", "dialogue", "voice", "voice_profile_id",
                                                     "retries", "target_seconds", "scene_count", "custom")}
        out["form_last"]["dialogue"] = production.preferred_dialogue(conn, cfg, last.get("dialogue"))
        out["voice_profiles"] = voice_choices(conn)
        out["profiles"] = [{"id": p["id"], "name": p.get("name") or p["id"],
                            "face": p["values"].get("style") == production.REFERENCE_STYLE}
                           for p in production.PROFILES]
        out["voices"] = [{"id": v["id"], "name": v["name"]} for v in production.VOICES]
        out["dialogue_modes"] = production.DIALOGUE_MODES
        out["running"] = bool(getattr(app.state, "scheduler", None))
        return out

    @app.get("/api/schedule")
    def schedule_get():
        with open_db() as conn:
            return schedule_view(conn)

    @app.post("/api/schedule")
    def schedule_save(body: dict):
        if body.get("profile_id"):
            prof = production.profile(body["profile_id"])
            if body.get("reference_image") and prof["values"].get("style") != production.REFERENCE_STYLE:
                raise AppError("Hồ sơ sản xuất đã chọn không dùng ảnh gương mặt tham chiếu.")
        ref = body.get("reference_image")
        if ref:
            if not isinstance(ref, dict):
                raise AppError("Ảnh gương mặt không hợp lệ.")
            ref["name"] = image_meta(str(ref.get("file_id") or ""))["name"]
        for k, allowed in (("dialogue", {m["id"] for m in production.DIALOGUE_MODES}),
                           ("voice", {v["id"] for v in production.VOICES})):
            if body.get(k) and body[k] not in allowed:
                raise AppError("Giá trị không hợp lệ: " + k)
        with open_db() as conn:
            chosen = body.get("voice_profile_id")
            if chosen and chosen not in {v["id"] for v in voice_choices(conn)}:
                raise AppError("Hồ sơ giọng đã chọn không còn dùng được (chưa duyệt, đã lưu trữ hoặc đã xóa).")
            try:
                autosched.save(conn, body)
            except autosched.ScheduleError as exc:
                raise AppError(str(exc)) from exc
            db.log_event(conn, "schedule_saved", detail="Lưu lịch tự động tạo video")
            return schedule_view(conn)

    @app.post("/api/schedule/run-now")
    def schedule_run_now():
        with open_db() as conn:
            entry = autosched.run(conn, scheduled_create, trigger="manual", sync_fn=sheet_sync)
            return {"entry": entry, **schedule_view(conn)}

    @app.get("/api/sources")
    def sources(search: str = "", category: str = ""):
        with open_db() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM source_videos ORDER BY row_number")]
        categories = sorted({r["category"] for r in rows if r["category"]})
        needle = search.casefold().strip()
        shown = [r for r in rows
                 if (not category or r["category"] == category)
                 and (not needle or needle in f"{r['stt']} {r['recipe_name']} {r['channel']}".casefold())]
        return {"rows": shown, "total": len(rows), "categories": categories,
                "synced_at": rows[0]["synced_at"] if rows else None,
                "views_note": "Lượt xem là số ghi trong Sheet tại thời điểm nhập, không phải lượt xem hiện tại."}

    # ---------- công việc ----------
    @app.get("/api/jobs")
    def list_jobs():
        with open_db() as conn:
            out = []
            for row in conn.execute("SELECT * FROM jobs WHERE deleted_at IS NULL ORDER BY created_at DESC"):
                job = dict(row)
                job["credits_committed"] = attempts.credits_committed(conn, job["job_id"])
                job["scene_count"] = conn.execute("SELECT COUNT(*) FROM scenes WHERE job_id=?",
                                                  (job["job_id"],)).fetchone()[0]
                job.pop("production_json", None)
                job.pop("profile_json", None)
                if row["auto"]:
                    job["progress_label"] = production.progress_label(conn, row)
                f = friendly(row["error_code"], row["error_message"] or "", row["current_step"]) \
                    if row["status"] == "NEEDS_USER" else None
                job["friendly_title"] = f["title"] if f else None
                out.append(job)
        return {"jobs": out}

    @app.post("/api/jobs")
    def create_job(body: JobBody):
        with open_db() as conn:
            if body.custom:
                if body.gen_config is None:
                    raise AppError("Chọn 'Dùng cấu hình riêng' thì cần điền cấu hình.")
                snapshot = genconfig.normalize(body.gen_config, complete=True)
                genconfig.require_valid(conn, snapshot)
            else:
                snapshot = genconfig.get_default(conn, cfg)["values"]
            job_id = jobs.create_job_from_source(conn, cfg.limits, body.stt.strip(), body.request.strip(),
                                                 gen_config=snapshot, custom=body.custom)
            source = conn.execute("SELECT * FROM source_videos WHERE stt=?", (body.stt.strip(),)).fetchone()
        folder = storage.ensure_job_dirs(job_dir(job_id))
        (folder / "source" / "source.json").write_text(json.dumps(
            {**dict(source), "note": "Thông tin lấy từ Sheet. Ứng dụng chưa tải hay phân tích video TikTok.",
             "transformation_request": body.request.strip()}, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"job_id": job_id}

    @app.post("/api/jobs/flow-test")
    def flow_test_job():
        with open_db() as conn:
            job_id, scene_id = runner.ensure_test_job(cfg, conn)
            scene = scenes.get_scene(conn, job_id, scene_id)
        storage.ensure_job_dirs(job_dir(job_id))
        if not (job_dir(job_id) / "prompts" / f"{scene_id}.txt").exists():
            write_prompt_file(job_id, scene)
        return {"job_id": job_id, "scene_id": scene_id}

    @app.get("/api/jobs/{job_id}")
    def job_detail(job_id: str):
        _check_id(job_id, "Mã công việc")
        selectors = Selectors(cfg.path(cfg.flow["selectors_file"]))
        with open_db() as conn:
            row = jobs.get_job(conn, job_id)
            if row["deleted_at"]:
                raise AppError("Mục này đã chuyển vào thùng rác (data/trash).", 404)
            job = _row(row)
            job["user_action"] = USER_ACTIONS.get(job["error_code"] or "", "")
            for key in ("production_json", "profile_json"):
                job.pop(key, None)
            extra = {"friendly_error": friendly(row["error_code"], row["error_message"] or "", row["current_step"])
                     if row["status"] in ("NEEDS_USER", "FAILED") else None,
                     "review": {"status": row["review_status"], "note": row["review_note"]},
                     "production": None, "readiness": None, "final": None, "profile": None, "source": None}
            if row["auto"]:
                gen = json.loads(row["gen_config_json"]) if row["gen_config_json"] else {}
                extra["production"] = production.view(cfg, conn, row, file_url)
                extra["source"] = extra["production"]["source"]
                extra["readiness"] = production.readiness(cfg, conn, row, get_script_model(cfg, conn).status(),
                                                          genconfig.problems(conn, gen) if gen else None)
                extra["final"] = production.final_view(cfg, row, file_url)
                extra["profile"] = production.profile_of(row)
            raw = job.pop("gen_config_json", None)
            job["gen_config"] = json.loads(raw) if raw else None
            job["gen_config_line"] = genconfig.describe(job["gen_config"]) if job["gen_config"] else None
            job["gen_config_custom"] = bool(job.get("gen_config_custom"))
            scene_list = [scene_detail(conn, job_id, s, selectors) for s in scenes.list_scenes(conn, job_id)]
            all_attempts = [attempt_dict(r) for r in conn.execute(
                "SELECT * FROM generation_attempts WHERE job_id=? ORDER BY created_at DESC", (job_id,))]
            tasks = taskqueue.list_tasks(conn, 30, job_id)
            for t in tasks:
                t["log"] = t["log"][-4000:]
            credits = attempts.credits_committed(conn, job_id)
        return {"job": job, "scenes": scene_list, "attempts": all_attempts, "tasks": tasks,
                "credits_committed": credits, "folder": str(job_dir(job_id)),
                "check_max_age_minutes": runner.CHECK_MAX_AGE_MINUTES, **extra}

    # ---------- sản xuất tự động ----------
    @app.get("/api/production/items")
    def production_items(bucket: str = "all"):
        """Bảng "Mục sản xuất video": mỗi công việc một dòng; lỗi một dòng không làm ẩn các dòng khác."""
        items, counts = [], {"all": 0, "processing": 0, "review": 0, "intervention": 0, "approved": 0}
        with open_db() as conn:
            for row in conn.execute("SELECT * FROM jobs WHERE auto=1 AND deleted_at IS NULL "
                                    "ORDER BY created_at DESC").fetchall():
                try:
                    item = production.list_item(cfg, conn, row, file_url)
                except Exception as exc:   # noqa: BLE001 — dữ liệu hỏng ở một công việc không chặn cả bảng
                    item = {"job_id": row["job_id"], "name": row["recipe_name"] or row["job_id"],
                            "status": row["status"], "bucket": "intervention", "stage": "Không đọc được tiến độ",
                            "actions": ["detail"], "updated_at": row["updated_at"],
                            "error": {"title": "Không đọc được dữ liệu công việc", "code": type(exc).__name__}}
                counts["all"] += 1
                if item["bucket"] in counts:
                    counts[item["bucket"]] += 1
                if bucket == "all" or item["bucket"] == bucket:
                    items.append(item)
        return {"items": items, "counts": counts}

    @app.get("/api/production/form")
    def production_form():
        with open_db() as conn:
            gen = gen_config_view(conn)
            model = get_script_model(cfg, conn).status()
            last = production.form_last(conn)
            voice_list = voice_choices(conn)
            dialogue = production.preferred_dialogue(conn, cfg, None)
            if last and last.get("dialogue") in (None, "ai"):
                # giọng mặc định đã nghe duyệt thay giọng Flow cho video mới (anh vẫn đổi lại được trên biểu mẫu)
                last = dict(last, dialogue=production.preferred_dialogue(conn, cfg, last.get("dialogue")))
        return {"last": last, "profiles": production.PROFILES, "gen_config": gen, "script_model": model,
                "voice_profiles": voice_list,
                "dialogue_modes": production.DIALOGUE_MODES,
                "voices": [{"id": v["id"], "name": v["name"]} for v in production.VOICES],
                "defaults": {"credit_budget": None, "retries": 1, "profile_id": production.DEFAULT_PROFILE,
                             "dialogue": dialogue, "voice": production.DEFAULT_VOICE,
                             "target_seconds": None, "tolerance_seconds": production.DEFAULT_TOLERANCE, "scene_count": None,
                             "budget_note": "Để trống = chưa cấp: ứng dụng chạy tới lần kiểm tra trên Flow "
                                            "(không tốn credit) rồi dừng để anh cấp ngân sách."}}

    @app.post("/api/uploads")
    async def upload_source(file: UploadFile = File(...)):
        name = Path(file.filename or "video").name
        suffix = Path(name).suffix.lower()
        if suffix not in UPLOAD_SUFFIXES:
            raise AppError("Chỉ nhận file video " + ", ".join(sorted(UPLOAD_SUFFIXES)) + ".")
        folder = cfg.data_dir / "uploads"
        folder.mkdir(parents=True, exist_ok=True)
        file_id = f"upl_{uuid.uuid4().hex[:12]}"
        stored = f"{file_id}{suffix}"
        size = 0
        with open(folder / stored, "wb") as fh:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    break
                fh.write(chunk)
        if size > MAX_UPLOAD_BYTES or size == 0:
            (folder / stored).unlink(missing_ok=True)
            raise AppError("File lớn hơn 4 GB." if size else "File rỗng.")
        (folder / f"{file_id}.json").write_text(json.dumps(
            {"file_id": file_id, "name": name, "stored": stored, "size": size, "at": db.now()}, ensure_ascii=False),
            encoding="utf-8")
        return {"file_id": file_id, "name": name, "size": size}

    @app.post("/api/uploads/image")
    async def upload_image(file: UploadFile = File(...)):
        """Ảnh minh chứng: chỉ JPG/PNG/WEBP thật (kiểm tra nội dung file), tối đa 20 MB."""
        name = Path(file.filename or "anh").name
        head = await file.read(16)
        ext = proof.sniff(head)
        if not ext:
            raise AppError("Chỉ nhận ảnh JPG, PNG hoặc WEBP.")
        folder = cfg.data_dir / "uploads"
        folder.mkdir(parents=True, exist_ok=True)
        file_id = f"upl_{uuid.uuid4().hex[:12]}"
        stored = f"{file_id}{ext}"
        size = len(head)
        with open(folder / stored, "wb") as fh:
            fh.write(head)
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > proof.MAX_IMAGE_BYTES:
                    break
                fh.write(chunk)
        if size > proof.MAX_IMAGE_BYTES:
            (folder / stored).unlink(missing_ok=True)
            raise AppError("Ảnh lớn hơn 20 MB.")
        (folder / f"{file_id}.json").write_text(json.dumps(
            {"file_id": file_id, "name": name, "stored": stored, "size": size, "at": db.now(), "kind": "image"},
            ensure_ascii=False), encoding="utf-8")
        return {"file_id": file_id, "name": name, "size": size}

    @app.post("/api/production/start")
    def production_start(body: ProductionBody):
        return start_production(body)

    def start_production(body: ProductionBody, remember: bool = True) -> dict:
        """Tạo công việc sản xuất (dùng chung cho nút 'Tạo video' và lịch tự động)."""
        src = body.source
        if src.kind == "sheet":
            if not (src.stt or "").strip():
                raise AppError("Chọn video nguồn trong Sheet.")
            source = {"kind": "sheet", "stt": src.stt.strip()}
        elif src.kind == "link":
            source = {"kind": "link", "url": (src.url or "").strip(), "name": src.name}
        else:
            meta = upload_meta(src.file_id or "")
            source = {"kind": "file", "path": str(meta["path"]), "name": src.name or meta["name"]}
        prof = production.profile(body.profile_id)
        for item in body.proof_images:   # kiểm tra ảnh trước khi tạo công việc
            image_meta(item.file_id)
        face = None
        if body.reference_image:
            if prof["values"].get("style") != production.REFERENCE_STYLE:
                raise AppError("Hồ sơ sản xuất đã chọn không dùng ảnh gương mặt tham chiếu.")
            if not body.reference_image.consent:
                raise AppError("Cần xác nhận anh có quyền dùng hình ảnh người trong ảnh gương mặt.")
            face = image_meta(body.reference_image.file_id)
        with open_db() as conn:
            if body.custom:
                if body.gen_config is None:
                    raise AppError("Chọn 'Dùng cấu hình riêng' thì cần điền cấu hình.")
                snapshot = genconfig.normalize(body.gen_config, complete=True)
                genconfig.require_valid(conn, snapshot)
            else:
                snapshot = genconfig.get_default(conn, cfg)["values"]
            snapshot = dict(snapshot, retries=body.retries)   # số lần thử lại ở ô riêng của biểu mẫu là giá trị dùng
            if body.dialogue == "voiceover":
                # giọng chọn (hoặc mặc định) hỏng → báo ngay, không tạo công việc; chưa có mặc định thì bước đọc lời
                # sẽ dừng và báo, không tự lấy giọng khác
                voice_profiles.snapshot(conn, cfg, body.voice_profile_id)
            job_id = jobs.create_production_job(conn, cfg.limits, source=source, request=body.request.strip(),
                                                profile=prof, gen_config=snapshot, custom=body.custom,
                                                credit_budget=body.credit_budget, retries=body.retries)
            production.set_duration_request(conn, job_id, target_seconds=body.target_seconds,
                                            tolerance_seconds=body.tolerance_seconds, scene_count=body.scene_count)
            production.set_dialogue_request(conn, job_id, mode=body.dialogue, voice=body.voice,
                                            voice_profile_id=body.voice_profile_id)
            if body.dialogue == "voiceover":
                production.take_voice_snapshot(cfg, conn, job_id)   # đổi mặc định sau này không ảnh hưởng
            if remember:
                production.remember_form(conn, body.model_dump(exclude={"proof_images", "reference_image"}))
            storage.ensure_job_dirs(job_dir(job_id))
            if body.proof_images:
                production.set_proof_images(cfg, conn, job_id, [i.model_dump() for i in body.proof_images],
                                            image_meta)
            if face:
                production.upload_reference(cfg, conn, job_id, face["path"], face["name"], True)
            jobs.set_status(conn, job_id, "READY", step="Đang chờ tới lượt")
            task_id = taskqueue.enqueue(conn, "production_run", job_id=job_id)
        return {"job_id": job_id, "task_id": task_id}

    def production_job(conn, job_id: str):
        _check_id(job_id, "Mã công việc")
        row = jobs.get_job(conn, job_id)
        if not row["auto"]:
            raise AppError("Công việc này không phải sản xuất tự động.")
        if row["deleted_at"]:
            raise AppError("Mục này đã chuyển vào thùng rác.", 404)
        return row

    @app.post("/api/jobs/{job_id}/delete")
    def production_delete(job_id: str, body: DeleteBody):
        """Xoá khỏi danh sách = chuyển thư mục vào data/trash (không xoá vĩnh viễn). Cần xác nhận."""
        if not body.confirm:
            raise AppError("Cần xác nhận trước khi xoá.")
        with open_db() as conn:
            production_job(conn, job_id)
            try:
                return trash.delete_job(cfg, conn, job_id)
            except trash.TrashError as exc:
                raise AppError(str(exc)) from exc

    @app.post("/api/jobs/{job_id}/start")
    def production_job_start(job_id: str, body: JobStartBody):
        with open_db() as conn:
            row = production_job(conn, job_id)
            if row["status"] in ("REVIEW", "APPROVED", "REJECTED", "CANCELLED"):
                raise AppError("Công việc đã xong phần sản xuất; không chạy lại.")
            if row["status"] == "RUNNING":
                raise AppError("Công việc đang chạy.")
            if body.request is not None or body.profile_id is not None:
                if attempts.attempts_used(conn, job_id):
                    raise AppError("Đã có lần tạo trên Flow: không đổi yêu cầu/hồ sơ nữa (tạo bản sửa sau khi duyệt).")
                if body.request is not None:
                    conn.execute("UPDATE jobs SET transformation_request=? WHERE job_id=?",
                                 (body.request.strip(), job_id))
                if body.profile_id is not None:
                    prof = production.profile(body.profile_id)
                    conn.execute("UPDATE jobs SET production_profile_id=?, profile_json=? WHERE job_id=?",
                                 (prof["id"], json.dumps(prof, ensure_ascii=False, sort_keys=True), job_id))
                production.reset_content(conn, job_id)
            if body.file_id:
                meta = upload_meta(body.file_id)
                conn.execute("UPDATE jobs SET source_file=? WHERE job_id=?", (str(meta["path"]), job_id))
                if row["source_kind"] == "file":
                    conn.execute("UPDATE jobs SET recipe_name=? WHERE job_id=?", (meta["name"], job_id))
            production.grant(conn, job_id, credit_budget=body.credit_budget, retries=body.retries)
            production.clear_pause(conn, job_id)
            if row["status"] != "READY":
                jobs.set_status(conn, job_id, "READY", step="Đang chờ tới lượt")
            task_id = taskqueue.enqueue(conn, "production_run", job_id=job_id)
        return {"task_id": task_id}

    @app.post("/api/jobs/{job_id}/pause")
    def production_pause(job_id: str):
        with open_db() as conn:
            production_job(conn, job_id)
            state = production.request_pause(conn, job_id)
        return {"ok": True, "state": state}

    @app.post("/api/jobs/{job_id}/resume")
    def production_resume(job_id: str):
        with open_db() as conn:
            row = production_job(conn, job_id)
            if row["status"] in ("REVIEW", "APPROVED", "REJECTED", "CANCELLED", "RUNNING"):
                raise AppError("Không có gì để chạy tiếp.")
            production.clear_pause(conn, job_id)
            if row["status"] != "READY":
                jobs.set_status(conn, job_id, "READY", step="Đang chờ tới lượt")
            task_id = taskqueue.enqueue(conn, "production_run", job_id=job_id)
        return {"task_id": task_id}

    @app.post("/api/jobs/{job_id}/reference")
    def production_reference(job_id: str, body: ReferenceBody):
        """Chọn khung hình gốc làm ảnh người tham chiếu (kèm xác nhận quyền dùng hình ảnh). Không tốn credit."""
        with open_db() as conn:
            production_job(conn, _check_id(job_id, "Mã công việc"))
            ref = production.choose_reference(cfg, conn, job_id, body.frame_index, body.consent)
        return {"ok": True, "frame_index": ref["frame_index"]}

    @app.post("/api/jobs/{job_id}/reference/image")
    def production_reference_image(job_id: str, body: FaceImage):
        """Dùng ảnh gương mặt anh tải lên làm ảnh người tham chiếu (kèm xác nhận quyền dùng hình ảnh). Không tốn credit."""
        with open_db() as conn:
            production_job(conn, _check_id(job_id, "Mã công việc"))
            face = image_meta(body.file_id)
            ref = production.upload_reference(cfg, conn, job_id, face["path"], face["name"], body.consent)
        return {"ok": True, "name": ref["name"]}

    @app.post("/api/jobs/{job_id}/proof")
    def production_proof(job_id: str, body: ProofBody):
        """Sửa danh sách ảnh minh chứng (thêm/gỡ/ghi chú/chọn cảnh). Không tốn credit."""
        with open_db() as conn:
            production_job(conn, job_id)
            for item in body.items:
                if not item.id and not item.file_id:
                    raise AppError("Mỗi ảnh cần mã ảnh cũ hoặc mã file vừa tải lên.")
            out = production.set_proof_images(cfg, conn, job_id, [i.model_dump() for i in body.items], image_meta)
        return {"ok": True, "count": len(out)}

    @app.post("/api/jobs/{job_id}/voice")
    def production_job_voice(job_id: str, body: JobVoiceBody):
        """Đổi giọng riêng của một công việc đang dừng (người dùng chủ động chọn). Không tốn credit."""
        with open_db() as conn:
            production_job(conn, _check_id(job_id, "Mã công việc"))
            return production.change_job_voice(cfg, conn, job_id, body.voice_profile_id)

    @app.post("/api/jobs/{job_id}/reassemble")
    def production_reassemble(job_id: str):
        """Dựng lại video cuối từ clip đã tải: không mở Flow, không tốn credit, giữ bản cũ."""
        with open_db() as conn:
            production_job(conn, _check_id(job_id, "Mã công việc"))
            return production.reassemble(cfg, conn, job_id)

    @app.post("/api/jobs/{job_id}/voice-redo")
    def production_voice_redo(job_id: str, body: VoiceRedoBody):
        """Tạo lại trên Flow các cảnh bị gắn 'Giọng khác' (TỐN CREDIT; phải gửi kèm số credit đã xác nhận)."""
        with open_db() as conn:
            production_job(conn, _check_id(job_id, "Mã công việc"))
            try:
                out = production.voice_redo(cfg, conn, job_id, only=body.scenes, confirm_credits=body.confirm_credits)
            except jobs.JobError as exc:
                raise AppError(str(exc)) from exc
            out["task_id"] = taskqueue.enqueue(conn, "production_run", job_id=job_id)
        return out

    @app.post("/api/jobs/{job_id}/scenes/{scene_id}/revise")
    def production_scene_revise(job_id: str, scene_id: str, body: SceneReviseBody):
        """AI viết lại prompt của MỘT cảnh theo yêu cầu (xem trước; không lưu, không tốn credit)."""
        from ..connectors.base import ConnectorError, ConnectorNotConfigured
        with open_db() as conn:
            production_job(conn, _check_id(job_id, "Mã công việc"))
            _check_id(scene_id, "Mã cảnh")
            model = get_script_model(cfg, conn)
            try:
                return production.revise_scene(cfg, conn, job_id, scene_id, body.instruction, model)
            except jobs.JobError as exc:
                raise AppError(str(exc)) from exc
            except ConnectorNotConfigured as exc:
                raise AppError(str(exc), 409) from exc
            except ConnectorError as exc:
                raise AppError(str(exc), 502) from exc

    @app.post("/api/jobs/{job_id}/scenes/{scene_id}/redo")
    def production_scene_redo(job_id: str, scene_id: str, body: SceneRedoBody):
        """Lưu prompt mới và tạo lại CHỈ cảnh này trên Flow (TỐN CREDIT; phải kèm số credit đã xác nhận)."""
        with open_db() as conn:
            production_job(conn, _check_id(job_id, "Mã công việc"))
            _check_id(scene_id, "Mã cảnh")
            try:
                out = production.scene_redo(cfg, conn, job_id, scene_id, prompt=body.prompt,
                                            instruction=body.instruction, confirm_credits=body.confirm_credits)
            except jobs.JobError as exc:
                raise AppError(str(exc)) from exc
            out["task_id"] = taskqueue.enqueue(conn, "production_run", job_id=job_id)
        return out

    @app.post("/api/jobs/{job_id}/review")
    def production_review(job_id: str, body: ReviewBody):
        with open_db() as conn:
            production_job(conn, job_id)
            return production.review(cfg, conn, job_id, body.decision, body.note)

    @app.get("/api/jobs/{job_id}/final.mp4")
    def final_download(job_id: str):
        with open_db() as conn:
            row = jobs.get_job(conn, _check_id(job_id, "Mã công việc"))
        target = storage.safe_child(job_dir(job_id), "final/final.mp4")
        if not row["final_video_path"] or target is None or not target.is_file():
            raise HTTPException(404, "Chưa có video cuối")
        name = re.sub(r"[^\w\-]+", "_", row["recipe_name"] or "video").strip("_") or "video"
        return FileResponse(target, filename=f"{name}_{job_id}.mp4", media_type="video/mp4")

    @app.post("/api/jobs/{job_id}/recheck-flow")
    def recheck_flow(job_id: str):
        """Kiểm tra lại trên Flow (không tốn credit) cho cảnh đầu tiên chưa có clip đạt."""
        with open_db() as conn:
            _check_id(job_id, "Mã công việc")
            jobs.get_job(conn, job_id)
            pending = [s for s in scenes.list_scenes(conn, job_id)
                       if not attempts.verified_attempt(conn, job_id, s["scene_id"])]
            if not pending:
                raise AppError("Mọi cảnh đều đã có clip đạt kiểm tra.")
            task_id = taskqueue.enqueue(conn, "flow_check", job_id=job_id, scene_id=pending[0]["scene_id"])
        return {"task_id": task_id, "scene_id": pending[0]["scene_id"]}

    @app.get("/api/settings/script-model")
    def get_script_model_view():
        clear_ollama_status()      # trang cài đặt luôn kiểm tra lại (vd. anh vừa mở Ollama)
        return {"status": script_status(), "providers": [
            {"id": "ollama", "name": "Ollama (chạy trên máy này)", "sends_to": "Không ra Internet"},
            {"id": "anthropic", "name": "Claude (Anthropic)", "sends_to": "Gửi bằng chứng + yêu cầu tới Anthropic; "
                                                                          "cần biến môi trường ANTHROPIC_API_KEY"}]}

    @app.post("/api/settings/script-model")
    def save_script_model(body: ScriptModelBody):
        with open_db() as conn:
            try:
                set_script_model(conn, body.provider, body.model)
            except ValueError as exc:
                raise AppError(str(exc)) from exc
        clear_ollama_status()
        return {"status": script_status()}

    # ---------- thư viện prompt (AI học theo) ----------
    @app.get("/api/prompt-library")
    def prompt_library_get():
        with open_db() as conn:
            return prompt_library.summary(conn)

    @app.post("/api/prompt-library")
    def prompt_library_save(body: PromptItemBody):
        with open_db() as conn:
            try:
                item = prompt_library.save_item(conn, item_id=body.id, title=body.title, kind=body.kind,
                                                content=body.content, enabled=body.enabled)
            except prompt_library.LibraryError as exc:
                raise AppError(str(exc)) from exc
            db.log_event(conn, "prompt_library_saved", detail=f"{body.kind}: {item['title']}")
            return {"item": item, **prompt_library.summary(conn)}

    @app.post("/api/prompt-library/{item_id}/enabled")
    def prompt_library_enable(item_id: str, body: PromptToggleBody):
        _check_id(item_id, "mã mục")
        with open_db() as conn:
            try:
                prompt_library.set_enabled(conn, item_id, body.enabled)
            except prompt_library.LibraryError as exc:
                raise AppError(str(exc), 404) from exc
            return prompt_library.summary(conn)

    @app.post("/api/prompt-library/{item_id}/delete")
    def prompt_library_delete(item_id: str):
        _check_id(item_id, "mã mục")
        with open_db() as conn:
            try:
                prompt_library.delete_item(conn, item_id)
            except prompt_library.LibraryError as exc:
                raise AppError(str(exc), 404) from exc
            db.log_event(conn, "prompt_library_deleted", detail=item_id)
            return prompt_library.summary(conn)

    @app.post("/api/prompt-library/rewrite")
    def prompt_library_rewrite(body: PromptRewriteBody):
        from ..connectors.base import ConnectorError, ConnectorNotConfigured
        with open_db() as conn:
            model = get_script_model(cfg, conn)
            try:
                return prompt_library.rewrite(conn, model, body.text, body.instruction)
            except prompt_library.LibraryError as exc:
                raise AppError(str(exc)) from exc
            except ConnectorNotConfigured as exc:
                raise AppError(str(exc), 409) from exc
            except ConnectorError as exc:
                raise AppError(str(exc), 502) from exc

    @app.post("/api/jobs/{job_id}/scenes")
    def save_scene(job_id: str, body: SceneBody):
        _check_id(job_id, "Mã công việc")
        scene = {k: v for k, v in body.model_dump().items() if v is not None}
        scene["prompt"] = scene["prompt"].strip()
        if not scene["prompt"]:
            raise AppError("Prompt trống.")
        flat = [k for k in genconfig.FLOW_KEYS if k in scene]
        with open_db() as conn:
            job = jobs.get_job(conn, job_id)
            if job["status"] == "CANCELLED":
                raise AppError("Công việc đã hủy.")
            existing = conn.execute("SELECT position FROM scenes WHERE job_id=? AND scene_id=?",
                                    (job_id, body.scene_id)).fetchone()
            if existing and attempts.open_attempt(conn, job_id, body.scene_id):
                raise AppError("Cảnh đang có lần tạo chưa xong; không sửa lúc này.")
            position = existing["position"] if existing else (conn.execute(
                "SELECT COALESCE(MAX(position),0)+1 FROM scenes WHERE job_id=?", (job_id,)).fetchone()[0])
            override = scene.pop("override", None)
            if override is None and not flat:
                if existing:
                    override = scenes.get_scene(conn, job_id, body.scene_id)["override"]   # chỉ sửa prompt
                elif job["gen_config_json"] is None:
                    # Công việc cũ (chưa có bản chụp cấu hình): cảnh mới lấy mặc định hệ thống hiện tại.
                    scene = {**genconfig.flow_settings(genconfig.get_default(conn, cfg)["values"]), **scene}
                else:
                    override = {}
            scenes.upsert_scene(conn, job_id, scene, position, override=override)
            scene = scenes.get_scene(conn, job_id, body.scene_id)
        write_prompt_file(job_id, scene)
        return {"ok": True, "scene_id": body.scene_id,
                "note": "Đã lưu. Cần chạy lại kiểm tra (không tốn credit) trước khi tạo."}

    @app.post("/api/jobs/{job_id}/scenes/{scene_id}/override")
    def scene_override(job_id: str, scene_id: str, body: OverrideBody):
        """Ghi đè cấu hình cho riêng cảnh này; override={} = quay lại kế thừa."""
        _check_id(job_id), _check_id(scene_id)
        with open_db() as conn:
            found = scenes.set_override(conn, job_id, scene_id, body.override, prompt=body.prompt)
            scene = scenes.get_scene(conn, job_id, scene_id)
        write_prompt_file(job_id, scene)
        return {"ok": True, "line": genconfig.describe(scene["config"]["values"]), **found,
                "note": "Đã lưu. Lần kiểm tra cũ hết hiệu lực; cần kiểm tra lại (không tốn credit) trước khi tạo."}

    @app.post("/api/jobs/{job_id}/config")
    def job_config(job_id: str, body: JobConfigBody):
        """Áp dụng cấu hình mới cho công việc đã có: chỉ cảnh chưa gửi đổi; cảnh đã có clip/đang tạo giữ nguyên."""
        _check_id(job_id, "Mã công việc")
        with open_db() as conn:
            jobs.get_job(conn, job_id)
            out = scenes.apply_job_config(conn, job_id, body.values, custom=body.custom)
            for scene in scenes.list_scenes(conn, job_id):
                if scene["scene_id"] in out["changed"]:
                    write_prompt_file(job_id, scene)
        return {"ok": True, **out}

    @app.post("/api/jobs/{job_id}/scenes/{scene_id}/check")
    def queue_check(job_id: str, scene_id: str):
        _check_id(job_id), _check_id(scene_id)
        with open_db() as conn:
            scenes.get_scene(conn, job_id, scene_id)
            task_id = taskqueue.enqueue(conn, "flow_check", job_id=job_id, scene_id=scene_id)
        return {"task_id": task_id}

    @app.post("/api/jobs/{job_id}/scenes/{scene_id}/generate")
    def queue_generate(job_id: str, scene_id: str, body: GenerateBody):
        _check_id(job_id), _check_id(scene_id)
        if not body.confirm:
            raise AppError("Cần đánh dấu xác nhận đồng ý dùng credit.")
        selectors = Selectors(cfg.path(cfg.flow["selectors_file"]))
        with open_db() as conn:
            scene = scenes.get_scene(conn, job_id, scene_id)
            detail = scene_detail(conn, job_id, scene, selectors)
            if not detail["can_generate"]:
                raise AppError(" ".join(detail["generate_blockers"]))
            check = detail["check"]
            if check["check_id"] != body.approved_check_id:
                raise AppError(USER_ACTIONS["CHECK_MISMATCH"])
            assume = None
            if check["credit_cost"] is None:
                if body.assume_cost is None:
                    raise AppError("Lần kiểm tra không đọc được chi phí. Xem ảnh chụp/Flow rồi nhập chi phí bạn thấy.")
                assume = body.assume_cost
            cost = check["credit_cost"] if check["credit_cost"] is not None else assume
            if cost > body.allow_credits:
                raise AppError(f"Chi phí {cost} credit lớn hơn mức bạn cho phép ({body.allow_credits}).")
            task_id = taskqueue.enqueue(conn, "flow_generate", job_id=job_id, scene_id=scene_id, params={
                "allow_credits": body.allow_credits, "approved_check_id": body.approved_check_id,
                "assume_cost": assume})
        return {"task_id": task_id}

    @app.post("/api/jobs/{job_id}/scenes/{scene_id}/import")
    async def import_clip(job_id: str, scene_id: str, request: Request, filename: str, credits: int = 0,
                          attempt_id: str | None = None):
        _check_id(job_id), _check_id(scene_id)
        if attempt_id:
            _check_id(attempt_id, "Mã lần tạo")
        suffix = Path(filename).suffix.lower()
        if suffix not in VIDEO_SUFFIXES:
            raise AppError("Chỉ nhận .mp4, .webm hoặc .mov.")
        if credits < 0:
            raise AppError("Số credit không hợp lệ.")
        with open_db() as conn:
            scenes.get_scene(conn, job_id, scene_id)
            if attempt_id is None and attempts.verified_attempt(conn, job_id, scene_id):
                raise AppError("Cảnh đã có clip đạt kiểm tra. Bấm 'Bỏ clip này' trước khi nhập clip khác.")
        uploads = cfg.data_dir / "tmp_uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        temp = uploads / f"upload_{uuid.uuid4().hex[:10]}{suffix}"
        size = 0
        with open(temp, "wb") as fh:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    fh.close()
                    temp.unlink(missing_ok=True)
                    raise AppError("File lớn hơn 4 GB.")
                fh.write(chunk)
        if size == 0:
            temp.unlink(missing_ok=True)
            raise AppError("File rỗng.")

        def action(conn):
            scenes.get_scene(conn, job_id, scene_id)
            if attempt_id is None and attempts.verified_attempt(conn, job_id, scene_id):
                raise AppError("Cảnh đã có clip đạt kiểm tra. Bấm 'Bỏ clip này' trước khi nhập clip khác.")
            if attempt_id and attempts.get_attempt(conn, attempt_id)["job_id"] != job_id:
                raise AppError("Lần tạo không thuộc công việc này.")
            lines = []
            report = runner.import_clip(cfg, conn, temp, job_id=job_id, scene_id=scene_id, attempt_id=attempt_id,
                                        credits=credits, log=lines.append)
            if report is None:
                raise AppError(" ".join(lines) or "Không nhập được file.")
            return report

        try:
            report = await run_in_threadpool(under_lock, action)
        except (AppError, LockBusy, attempts.AttemptError, scenes.SceneError):
            temp.unlink(missing_ok=True)   # bị từ chối trước khi chép: bỏ bản tạm (file gốc của bạn vẫn còn)
            raise
        temp.unlink(missing_ok=True)   # bản sao tạm do ứng dụng tạo khi tải lên; file trong job vẫn giữ
        return {"report": report}

    # ---------- lần tạo ----------
    @app.post("/api/attempts/{attempt_id}/resolve")
    def resolve(attempt_id: str, body: ResolveBody):
        _check_id(attempt_id, "Mã lần tạo")
        if body.outcome not in attempts.RESOLUTIONS:
            raise AppError("Kết quả không hợp lệ.")

        def action(conn):
            attempts.resolve_unknown(conn, attempt_id, body.outcome)
            if body.outcome in ("submitted", "ready"):
                row = attempts.get_attempt(conn, attempt_id)
                try:
                    taskqueue.enqueue(conn, "flow_resume", job_id=row["job_id"], scene_id=row["scene_id"],
                                      attempt_id=attempt_id)
                except taskqueue.QueueError:
                    pass
            return {"ok": True}

        return under_lock(action)

    @app.post("/api/attempts/{attempt_id}/resume")
    def resume(attempt_id: str):
        _check_id(attempt_id, "Mã lần tạo")
        with open_db() as conn:
            row = attempts.get_attempt(conn, attempt_id)
            if row["status"] not in taskqueue.RESUMABLE_ATTEMPTS:
                raise AppError(f"Lần tạo đang ở trạng thái {row['status']}, không có gì để tiếp tục.")
            task_id = taskqueue.enqueue(conn, "flow_resume", job_id=row["job_id"], scene_id=row["scene_id"],
                                        attempt_id=attempt_id)
        return {"task_id": task_id}

    @app.post("/api/attempts/{attempt_id}/reject")
    def reject(attempt_id: str, body: RejectBody):
        _check_id(attempt_id, "Mã lần tạo")
        with open_db() as conn:
            runner.reject_clip(conn, attempt_id, body.reason.strip() or "Người dùng muốn tạo lại")
        return {"ok": True, "note": "Đã bỏ clip (file vẫn giữ nguyên trong thư mục)."}

    # ---------- file ----------
    @app.get("/api/jobs/{job_id}/files")
    def job_files(job_id: str):
        base = job_dir(job_id)
        return {"folder": str(base), "files": [{**f, "url": f"/files/{job_id}/{quote(f['path'])}"}
                                               for f in storage.list_files(base)]}

    @app.get("/files/{job_id}/{path:path}")
    def job_file(job_id: str, path: str):
        target = storage.safe_child(job_dir(job_id), path)
        if target is None or not target.is_file():
            raise HTTPException(404, "Không có file")
        return FileResponse(target)

    @app.post("/api/jobs/{job_id}/open-folder")
    def open_folder(job_id: str):
        folder = storage.ensure_job_dirs(job_dir(job_id))
        if not hasattr(os, "startfile"):
            raise AppError("Chỉ mở thư mục được trên Windows.", 501)
        os.startfile(str(folder))   # noqa: S606 - đường dẫn do ứng dụng tạo, nằm trong thư mục dữ liệu
        return {"ok": True, "folder": str(folder)}

    @app.post("/api/open-data-folder")
    def open_data_folder():
        if not hasattr(os, "startfile"):
            raise AppError("Chỉ mở thư mục được trên Windows.", 501)
        os.startfile(str(cfg.data_dir))   # noqa: S606
        return {"ok": True, "folder": str(cfg.data_dir)}

    @app.post("/api/jobs/{job_id}/zip")
    def make_zip(job_id: str):
        base = job_dir(job_id)
        if not base.exists():
            raise AppError("Công việc chưa có file nào.")
        target = storage.build_zip(base, cfg.data_dir / "exports", job_id)
        return {"name": target.name, "url": f"/exports/{target.name}", "size": target.stat().st_size}

    @app.get("/exports/{name}")
    def export_file(name: str):
        if not EXPORT_RE.match(name):
            raise HTTPException(404, "Không có file")
        target = cfg.data_dir / "exports" / name
        if not target.is_file():
            raise HTTPException(404, "Không có file")
        return FileResponse(target, filename=name, media_type="application/zip")

    # ---------- cài đặt ----------
    @app.get("/api/settings")
    def get_settings():
        saved = read_local_settings(local_settings_path).get("data_dir")
        return {"data_dir_running": str(cfg.data_dir), "data_dir_saved": saved,
                "restart_needed": bool(saved) and Path(saved) != cfg.data_dir,
                "system_drive": storage.system_drive(), "min_free_gb": storage.MIN_FREE_GB}

    def state_json(conn, key):
        raw = db.get_state(conn, key)
        try:
            return json.loads(raw) if raw else None
        except ValueError:
            return None

    def gen_config_view(conn) -> dict:
        default = genconfig.get_default(conn, cfg)
        last = state_json(conn, "gen_config_last_check")
        mismatch = []
        if last:
            if last.get("requested") != genconfig.flow_settings(default["values"]):
                mismatch.append("Cấu hình đã lưu khác cấu hình của lần kiểm tra gần nhất; hãy kiểm tra lại.")
            mismatch += [f"Trên Flow: {m}" for m in last.get("mismatches") or []]
        open_tasks = {r["kind"]: r["task_id"] for r in conn.execute(
            "SELECT kind, task_id FROM tasks WHERE kind IN (?,?) AND status IN ('QUEUED','RUNNING')",
            taskqueue.NO_GENERATE_KINDS)}
        return {"default": default, "line": genconfig.describe(default["values"]),
                "problems": genconfig.problems(conn, default["values"]), "catalog": genconfig.catalog(conn),
                "last_check": last, "sync_error": state_json(conn, "catalog_sync_error"), "mismatch": mismatch,
                "open_tasks": open_tasks, "session": login_status(), "labels": genconfig.LABELS,
                "compose": genconfig.COMPOSE, "providers": genconfig.PROVIDERS, "source_text": genconfig.SOURCE_TEXT}

    @app.get("/api/settings/gen-config")
    def get_gen_config():
        with open_db() as conn:
            return gen_config_view(conn)

    @app.post("/api/settings/gen-config/validate")
    def validate_gen_config(body: GenConfigBody):
        with open_db() as conn:
            clean = genconfig.normalize(body.values)
            return {"values": clean, **genconfig.problems(conn, clean)}

    @app.post("/api/settings/gen-config")
    def save_gen_config(body: GenConfigBody):
        with open_db() as conn:
            clean = genconfig.normalize(body.values, complete=True)
            genconfig.require_valid(conn, clean)
            genconfig.save_default(conn, clean)
            view = gen_config_view(conn)
        view["note"] = ("Đã lưu mặc định. Chỉ công việc tạo SAU lúc này dùng cấu hình mới; công việc đã có giữ bản "
                        "chụp của nó (dùng 'Áp dụng cấu hình mới' trong công việc nếu muốn đổi).")
        return view

    @app.post("/api/flow/sync-options")
    def flow_sync_options():
        with open_db() as conn:
            task_id = taskqueue.enqueue(conn, "flow_sync_options")
        return {"task_id": task_id, "note": "Chỉ đọc lựa chọn trên Flow; không điền prompt, không bấm tạo."}

    @app.post("/api/flow/config-check")
    def flow_config_check(body: CheckConfigBody):
        with open_db() as conn:
            values = body.values if body.values is not None else genconfig.get_default(conn, cfg)["values"]
            clean = genconfig.normalize(values, complete=True)
            task_id = taskqueue.enqueue(conn, "flow_config_check", params={"values": clean})
        return {"task_id": task_id, "note": "Chỉ đặt và đọc lại cấu hình trên Flow; không điền prompt, không bấm tạo."}

    @app.post("/api/settings/data-dir/check")
    def check_data_dir(body: PathBody):
        return storage.check_data_dir(body.path)

    @app.post("/api/settings/data-dir")
    def save_data_dir(body: PathBody):
        result = storage.save_data_dir(body.path, local_settings_path)
        if result["ok"]:
            result["note"] = ("Đã lưu. Khởi động lại ứng dụng để dùng thư mục mới. Dữ liệu cũ KHÔNG bị di chuyển "
                              "hay xóa; đăng nhập Flow nằm trong thư mục cũ nên cần đăng nhập lại ở thư mục mới.")
        return result

    # ---------- hàng đợi ----------
    @app.get("/api/tasks")
    def tasks(limit: int = 50):
        with open_db() as conn:
            items = taskqueue.list_tasks(conn, max(1, min(limit, 200)))
        for t in items:
            t["log"] = t["log"][-2000:]
        return {"tasks": items}

    @app.get("/api/tasks/{task_id}")
    def task(task_id: str):
        _check_id(task_id, "Mã tác vụ")
        with open_db() as conn:
            return taskqueue.get_task(conn, task_id)

    @app.post("/api/tasks/{task_id}/cancel")
    def cancel_task(task_id: str):
        _check_id(task_id, "Mã tác vụ")
        with open_db() as conn:
            taskqueue.cancel(conn, task_id)
        return {"ok": True}

    @app.post("/api/queue/pause")
    def pause(body: PauseBody):
        with open_db() as conn:
            taskqueue.set_paused(conn, True, body.reason)
        return {"ok": True, "note": "Không nhận tác vụ mới. Tác vụ đang chạy (nếu có) chạy xong bước hiện tại."}

    @app.post("/api/queue/resume")
    def resume_queue():
        if app.state.shutting_down:
            raise AppError("Ứng dụng đang tắt.")
        with open_db() as conn:
            taskqueue.set_paused(conn, False)
        return {"ok": True}

    @app.post("/api/flow/login")
    def flow_login(body: LoginBody):
        with open_db() as conn:
            task_id = taskqueue.enqueue(conn, "flow_login",
                                        params={"timeout_minutes": body.timeout_minutes, "mode": body.mode})
        return {"task_id": task_id}

    @app.post("/api/flow/login/stop")
    def flow_login_stop():
        worker.stop_login()
        return {"ok": True}

    # ---------- cửa sổ Flow: chạy ngầm / hiện ----------
    @app.post("/api/flow/window-mode")
    def set_window_mode(body: WindowModeBody):
        with open_db() as conn:
            window.set_mode(conn, body.mode)
        return {"ok": True, "mode": body.mode,
                "note": "Áp dụng từ lần mở trình duyệt Flow kế tiếp."}

    @app.post("/api/flow/window")
    def window_action(body: WindowActionBody):
        return window.request(body.action)

    @app.post("/api/shutdown")
    def shutdown():
        app.state.shutting_down = True
        worker.request_stop()
        running = worker.current_task

        def wait_and_exit():
            worker.join()
            server = app.state.server
            if server is not None:
                server.should_exit = True

        threading.Thread(target=wait_and_exit, name="shutdown", daemon=True).start()
        return {"ok": True, "waiting_for": running,
                "note": "Đang tắt an toàn: không nhận tác vụ mới" +
                        (f", chờ tác vụ {running} chạy xong." if running else ".")}

    @app.get("/api/events")
    def events(limit: int = 100, job_id: str | None = None):
        sql, args = "SELECT * FROM events", []
        if job_id:
            sql, args = sql + " WHERE job_id=?", [_check_id(job_id)]
        with open_db() as conn:
            rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, max(1, min(limit, 500)))).fetchall()
        return {"events": [dict(r) for r in rows]}

    # ---------- giọng nói ----------
    voice_routes.register(app, cfg, open_db)

    return app
