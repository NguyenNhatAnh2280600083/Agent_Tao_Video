"""AI sửa prompt của MỘT cảnh theo yêu cầu của anh (xem trước, chưa tốn credit). Mô hình ở đây chỉ viết lại chữ;
việc tạo lại clip trên Flow nằm ở production.scene_redo và luôn cần anh xác nhận credit."""
from __future__ import annotations

MAX_INSTRUCTION = 1000
MAX_PROMPT = 8000

REVISE_SYSTEM = (
    "Bạn chỉnh prompt tạo video (cho Google Flow) của MỘT cảnh theo yêu cầu của người dùng. Chỉ đổi những gì yêu cầu "
    "nhắc tới. Giữ nguyên mọi phần còn lại: bối cảnh, phong cách, độ dài, các câu ràng buộc (vd. không chữ trên hình, "
    "không nhạc, chỉ thấy tay, không lộ mặt) và lời thoại nếu có, trừ khi yêu cầu sửa chính chúng. Không thêm nguyên "
    "liệu hay bước nấu mới ngoài yêu cầu. Giữ ngôn ngữ của prompt gốc. Trả về DUY NHẤT một đối tượng JSON dạng "
    '{"prompt": "<prompt đã chỉnh, đầy đủ>", "changes": ["<mỗi thay đổi chính một dòng ngắn, tiếng Việt>"]}.')


class ReviseError(Exception):
    pass


def revise(model, current_prompt: str, instruction: str, *, guide: str = "") -> dict:
    """Trả {"prompt", "changes"}. Ném ReviseError nếu thiếu đầu vào hoặc AI không trả được prompt dùng được."""
    instruction = (instruction or "").strip()
    current_prompt = (current_prompt or "").strip()
    if not instruction:
        raise ReviseError("Anh ghi rõ muốn sửa gì ở cảnh này trước nhé.")
    if len(instruction) > MAX_INSTRUCTION:
        raise ReviseError(f"Yêu cầu quá dài (tối đa {MAX_INSTRUCTION} ký tự).")
    if not current_prompt:
        raise ReviseError("Cảnh này chưa có prompt để sửa.")
    user = ((guide + "\n") if guide else "") + f"PROMPT HIỆN TẠI CỦA CẢNH:\n{current_prompt}\n\nYÊU CẦU SỬA:\n{instruction}\n"
    raw = model.complete_json(REVISE_SYSTEM, user)
    result = str((raw or {}).get("prompt") or "").strip()
    if not result:
        raise ReviseError("AI không trả về prompt đã chỉnh. Thử diễn đạt lại yêu cầu, hoặc anh tự sửa prompt.")
    if len(result) > MAX_PROMPT:
        raise ReviseError("Prompt AI viết quá dài. Thử yêu cầu ngắn gọn hơn, hoặc anh tự sửa prompt.")
    changes = (raw or {}).get("changes")
    changes = [str(c).strip() for c in changes if str(c).strip()][:12] if isinstance(changes, list) else []
    return {"prompt": result, "changes": changes, "changed": result != current_prompt}
