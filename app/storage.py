"""Chọn và kiểm tra thư mục dữ liệu; đóng gói ZIP. Không bao giờ xóa video nguồn hay kết quả."""
from __future__ import annotations

import json
import os
import shutil
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from .config import LOCAL_SETTINGS

MIN_FREE_GB = 20
STORED_SUFFIXES = {".mp4", ".webm", ".mov", ".png", ".jpg", ".jpeg", ".zip"}


def system_drive() -> str:
    return (os.environ.get("SystemDrive") or "C:").upper().rstrip("\\") + "\\"


def drive_of(path: Path) -> str:
    return (Path(path).anchor or "").upper()


def free_gb(path: Path) -> float | None:
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        return round(shutil.disk_usage(probe).free / 1024 ** 3, 1)
    except OSError:
        return None


def check_data_dir(value: str) -> dict:
    """Kiểm tra mà không tạo gì ngoài một file thử rồi xóa chính file thử đó."""
    errors, warnings = [], []
    raw = (value or "").strip().strip('"')
    path = Path(raw)
    if not raw or not path.is_absolute():
        return {"ok": False, "path": raw, "errors": ["Cần đường dẫn đầy đủ, ví dụ F:\\AgentTaoVideo_Data"],
                "warnings": [], "free_gb": None, "drive": None}
    drive = drive_of(path)
    if not Path(drive).exists():
        errors.append(f"Không thấy ổ {drive}")
    space = free_gb(path)
    if space is not None and space < MIN_FREE_GB:
        warnings.append(f"Ổ {drive} chỉ còn {space} GB (khuyến nghị tối thiểu {MIN_FREE_GB} GB cho video).")
    if drive == system_drive():
        warnings.append(f"Đây là ổ hệ thống {drive}. Nên chọn ổ khác để chứa video dung lượng lớn.")
    if not errors:
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / f".write_test_{uuid.uuid4().hex[:6]}"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            errors.append(f"Không ghi được vào thư mục: {exc}")
    return {"ok": not errors, "path": str(path), "drive": drive, "free_gb": space,
            "errors": errors, "warnings": warnings}


def save_data_dir(value: str, settings_path: Path = LOCAL_SETTINGS) -> dict:
    """Chỉ ghi lựa chọn; KHÔNG di chuyển dữ liệu cũ. Có hiệu lực sau khi khởi động lại ứng dụng."""
    result = check_data_dir(value)
    if result["ok"]:
        current = {}
        if settings_path.exists():
            try:
                current = json.loads(settings_path.read_text(encoding="utf-8"))
            except ValueError:
                current = {}
        current["data_dir"] = result["path"]
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


JOB_SUBDIRS = {
    "source": "video/thông tin nguồn",
    "script": "kịch bản",
    "prompts": "prompt từng cảnh",
    "images": "hình ảnh tham chiếu",
    "clips": "clip từng cảnh",
    "final": "video hoàn chỉnh",
    "reports": "báo cáo kiểm tra",
    "screens": "ảnh chụp màn hình Flow",
}


def ensure_job_dirs(job_dir: Path) -> Path:
    for name in JOB_SUBDIRS:
        (job_dir / name).mkdir(parents=True, exist_ok=True)
    return job_dir


def list_files(base: Path) -> list[dict]:
    if not base.exists():
        return []
    out = []
    for file in sorted(base.rglob("*")):
        if file.is_file() and not file.name.endswith(".part"):
            stat = file.stat()
            out.append({"path": file.relative_to(base).as_posix(), "size": stat.st_size,
                        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")})
    return out


def safe_child(base: Path, relative: str) -> Path | None:
    """Trả về đường dẫn con nằm trong base, hoặc None nếu cố thoát ra ngoài."""
    base = base.resolve()
    target = (base / relative).resolve()
    return target if target == base or base in target.parents else None


def build_zip(job_dir: Path, exports_dir: Path, name: str) -> Path:
    """Đóng gói thư mục job vào data/exports (không dùng thư mục tạm trên ổ C)."""
    exports_dir.mkdir(parents=True, exist_ok=True)
    target = exports_dir / f"{name}_{datetime.now():%Y%m%d-%H%M%S}.zip"
    partial = target.with_name(target.name + ".part")
    with zipfile.ZipFile(partial, "w") as zf:
        for file in sorted(job_dir.rglob("*")):
            if not file.is_file() or file.name.endswith(".part"):
                continue
            method = zipfile.ZIP_STORED if file.suffix.lower() in STORED_SUFFIXES else zipfile.ZIP_DEFLATED
            zf.write(file, file.relative_to(job_dir).as_posix(), compress_type=method)
    partial.replace(target)
    return target
