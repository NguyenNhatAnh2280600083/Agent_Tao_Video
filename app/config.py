from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL_SETTINGS = ROOT / "config" / "local_settings.json"


def read_local_settings(path: Path = LOCAL_SETTINGS) -> dict:
    """Cấu hình riêng của máy (không đưa vào Git), ví dụ thư mục dữ liệu do người dùng chọn."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


@dataclass
class Config:
    raw: dict
    root: Path = ROOT
    local: dict = field(default_factory=dict)

    def path(self, value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else self.root / p

    @property
    def data_dir(self) -> Path:
        return self.path(self.local.get("data_dir") or self.raw["paths"]["data_dir"])

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def profile_dir(self) -> Path:
        return self.data_dir / "flow_profile"

    @property
    def downloads_tmp(self) -> Path:
        """Playwright tải file vào đây trước khi chuyển vào thư mục job (không dùng thư mục tạm trên ổ C)."""
        return self.data_dir / "tmp_downloads"

    @property
    def sheet(self) -> dict:
        return self.raw["sheet"]

    @property
    def flow(self) -> dict:
        return self.raw["flow"]

    @property
    def limits(self) -> dict:
        return self.raw["limits"]

    @property
    def test_scene(self) -> dict:
        return self.raw["test_scene"]

    @property
    def voice(self) -> dict:
        """Kiểm tra giọng đọc giữa các clip. [voice] trong config.toml: enabled (bật/tắt), threshold (cosine)."""
        return {"enabled": True, "threshold": 0.55, **self.raw.get("voice", {})}

    @property
    def web(self) -> dict:
        return {"host": "127.0.0.1", "port": 8765, **self.raw.get("web", {})}


def load_config(path: Path | None = None, local_path: Path | None = None) -> Config:
    path = path or ROOT / "config" / "config.toml"
    if not Path(path).exists():
        raise SystemExit(f"Thiếu {path}. Chạy setup.ps1 hoặc chép config/config.example.toml thành config/config.toml.")
    with open(path, "rb") as fh:
        return Config(tomllib.load(fh), local=read_local_settings(local_path or LOCAL_SETTINGS))
