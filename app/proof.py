"""Ảnh minh chứng do người dùng tải lên, chèn nguyên ảnh vào video cuối lúc dựng.

- Ảnh KHÔNG gửi lên Flow và không do AI tạo lại: ứng dụng chỉ đặt ảnh (viền trắng, giữa khung) lên clip đã tải.
- Vị trí: cảnh anh chọn tay > cảnh mô hình viết kịch bản gợi ý ("proof" trong kịch bản) > tự rải vào các cảnh giữa.
- Mỗi ảnh hiện tối đa MAX_SHOW giây; cảnh quá ngắn thì bỏ ảnh đó và ghi rõ trong báo cáo, không kéo dài video.
- Gỡ ảnh khỏi danh sách không xoá file ảnh trong thư mục công việc.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

MAX_IMAGES = 5
MAX_IMAGE_BYTES = 20 * 1024 * 1024
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
MAX_SHOW = 3.0     # giây tối đa một ảnh
MIN_SHOW = 0.6     # ngắn hơn thì bỏ ảnh (không kịp nhìn)
LEAD = 0.3         # chờ sau đầu cảnh
TAIL = 0.3         # chừa trước cuối cảnh
NOTE_MAX = 300


class ProofError(Exception):
    pass


def sniff(head: bytes) -> str | None:
    """Đuôi file theo nội dung thật (không tin tên file)."""
    if head[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return None


def images(state: dict) -> list[dict]:
    return [dict(i) for i in state.get("proof_images") or [] if isinstance(i, dict) and i.get("id")]


def set_images(state: dict, folder: Path, items: list[dict], resolve_upload) -> list[dict]:
    """items: [{"id": "P1"} giữ ảnh cũ | {"file_id": "upl_..."} ảnh mới, "note", "scene_id"}]. Trả danh sách mới.

    resolve_upload(file_id) -> {"path": Path, "name": str} (chỉ nhận ảnh đã tải lên qua /api/uploads/image).
    Ảnh mới được CHÉP vào <thư mục công việc>/images/proof_NN.<đuôi> (file tải lên gốc giữ nguyên).
    """
    if len(items) > MAX_IMAGES:
        raise ProofError(f"Tối đa {MAX_IMAGES} ảnh minh chứng.")
    old = {i["id"]: i for i in images(state)}
    seq = int(state.get("proof_seq") or len(old))
    out, seen = [], set()
    for item in items:
        note = str(item.get("note") or "").strip()[:NOTE_MAX]
        scene_id = item.get("scene_id") or None
        if item.get("id"):
            pid = str(item["id"])
            if pid not in old:
                raise ProofError(f"Không có ảnh {pid} trong mục này.")
            if pid in seen:
                raise ProofError(f"Ảnh {pid} bị lặp.")
            seen.add(pid)
            out.append(dict(old[pid], note=note, scene_id=scene_id))
            continue
        meta = resolve_upload(str(item.get("file_id") or ""))
        src = Path(meta["path"])
        seq += 1
        target = folder / "images" / f"proof_{seq:02d}{src.suffix.lower()}"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        out.append({"id": f"P{seq}", "file": str(target.resolve()), "name": meta.get("name") or src.name,
                    "note": note, "scene_id": scene_id})
    state["proof_images"] = out
    state["proof_seq"] = seq
    return out


def copy_to(state: dict, new_state: dict, new_folder: Path) -> list[dict]:
    """Bản sửa sau duyệt: chép ảnh minh chứng sang công việc mới (giữ mã ảnh, ghi chú, cảnh chọn tay)."""
    out = []
    for img in images(state):
        src = Path(img["file"])
        if not src.is_file():
            continue
        target = new_folder / "images" / src.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        out.append(dict(img, file=str(target.resolve())))
    new_state["proof_images"] = out
    new_state["proof_seq"] = state.get("proof_seq") or len(out)
    return out


def prompt_block(state: dict) -> str:
    imgs = images(state)
    if not imgs:
        return ""
    lines = "\n".join(f"- {i['id']}: {i['note'] or '(không có ghi chú)'} (file {i['name']})" for i in imgs)
    return ("Ảnh minh chứng anh cung cấp (ứng dụng chèn NGUYÊN ẢNH lên video lúc dựng, KHÔNG do mô hình tạo video vẽ "
            "lại, KHÔNG mô tả ảnh trong prompt_en):\n" + lines + "\n"
            'Với cảnh mà lời thoại/hình nói tới nội dung của ảnh, thêm khoá "proof": ["P1"] vào cảnh đó. Mỗi ảnh dùng '
            "tối đa một lần; ảnh không hợp cảnh nào thì bỏ qua. Lời thoại cảnh đó có thể nhắc tới ảnh "
            "(ví dụ \"như trong ảnh\").\n")


def clean_ids(value, valid: set[str], used: set[str]) -> list[str]:
    out = []
    for v in value if isinstance(value, list) else []:
        v = str(v).strip().upper()
        if v in valid and v not in used:
            used.add(v)
            out.append(v)
    return out


def signature(state: dict) -> str:
    """Dấu của những gì ảnh hưởng tới hình (file + cảnh chọn tay). Ghi chú không làm đổi video."""
    key = [(i["id"], i["file"], i.get("scene_id")) for i in images(state)]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16]


def place(state: dict, ids: list[str], uses: list[float]) -> dict:
    """Xếp ảnh vào cảnh. Trả {"overlays": [[{image,start,end}] mỗi clip], "placements": [...]}."""
    imgs = images(state)
    script = {s.get("scene_id"): s for s in (state.get("script") or {}).get("scenes") or []}
    assigned: dict[str, list[tuple[dict, str]]] = {sid: [] for sid in ids}
    placements, waiting = [], []
    for img in imgs:
        if img.get("scene_id") in assigned:
            assigned[img["scene_id"]].append((img, "manual"))
            continue
        hit = next((sid for sid in ids if img["id"] in ((script.get(sid) or {}).get("proof") or [])), None)
        if hit:
            assigned[hit].append((img, "script"))
        else:
            waiting.append(img)
    if waiting and ids:
        cands = list(range(1, len(ids) - 1)) if len(ids) >= 3 else list(range(len(ids)))
        for j, img in enumerate(waiting):
            ideal = (j + 0.5) * len(cands) / len(waiting) - 0.5
            best = min(cands, key=lambda k: (len(assigned[ids[k]]), abs(cands.index(k) - ideal)))
            assigned[ids[best]].append((img, "auto"))
    elif waiting:
        for img in waiting:
            placements.append({"id": img["id"], "scene_id": None, "source": "auto", "skipped": "Chưa có cảnh nào."})
    overlays = []
    offset = 0.0
    for sid, use in zip(ids, uses):
        group = assigned.get(sid) or []
        avail = max(0.0, float(use) - LEAD - TAIL)
        fit = min(len(group), int(avail // MIN_SHOW)) if group else 0
        slot = min(MAX_SHOW, avail / fit) if fit else 0.0
        cards = []
        for k, (img, source) in enumerate(group):
            if k >= fit:
                placements.append({"id": img["id"], "scene_id": sid, "source": source,
                                   "skipped": f"Cảnh {sid} chỉ dùng {use:.1f} giây, không đủ chỗ cho ảnh này."})
                continue
            start = LEAD + k * slot
            end = start + slot
            cards.append({"image": img["file"], "start": round(start, 3), "end": round(end, 3)})
            placements.append({"id": img["id"], "scene_id": sid, "source": source, "start": round(start, 3),
                               "end": round(end, 3), "at_seconds": round(offset + start, 3), "file": img["file"]})
        overlays.append(cards)
        offset += float(use)
    order = {i["id"]: n for n, i in enumerate(imgs)}
    placements.sort(key=lambda p: order.get(p["id"], 99))
    return {"overlays": overlays, "placements": placements}
