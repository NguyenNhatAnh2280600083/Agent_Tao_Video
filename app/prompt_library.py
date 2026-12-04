"""Thư viện prompt của người dùng: để AI "học" cách viết rồi viết/chỉnh theo.

Hai loại mục:
- "rule"    : quy tắc/phong cách anh muốn AI luôn tuân theo (giọng văn, cách tả hình, điều cấm...).
- "example" : prompt mẫu tốt để AI bắt chước cách viết (không chép nguyên văn, không lấy nguyên liệu của mẫu).

Mục đang bật được đưa vào bước viết kịch bản (production._stage_script) và nút "Chỉnh theo mẫu". Lưu trong bảng
app_state (khóa "prompt_library"), nên không cần đổi cấu trúc cơ sở dữ liệu. AI không được huấn luyện lại; nó chỉ
đọc thư viện này mỗi lần viết, nên sửa thư viện là lần viết sau đổi ngay.
"""
from __future__ import annotations

import json
import secrets

from .db import get_state, now, set_state

STATE_KEY = "prompt_library"
KINDS = {"rule": "Quy tắc", "example": "Prompt mẫu"}
MAX_ITEMS = 60
MAX_TITLE = 120
# Không giới hạn độ dài theo từng mục ở giao diện; chỉ có mức chặn kỹ thuật rất lớn để tránh dán nhầm cả file khổng lồ.
MAX_CONTENT = 300_000
# Ngân sách ký tự đưa vào lời nhắc; dư ra thì mục sau bị bỏ. 60.000 ký tự vẫn nằm trong ngữ cảnh 32K token của mô hình
# local (connectors/ollama.context_size tự nới ngữ cảnh theo độ dài lời nhắc).
BLOCK_BUDGET = 60_000


class LibraryError(Exception):
    pass


def _load(conn) -> list[dict]:
    try:
        data = json.loads(get_state(conn, STATE_KEY) or "[]")
    except ValueError:
        return []
    return [i for i in data if isinstance(i, dict) and i.get("id") and i.get("content")] if isinstance(data, list) else []


def _save(conn, items: list[dict]) -> None:
    set_state(conn, STATE_KEY, json.dumps(items, ensure_ascii=False))


def list_items(conn) -> list[dict]:
    return _load(conn)


def save_item(conn, *, item_id: str | None, title: str, kind: str, content: str, enabled: bool = True) -> dict:
    title, content = (title or "").strip(), (content or "").strip()
    if kind not in KINDS:
        raise LibraryError("Loại mục không hợp lệ (chỉ có: rule, example).")
    if not content:
        raise LibraryError("Nội dung trống.")
    if len(content) > MAX_CONTENT:
        raise LibraryError("Nội dung quá dài (hơn 300.000 ký tự); hãy tách thành nhiều mục.")
    if len(title) > MAX_TITLE:
        raise LibraryError(f"Tên mục dài quá {MAX_TITLE} ký tự.")
    items = _load(conn)
    stamp = now()
    for it in items:
        if item_id and it["id"] == item_id:
            it.update(title=title or it.get("title") or "Không tên", kind=kind, content=content, enabled=bool(enabled),
                      updated_at=stamp)
            _save(conn, items)
            return it
    if item_id:
        raise LibraryError("Không thấy mục cần sửa (có thể đã bị xóa).")
    if len(items) >= MAX_ITEMS:
        raise LibraryError(f"Thư viện đã đủ {MAX_ITEMS} mục; hãy xóa bớt mục cũ.")
    it = {"id": secrets.token_hex(6), "title": title or "Không tên", "kind": kind, "content": content,
          "enabled": bool(enabled), "created_at": stamp, "updated_at": stamp}
    items.append(it)
    _save(conn, items)
    return it


def set_enabled(conn, item_id: str, enabled: bool) -> None:
    items = _load(conn)
    for it in items:
        if it["id"] == item_id:
            it["enabled"] = bool(enabled)
            it["updated_at"] = now()
            _save(conn, items)
            return
    raise LibraryError("Không thấy mục này.")


def delete_item(conn, item_id: str) -> None:
    items = _load(conn)
    kept = [i for i in items if i["id"] != item_id]
    if len(kept) == len(items):
        raise LibraryError("Không thấy mục này.")
    _save(conn, kept)


def select(items: list[dict], budget: int = BLOCK_BUDGET) -> tuple[list[dict], list[dict]]:
    """Chọn mục đưa vào lời nhắc: quy tắc trước, rồi prompt mẫu mới nhất trước, trong ngân sách ký tự.
    Trả về (đã dùng, bị bỏ vì hết ngân sách). Mục đầu tiên luôn được dùng đủ dù dài."""
    on = [i for i in items if i.get("enabled")]
    ordered = [i for i in on if i["kind"] == "rule"] + sorted(
        (i for i in on if i["kind"] == "example"), key=lambda i: i.get("updated_at") or "", reverse=True)
    used, skipped, spent = [], [], 0
    for it in ordered:
        cost = len(it["content"]) + len(it.get("title") or "") + 20
        if used and spent + cost > budget:
            skipped.append(it)
            continue
        used.append(it)
        spent += cost
    return used, skipped


def render_block(used: list[dict]) -> str:
    """Đoạn chữ đưa vào lời nhắc; rỗng nếu không có mục nào."""
    if not used:
        return ""
    rules = [i for i in used if i["kind"] == "rule"]
    examples = [i for i in used if i["kind"] == "example"]
    out = ["HƯỚNG DẪN RIÊNG CỦA NGƯỜI DÙNG (đã nạp vào thư viện prompt; ưu tiên làm theo, nhưng vẫn giữ đúng dạng JSON "
           "yêu cầu bên dưới và không bịa nguyên liệu/bước ngoài bản phân tích):"]
    if rules:
        out.append("Quy tắc phải tuân theo:")
        out += [f"- ({i['title']}) {i['content']}" for i in rules]
    if examples:
        out.append("Prompt mẫu để học cách viết (bắt chước cấu trúc, độ chi tiết, cách tả góc máy/ánh sáng/hành động; "
                   "KHÔNG chép nguyên văn và KHÔNG lấy nguyên liệu hay chi tiết của mẫu nếu video này không có):")
        for n, i in enumerate(examples, 1):
            out.append(f"[Mẫu {n}: {i['title']}]\n{i['content']}")
    return "\n".join(out) + "\n"


def block(conn) -> str:
    return render_block(select(_load(conn))[0])


def summary(conn) -> dict:
    items = _load(conn)
    used, skipped = select(items)
    return {"items": items, "kinds": KINDS, "used_ids": [i["id"] for i in used],
            "skipped_ids": [i["id"] for i in skipped], "budget": BLOCK_BUDGET,
            "limits": {"max_items": MAX_ITEMS, "max_content": MAX_CONTENT}}


REWRITE_SYSTEM = (
    "Bạn là biên tập viên prompt cho mô hình tạo video. Nhiệm vụ: chỉnh sửa văn bản người dùng đưa vào sao cho bám "
    "đúng các quy tắc và phong cách trong các prompt mẫu họ đã nạp. Giữ nguyên ý chính và ngôn ngữ của văn bản gốc "
    "(trừ khi quy tắc yêu cầu khác); không thêm chi tiết mâu thuẫn với văn bản gốc. Trả về DUY NHẤT một đối tượng "
    'JSON dạng {"prompt": "<văn bản đã chỉnh>", "changes": ["<mỗi thay đổi chính một dòng ngắn, tiếng Việt>"]}.')


def rewrite(conn, model, text: str, instruction: str = "") -> dict:
    """Nhờ AI chỉnh một prompt theo thư viện. Ném LibraryError nếu thiếu đầu vào hoặc thư viện trống."""
    text = (text or "").strip()
    if not text:
        raise LibraryError("Chưa có prompt để chỉnh.")
    if len(text) > MAX_CONTENT:
        raise LibraryError("Prompt quá dài (hơn 300.000 ký tự).")
    guide = block(conn)
    if not guide:
        raise LibraryError("Thư viện chưa có mục nào đang bật. Hãy nạp ít nhất một quy tắc hoặc prompt mẫu.")
    user = (guide + "\n" + (f"Yêu cầu thêm của người dùng: {instruction.strip()}\n" if (instruction or "").strip() else "")
            + f"\nVĂN BẢN CẦN CHỈNH:\n{text}\n")
    raw = model.complete_json(REWRITE_SYSTEM, user)
    result = str(raw.get("prompt") or "").strip()
    if not result:
        raise LibraryError("AI không trả về prompt đã chỉnh. Thử lại hoặc chọn mô hình lớn hơn.")
    changes = [str(c).strip() for c in (raw.get("changes") or []) if str(c).strip()][:12] \
        if isinstance(raw.get("changes"), list) else []
    return {"prompt": result, "changes": changes}


# ---------- bước "AI đọc quy tắc" trước khi viết kịch bản ----------
READ_SYSTEM = (
    "Bạn đọc kỹ các quy tắc và prompt mẫu mà người dùng đã nạp, rồi rút ra BẢNG KIỂM ngắn gọn để người viết kịch bản "
    "video làm theo. Chỉ dựa vào chữ được đưa; không bịa thêm quy tắc, không thêm nguyên liệu hay bước nấu. Mỗi mục "
    "bảng kiểm là một việc cụ thể, kiểm tra được (vd. cách viết lời thoại, cách tả góc máy/ánh sáng, độ dài, điều cấm). "
    'Trả về DUY NHẤT một đối tượng JSON dạng {"checklist": ["<mục 1>", "<mục 2>"], '
    '"style": "<1-2 câu tóm tắt phong cách chung của các prompt mẫu, nếu có>"}.')
MAX_CHECKLIST = 25


def signature(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def read_rules(model, text: str) -> dict:
    """Nhờ AI đọc khối quy tắc/mẫu và rút bảng kiểm. Trả {"checklist": [...], "style": "", "sig": ...};
    bảng kiểm rỗng nếu AI không trả được gì dùng được. Lỗi kết nối để nguyên cho người gọi xử lý."""
    raw = model.complete_json(READ_SYSTEM, text + "\nHãy đọc và rút bảng kiểm.")
    items = raw.get("checklist") if isinstance(raw, dict) else None
    checklist = [str(c).strip()[:400] for c in (items if isinstance(items, list) else []) if str(c).strip()]
    style = str(raw.get("style") or "").strip()[:600] if isinstance(raw, dict) else ""
    return {"checklist": checklist[:MAX_CHECKLIST], "style": style, "sig": signature(text)}


def digest_block(digest: dict | None, text: str) -> str:
    """Bảng kiểm AI đã rút (chỉ dùng nếu còn khớp thư viện hiện tại); rỗng nếu không có."""
    if not digest or digest.get("sig") != signature(text) or not (digest.get("checklist") or digest.get("style")):
        return ""
    out = ["BẢNG KIỂM SAU KHI ĐỌC QUY TẮC (mỗi mục phải thể hiện trong kịch bản):"]
    out += [f"{n}. {c}" for n, c in enumerate(digest.get("checklist") or [], 1)]
    if digest.get("style"):
        out.append(f"Phong cách chung cần giữ: {digest['style']}")
    return "\n".join(out) + "\n"
