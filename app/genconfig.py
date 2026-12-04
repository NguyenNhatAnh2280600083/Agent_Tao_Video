"""Cấu hình tạo video và danh mục model đọc từ Flow.

Thứ tự ưu tiên khi lấy giá trị hiệu lực cho một cảnh:
    ghi đè của cảnh  →  cấu hình công việc  →  mặc định hệ thống
Công việc mới lưu một BẢN CHỤP của mặc định hệ thống. Vì vậy đổi mặc định sau đó không làm đổi công việc cũ.

Danh mục model KHÔNG viết cứng trong mã. Nó chỉ có dữ liệu sau khi đồng bộ từ giao diện Flow thật (hoặc trang giả lập
trong kiểm thử). Mỗi khả năng có một trong ba trạng thái: supported (đã xác minh hỗ trợ), unsupported (đã xác minh không
hỗ trợ), unverified (chưa xác minh).
"""
from __future__ import annotations

import json
import re
import unicodedata

from .db import get_state, log_event, now, set_state, transaction

PROVIDER = "google_flow"
PROVIDERS = {PROVIDER: "Google Flow"}
# Gửi lên Flow (expect_audio chỉ dùng để kiểm tra clip sau khi tải, Flow không có công tắc riêng).
FLOW_KEYS = ("model", "compose", "resolution", "duration_seconds", "aspect_ratio", "outputs", "expect_audio")
POLICY_KEYS = ("fallback_model", "credit_limit", "retries")
KEYS = ("provider",) + FLOW_KEYS + POLICY_KEYS
SCENE_KEYS = FLOW_KEYS + POLICY_KEYS          # khóa được phép ghi đè ở cảnh

COMPOSE = {"frames": "Khung hình", "ingredients": "Thành phần"}
COMPOSE_PATTERN = {"frames": "khung hình|frames?", "ingredients": "thành phần|ingredients?"}

LABELS = {
    "provider": "Nhà cung cấp", "model": "Model", "compose": "Chế độ tạo", "resolution": "Độ phân giải",
    "duration_seconds": "Thời lượng", "aspect_ratio": "Tỷ lệ khung hình", "outputs": "Số kết quả mỗi lần",
    "expect_audio": "Âm thanh", "fallback_model": "Model dự phòng", "credit_limit": "Giới hạn credit mỗi lần tạo",
    "retries": "Số lần thử lại",
}
# Trường đọc từ bảng cài đặt khi đồng bộ.
CAP_FIELDS = ("compose", "aspect_ratio", "resolution", "outputs", "duration_seconds")

SOURCE_TEXT = {"scene": "ghi đè ở cảnh", "job": "cấu hình riêng của công việc",
               "default": "mặc định hệ thống (bản chụp lúc tạo công việc)", "legacy": "thiết lập cũ (công việc tạo trước khi có tính năng cấu hình)"}


class ConfigError(Exception):
    pass


# ---------- kiểm tra kiểu giá trị ----------
def _int(value, key, low, high):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{LABELS[key]} phải là số nguyên.")
    if not low <= value <= high:
        raise ConfigError(f"{LABELS[key]} phải từ {low} đến {high}.")
    return value


def _text(value, key, pattern=None, max_len=80):
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{LABELS[key]} không được để trống.")
    value = " ".join(value.split())
    if len(value) > max_len:
        raise ConfigError(f"{LABELS[key]} quá dài.")
    if pattern and not re.fullmatch(pattern, value):
        raise ConfigError(f"{LABELS[key]} '{value}' không đúng dạng.")
    return value


def _check(key, value):
    if key == "provider":
        if value not in PROVIDERS:
            raise ConfigError("Hiện chỉ hỗ trợ nhà cung cấp Google Flow.")
        return value
    if key == "model":
        return _text(value, key)
    if key == "compose":
        if value in (None, ""):
            return None
        if value not in COMPOSE:
            raise ConfigError("Chế độ tạo phải là 'Khung hình' hoặc 'Thành phần' (hoặc để Flow giữ nguyên).")
        return value
    if key == "resolution":
        return _text(value, key, r"\d{3,4}p", 10)
    if key == "duration_seconds":
        return _int(value, key, 1, 60)
    if key == "aspect_ratio":
        return _text(value, key, r"\d{1,2}:\d{1,2}", 10)
    if key == "outputs":
        return _int(value, key, 1, 4)
    if key == "expect_audio":
        if not isinstance(value, bool):
            raise ConfigError("Âm thanh phải là có/không.")
        return value
    if key == "fallback_model":
        return None if value in (None, "") else _text(value, key)
    if key == "credit_limit":
        return None if value in (None, "") else _int(value, key, 1, 100000)
    if key == "retries":
        return _int(value, key, 0, 5)
    raise ConfigError(f"Trường không hợp lệ: {key}")


def normalize(values: dict, *, allowed=KEYS, complete=False) -> dict:
    if not isinstance(values, dict):
        raise ConfigError("Cấu hình phải là một bảng giá trị.")
    unknown = set(values) - set(allowed)
    if unknown:
        raise ConfigError(f"Trường không hợp lệ: {', '.join(sorted(unknown))}")
    out = {key: _check(key, values[key]) for key in allowed if key in values}
    if complete:
        missing = [LABELS[k] for k in allowed if k not in out]
        if missing:
            raise ConfigError(f"Thiếu: {', '.join(missing)}")
    if out.get("fallback_model") and out.get("model") and _norm(out["fallback_model"]) == _norm(out["model"]):
        raise ConfigError("Model dự phòng phải khác model chính.")
    return out


def flow_settings(values: dict) -> dict:
    """Phần cấu hình điều khiển Flow và kiểm tra clip (lưu ở lần tạo dưới tên settings)."""
    return {key: values.get(key) for key in FLOW_KEYS}


# ---------- mặc định hệ thống ----------
def base_default(cfg) -> dict:
    """Giá trị khởi đầu khi chưa từng lưu: lấy từ [test_scene] trong config.toml (đúng luồng đã chạy thật)."""
    scene = cfg.test_scene
    return {"provider": PROVIDER, "model": scene["model"], "compose": None, "resolution": scene.get("resolution"),
            "duration_seconds": int(scene["duration_seconds"]), "aspect_ratio": scene["aspect_ratio"],
            "outputs": int(scene.get("outputs", 1)), "expect_audio": bool(scene.get("expect_audio", True)),
            "fallback_model": None, "credit_limit": None,
            "retries": max(0, int(cfg.limits["max_attempts_per_scene"]) - 1)}


def get_default(conn, cfg) -> dict:
    raw = get_state(conn, "gen_config_default")
    if raw:
        data = json.loads(raw)
        return {"values": {**base_default(cfg), **data["values"]}, "saved_at": data["saved_at"], "source": "saved"}
    return {"values": base_default(cfg), "saved_at": None, "source": "config.toml"}


def save_default(conn, values: dict) -> dict:
    clean = normalize(values, complete=True)
    stamp = now()
    with transaction(conn):
        set_state(conn, "gen_config_default", json.dumps({"values": clean, "saved_at": stamp}, ensure_ascii=False))
        log_event(conn, "gen_config_default_saved", detail=json.dumps(flow_settings(clean), ensure_ascii=False))
    return {"values": clean, "saved_at": stamp, "source": "saved"}


# ---------- danh mục model ----------
def _norm(text) -> str:
    return " ".join(unicodedata.normalize("NFC", str(text or "")).split()).casefold()


def model_id(name: str) -> str:
    """Mã nội bộ ổn định do ứng dụng sinh từ tên hiển thị (Flow không công bố mã model)."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return "flow:" + (re.sub(r"[^a-z0-9]+", "-", plain).strip("-") or "unknown")


def store_sync(conn, models: list[dict], *, at: str | None = None, note: str = "") -> dict:
    """Ghi kết quả đồng bộ. Model không còn thấy được giữ lại nhưng đánh dấu 'không thấy ở lần đồng bộ gần nhất'."""
    stamp = at or now()
    seen = set()
    with transaction(conn):
        for item in models:
            mid = model_id(item["display_name"])
            seen.add(mid)
            row = conn.execute("SELECT first_seen_at FROM model_catalog WHERE model_id=?", (mid,)).fetchone()
            conn.execute(
                "INSERT INTO model_catalog(model_id, provider, display_name, label_text, note, capabilities_json, "
                "available, first_seen_at, last_seen_at, verified_at) VALUES (?,?,?,?,?,?,1,?,?,?) "
                "ON CONFLICT(model_id) DO UPDATE SET display_name=excluded.display_name, label_text=excluded.label_text,"
                " note=excluded.note, capabilities_json=excluded.capabilities_json, available=1, "
                "last_seen_at=excluded.last_seen_at, verified_at=excluded.verified_at",
                (mid, PROVIDER, item["display_name"], item.get("label_text"), item.get("note"),
                 json.dumps(item.get("capabilities", {}), ensure_ascii=False, sort_keys=True),
                 row["first_seen_at"] if row else stamp, stamp, stamp))
        marks = ",".join("?" * len(seen)) or "''"
        conn.execute(f"UPDATE model_catalog SET available=0 WHERE model_id NOT IN ({marks})", tuple(seen))
        set_state(conn, "catalog_synced_at", stamp)
        set_state(conn, "catalog_sync_note", note)
        log_event(conn, "model_catalog_synced", detail=f"{len(models)} model: "
                  + ", ".join(m["display_name"] for m in models))
    return catalog(conn)


def catalog(conn) -> dict:
    rows = conn.execute("SELECT * FROM model_catalog ORDER BY available DESC, display_name").fetchall()
    models = []
    for row in rows:
        item = dict(row)
        item["capabilities"] = json.loads(item.pop("capabilities_json"))
        item["available"] = bool(item["available"])
        models.append(item)
    return {"models": models, "synced_at": get_state(conn, "catalog_synced_at"),
            "note": get_state(conn, "catalog_sync_note", "") or "",
            "verified": bool(models) and get_state(conn, "catalog_synced_at") is not None}


def find_model(conn, name: str | None):
    if not name:
        return None
    for item in catalog(conn)["models"]:
        if _norm(item["display_name"]) == _norm(name):
            return item
    return None


def capability(model: dict | None, field: str, value) -> str:
    """supported / unsupported / unverified cho một giá trị của một trường."""
    if model is None:
        return "unverified"
    cap = model["capabilities"].get(field)
    if not cap:
        return "unverified"
    status = cap.get("values", {}).get(str(value))
    if status:
        return status
    return "unsupported" if cap.get("complete") else "unverified"


def problems(conn, values: dict) -> dict:
    """Đối chiếu cấu hình với danh mục. errors chặn lưu/chạy; warnings và unverified chỉ để báo."""
    errors, warnings, unverified = [], [], []
    model = find_model(conn, values.get("model"))
    synced = catalog(conn)["synced_at"]
    if values.get("model"):
        if model is None:
            (warnings if synced else unverified).append(
                {"field": "model", "message": f"Model '{values['model']}' chưa có trong danh mục đã đồng bộ"
                 + (" (có thể tên đã đổi hoặc model đã ngừng)." if synced else " (chưa đồng bộ lần nào).")})
        elif not model["available"]:
            warnings.append({"field": "model", "message": f"Không thấy '{model['display_name']}' trong lần đồng bộ "
                                                          "gần nhất. Flow có thể đã bỏ model này."})
        elif model.get("note"):
            warnings.append({"field": "model", "message": f"{model['display_name']}: {model['note']}"})
    for field in CAP_FIELDS:
        value = values.get(field)
        if value in (None, ""):
            continue
        status = capability(model, field, value)
        shown = COMPOSE.get(value, value) if field == "compose" else value
        if field == "duration_seconds":
            shown = f"{value} giây"
        if status == "unsupported":
            allowed = supported_values(model, field)
            errors.append({"field": field, "value": value, "message":
                           f"{values.get('model')} không hỗ trợ {LABELS[field].lower()} {shown}."
                           + (f" Chọn một trong: {', '.join(allowed)}." if allowed else "")})
        elif status == "unverified":
            unverified.append({"field": field, "message": f"{LABELS[field]} {shown}: chưa xác minh với model này."})
    combo = duration_for_resolution(model, values)
    if combo is not None and not any(e["field"] == "duration_seconds" for e in errors):
        errors.append({"field": "duration_seconds", "value": values.get("duration_seconds"), "message":
                       f"{values.get('model')} ở {values.get('resolution')} không có {values.get('duration_seconds')} "
                       f"giây. Chọn một trong: {', '.join(str(v) for v in combo)} giây."})
    fallback = values.get("fallback_model")
    if fallback:
        fb = find_model(conn, fallback)
        if fb is None:
            warnings.append({"field": "fallback_model", "message": f"Model dự phòng '{fallback}' chưa có trong danh mục, "
                             "nên sẽ không được dùng tự động."})
        else:
            for field in CAP_FIELDS:
                if values.get(field) not in (None, "") and capability(fb, field, values[field]) != "supported":
                    warnings.append({"field": "fallback_model", "message":
                                     f"Model dự phòng chưa chắc hỗ trợ {LABELS[field].lower()} {values[field]}; "
                                     "khi đó ứng dụng sẽ dừng thay vì đổi sang dự phòng."})
                    break
    return {"errors": errors, "warnings": warnings, "unverified": unverified}


def duration_for_resolution(model: dict | None, values: dict) -> list[int] | None:
    """Thời lượng phụ thuộc độ phân giải (vd. Omni 1.2 Flash: 360p tối đa 10 giây).

    Trả về danh sách thời lượng hợp lệ ở độ phân giải đã chọn khi thời lượng đang chọn KHÔNG nằm trong đó; None khi
    hợp lệ hoặc chưa có dữ liệu."""
    if model is None or values.get("duration_seconds") in (None, ""):
        return None
    by_res = model["capabilities"].get("duration_seconds", {}).get("by_resolution") or {}
    allowed = by_res.get(values.get("resolution") or "*")
    if not allowed:
        return None
    return None if int(values["duration_seconds"]) in allowed else sorted(allowed)


def supported_values(model: dict | None, field: str) -> list[str]:
    if model is None:
        return []
    values = model["capabilities"].get(field, {}).get("values", {})
    out = [v for v, s in values.items() if s == "supported"]
    if field == "duration_seconds":
        out.sort(key=int)
    return out


def require_valid(conn, values: dict):
    found = problems(conn, values)
    if found["errors"]:
        raise ConfigError(" ".join(e["message"] for e in found["errors"]))
    return found


def fallback_usable(conn, values: dict) -> tuple[bool, str]:
    """Chỉ đổi sang model dự phòng khi nó giữ NGUYÊN thời lượng, độ phân giải, tỉ lệ, số kết quả, chế độ tạo."""
    name = values.get("fallback_model")
    if not name:
        return False, "Chưa bật model dự phòng."
    fb = find_model(conn, name)
    if fb is None or not fb["available"]:
        return False, f"Model dự phòng '{name}' không có trong lần đồng bộ gần nhất."
    for field in CAP_FIELDS:
        value = values.get(field)
        if value not in (None, "") and capability(fb, field, value) != "supported":
            return False, (f"Model dự phòng '{name}' không được xác minh hỗ trợ {LABELS[field].lower()} {value}. "
                           "Đổi sang nó sẽ phải đổi cảnh, lời thoại hoặc phần dựng, nên ứng dụng dừng để bạn xem lại.")
    if duration_for_resolution(fb, values) is not None:
        return False, (f"Model dự phòng '{name}' không có {values.get('duration_seconds')} giây ở "
                       f"{values.get('resolution')}. Đổi sang nó sẽ phải đổi thời lượng cảnh, nên ứng dụng dừng.")
    audio = fb["capabilities"].get("audio_control", {})
    if values.get("expect_audio") and audio.get("clip_audio") == "unsupported":
        return False, f"Model dự phòng '{name}' không tạo tiếng trong khi cảnh cần có tiếng."
    return True, ""


# ---------- cấu hình theo công việc và cảnh ----------
def job_config(job) -> dict | None:
    raw = job["gen_config_json"] if "gen_config_json" in job.keys() else None
    return json.loads(raw) if raw else None


def effective(job, override: dict, legacy: dict | None = None) -> dict:
    """Trả về {values, sources}. legacy: thiết lập cũ của cảnh trước khi có tính năng này."""
    base = job_config(job)
    custom = bool(job["gen_config_custom"]) if "gen_config_custom" in job.keys() else False
    values, sources = {}, {}
    if base is None:
        # Công việc tạo trước khi có tính năng: mọi thiết lập nằm ở cảnh.
        base_values = {"provider": PROVIDER, "compose": None, "fallback_model": None, "credit_limit": None,
                       "retries": max(0, int(job["max_attempts_per_scene"]) - 1)}
        for key in KEYS:
            if key in (legacy or {}):
                values[key], sources[key] = legacy[key], "legacy"
            elif key in base_values:
                values[key], sources[key] = base_values[key], "legacy"
    else:
        for key in KEYS:
            if key in base:
                values[key], sources[key] = base[key], ("job" if custom else "default")
    for key, value in override.items():
        if key in SCENE_KEYS:
            values[key], sources[key] = value, "scene"
    missing = [LABELS[k] for k in KEYS if k not in values]
    if missing:
        raise ConfigError(f"Thiếu thiết lập: {', '.join(missing)}")
    return {"values": values, "sources": sources}


def describe(values: dict) -> str:
    """Một dòng dễ đọc cho thẻ cảnh."""
    parts = [values.get("model") or "?"]
    if values.get("compose"):
        parts.append(COMPOSE[values["compose"]])
    parts += [values.get("resolution") or "độ phân giải theo Flow", f"{values.get('duration_seconds')} giây",
              values.get("aspect_ratio") or "?", f"x{values.get('outputs')}",
              "cần có tiếng" if values.get("expect_audio") else "không cần tiếng"]
    if values.get("fallback_model"):
        parts.append(f"dự phòng {values['fallback_model']}")
    return " · ".join(str(p) for p in parts)
