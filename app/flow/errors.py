"""Mã lỗi/dừng và lời hướng dẫn thân thiện cho người dùng.

Quy tắc: lời hướng dẫn chỉ nhắc tới nút/mục trên giao diện, không bao giờ bảo người dùng chạy lệnh nội bộ.
"""
from __future__ import annotations

USER_ACTIONS = {
    "REFERENCE_NEEDED": "Hồ sơ có góc mặt người cần 1 ảnh tham chiếu. Trong thẻ 'Ảnh người tham chiếu', tải ảnh gương "
                        "mặt lên (hoặc chọn 1 khung hình thấy rõ mặt), đánh dấu xác nhận có quyền dùng hình ảnh, "
                        "bấm lưu rồi 'Tiếp tục'.",
    "REFERENCE_MISSING": "Không thấy file ảnh tham chiếu. Tải lại ảnh gương mặt hoặc chọn lại khung hình trong thẻ "
                         "'Ảnh người tham chiếu' rồi bấm 'Tiếp tục'.",
    "REFERENCE_ATTACH_FAILED": "Không gắn được ảnh tham chiếu vào ô prompt trên Flow (chưa bấm tạo, chưa tốn credit). "
                               "Bấm 'Kiểm tra lại (không tốn credit)'; nếu vẫn lỗi, Flow có thể không nhận ảnh người "
                               "này — dùng ảnh khác hoặc đổi sang hồ sơ 'chỉ thấy tay'.",
    "LOGIN_REQUIRED": "Chưa đăng nhập Flow. Bấm 'Đăng nhập Flow' trong mục Cài đặt rồi tự đăng nhập tài khoản Google "
                      "trong cửa sổ Chrome hiện ra.",
    "LOGIN_BLOCKED_BY_GOOGLE": "Google từ chối đăng nhập trong cửa sổ có công cụ tự động. Ứng dụng không giấu dấu hiệu "
                               "tự động để lách. Hãy bấm 'Đăng nhập Flow' trong mục Cài đặt (mở Chrome thường) và tự "
                               "đăng nhập, hoặc tự tạo clip trên Flow rồi mở 'Công cụ nâng cao' → 'Nhập clip thủ công'.",
    "CAPTCHA": "Flow yêu cầu xác minh. Bấm 'Hiện cửa sổ để xem' để tự xem và xác minh; ứng dụng không giải CAPTCHA. "
               "Xong thì bấm 'Chạy tiếp'.",
    "BLOCKED": "Flow báo hoạt động bất thường hoặc chặn. Ứng dụng đã dừng. Hãy chờ một lúc, tự kiểm tra trên Flow, "
               "rồi mới bấm 'Chạy tiếp'.",
    "NO_CREDITS": "Tài khoản Flow không đủ credit. Ứng dụng không mua credit; anh tự nạp trên Flow nếu muốn tiếp tục.",
    "QUOTA": "Chạm giới hạn của Flow. Chờ một lúc rồi bấm 'Chạy tiếp'.",
    "SELECTOR_NOT_FOUND": "Giao diện Flow đã thay đổi nên ứng dụng không tìm thấy nút cần bấm. Bấm 'Kiểm tra lại "
                          "(không tốn credit)'; nếu vẫn lỗi, xem ảnh chụp lúc dừng và báo lại để cập nhật ứng dụng.",
    "SELECTOR_AMBIGUOUS": "Trên Flow có nhiều nút giống nhau nên ứng dụng không chắc nên bấm nút nào và đã dừng. Bấm "
                          "'Kiểm tra lại (không tốn credit)'; nếu vẫn lỗi, xem ảnh chụp lúc dừng và báo lại.",
    "SETTING_NOT_APPLIED": "Không đặt được thiết lập trên Flow (model, tỉ lệ, độ phân giải, thời lượng hoặc số kết quả). "
                           "Có thể model không hỗ trợ giá trị này. Xem ảnh chụp, chỉnh trong 'Cấu hình tạo video' rồi "
                           "bấm 'Kiểm tra lại (không tốn credit)'.",
    "MODEL_UNAVAILABLE": "Model đã chọn không có trong menu model của Flow (có thể đã đổi tên hoặc ngừng). Ứng dụng "
                         "không tạo bằng model đang được chọn sẵn. Bấm 'Đồng bộ lựa chọn từ Flow' rồi chọn model khác, "
                         "hoặc bật model dự phòng trong 'Công cụ nâng cao'.",
    "CONFIG_INVALID": "Cấu hình tạo video có giá trị mà model không hỗ trợ (theo danh mục đọc từ Flow). "
                      "Mở 'Cấu hình tạo video' và chọn lại các ô được đánh dấu.",
    "CONFIG_MISMATCH": "Cấu hình đọc lại trên Flow khác cấu hình yêu cầu nên ứng dụng không bấm tạo. Xem chi tiết, "
                       "chỉnh trong 'Cấu hình tạo video' rồi bấm 'Kiểm tra lại (không tốn credit)'.",
    "PROMPT_MISMATCH": "Nội dung trong ô prompt trên Flow không khớp với prompt của cảnh nên ứng dụng không bấm tạo. "
                       "Bấm 'Kiểm tra lại (không tốn credit)'.",
    "CREDIT_UNREADABLE": "Không đọc được chi phí credit trên Flow nên ứng dụng không bấm tạo. Bấm 'Hiện cửa sổ để xem' "
                         "để tự xem chi phí, rồi bấm 'Kiểm tra lại (không tốn credit)'.",
    "CREDIT_OVER_LIMIT": "Chi phí lớn hơn mức credit anh cho phép. Ứng dụng không bấm tạo. Nếu đồng ý, tăng mức "
                         "credit cho phép của công việc này rồi bấm 'Chạy tiếp'.",
    "CREDIT_CHANGED": "Chi phí trên Flow khác lúc kiểm tra. Bấm 'Kiểm tra lại (không tốn credit)' rồi duyệt mức "
                      "credit mới.",
    "CHECK_MISMATCH": "Lần kiểm tra anh đã duyệt không còn là lần mới nhất. Xem lần kiểm tra mới rồi duyệt lại.",
    "SUBMIT_UNKNOWN": "Chưa rõ Flow đã nhận yêu cầu tạo hay chưa. Bấm 'Hiện cửa sổ để xem' để xem dự án và lịch sử trên "
                      "Flow, rồi xác nhận kết quả của lần tạo đó trong mục 'Các lần tạo'. Ứng dụng sẽ không tự gửi lại.",
    "GENERATION_TIMEOUT": "Flow tạo video lâu hơn dự kiến. Bấm 'Theo dõi tiếp (không gửi lại)' để chờ và tải clip "
                          "về; ứng dụng không tạo lại.",
    "MATCH_AMBIGUOUS": "Không ghép chắc chắn được kết quả trên Flow với cảnh này. Tự tải clip đúng trên Flow rồi mở "
                       "'Công cụ nâng cao' → 'Nhập clip thủ công'.",
    "DOWNLOAD_FAILED": "Tải clip về thất bại. Bấm 'Theo dõi tiếp (không gửi lại)' để tải lại, hoặc tự tải trên Flow "
                       "rồi mở 'Công cụ nâng cao' → 'Nhập clip thủ công'.",
    "UI_ERROR": "Thao tác trên giao diện Flow thất bại. Xem ảnh chụp lúc dừng rồi bấm 'Kiểm tra lại (không tốn "
                "credit)'.",
    # --- Mã của quy trình sản xuất tự động ---
    "NEED_SOURCE_VIDEO": "Không có lời thoại hay phụ đề để hiểu nội dung video gốc. Hãy tải lên file video gốc "
                         "trong mục 'Nguồn' để ứng dụng tự nghe và viết kịch bản.",
    "SCRIPT_MODEL_UNAVAILABLE": "Chưa dùng được mô hình viết kịch bản trên máy (Ollama chưa chạy hoặc chưa có model). "
                                "Mở Ollama trên máy, kiểm tra model trong mục Cài đặt, rồi bấm 'Chạy tiếp'.",
    "SCRIPT_MODEL_FAILED": "Mô hình trên máy viết kịch bản không thành công. Bấm 'Chạy tiếp' để thử lại bước viết "
                           "kịch bản (không tốn credit).",
    "BUDGET_EXCEEDED": "Mức credit anh cho phép cho công việc này không đủ cho cảnh tiếp theo. Ứng dụng đã dừng, "
                       "không tạo thêm. Nếu đồng ý, tăng mức credit cho phép rồi bấm 'Chạy tiếp'.",
    "RETRIES_EXHAUSTED": "Cảnh này đã tạo hết số lần cho phép mà vẫn chưa đạt. Ứng dụng không tự tạo thêm. Xem lại "
                         "prompt của cảnh hoặc tăng số lần thử, rồi bấm 'Chạy tiếp'.",
    "ASSEMBLE_FAILED": "Ghép các cảnh thành video hoàn chỉnh thất bại. Các clip đã tạo vẫn được giữ nguyên. Bấm "
                       "'Chạy tiếp' để ghép lại (không tốn credit).",
    "FINAL_QC_FAILED": "Video hoàn chỉnh chưa đạt kiểm tra kỹ thuật (thời lượng, tiếng, tỉ lệ...). Xem chi tiết rồi "
                       "bấm 'Chạy tiếp' để ghép lại (không tốn credit).",
    "INTERRUPTED": "Công việc bị gián đoạn (ứng dụng hoặc máy tắt giữa chừng). Bấm 'Chạy tiếp'; ứng dụng sẽ kiểm "
                   "tra trên Flow trước và không gửi lại cảnh đã gửi.",
    "QC_FAILED": "Clip của cảnh chưa đạt kiểm tra kỹ thuật (thời lượng, tiếng, tỉ lệ...). Xem chi tiết rồi chọn tạo "
                 "lại cảnh này hoặc giữ clip.",
    "PAUSED_BY_USER": "Anh đã tạm dừng công việc. Bấm 'Chạy tiếp' khi muốn tiếp tục.",
    "BROWSER_CLOSED": "Cửa sổ Chrome điều khiển Flow bị đóng khi đang chờ Flow tạo clip. Lần tạo đã gửi vẫn được "
                      "giữ (Flow vẫn tạo tiếp phía Google). Bấm 'Chạy tiếp' khi sẵn sàng: ứng dụng mở lại Flow, "
                      "theo dõi và tải clip về, không gửi lại cảnh đã gửi.",
    "NEED_CREDIT_BUDGET": "Chưa cho phép mức credit cho công việc này nên ứng dụng chưa tạo cảnh nào trên Flow. "
                          "Nhập mức credit cho phép rồi bấm 'Chạy tiếp'.",
    "VOICE_NOT_CONFIGURED": "Công việc này dùng giọng riêng đọc lời nhưng công cụ giọng chưa sẵn sàng. Mở tab "
                            "'Giọng nói' để xem còn thiếu gì, rồi bấm 'Chạy tiếp'. Ứng dụng không tự đổi giọng khác.",
    "VOICE_FAILED": "Công cụ giọng không đọc được lời. Xem chi tiết, thử 'Nghe thử' ở tab 'Giọng nói', rồi bấm "
                    "'Chạy tiếp'. Ứng dụng không tự đổi giọng khác.",
    "VOICE_QUOTA": "Công cụ giọng báo hết hạn mức. Công việc tạm dừng; ứng dụng không mua thêm và không đổi sang "
                   "giọng khác. Bấm 'Chạy tiếp' khi đã có hạn mức.",
    "VOICE_AUTH": "Công cụ giọng từ chối khóa truy cập. Kiểm tra khóa theo hướng dẫn ở tab 'Giọng nói', rồi bấm "
                  "'Chạy tiếp'.",
    "VOICE_PROFILE_MISSING": "Công việc cần giọng riêng nhưng chưa có hồ sơ giọng nào dùng được. Vào tab 'Giọng nói': "
                             "tạo hồ sơ, nghe duyệt và đặt mặc định, rồi bấm 'Chạy tiếp'.",
    "VOICE_PROFILE_UNAVAILABLE": "Hồ sơ giọng đã chụp cho công việc này không còn dùng được (đã xóa hoặc tạo lại). "
                                 "Ứng dụng không tự lấy giọng khác: chọn giọng ở thẻ 'Lời đọc bằng giọng cá "
                                 "nhân' của công việc, rồi bấm 'Chạy tiếp'.",
    "VOICE_CHECK_FAILED": "Lời đọc tạo ra không đạt kiểm tra (thiếu, lặp hoặc hỏng). Nghe file lời đọc trong công việc, "
                          "rồi bấm 'Chạy tiếp' để đọc lại.",
    "VOICE_DURATION_INFEASIBLE": "Lời đọc thật dài hơn thời lượng cho phép. Ứng dụng không tăng tốc giọng và không cắt "
                                 "câu. Tăng thời lượng video hoặc rút gọn yêu cầu, rồi tạo lại kịch bản.",
}

TITLES: dict[str, str] = {
    "LOGIN_REQUIRED": "Chưa đăng nhập Flow",
    "LOGIN_BLOCKED_BY_GOOGLE": "Google chặn đăng nhập tự động",
    "CAPTCHA": "Flow yêu cầu xác minh",
    "BLOCKED": "Flow tạm chặn hoạt động",
    "NO_CREDITS": "Tài khoản Flow hết credit",
    "QUOTA": "Chạm giới hạn của Flow",
    "SELECTOR_NOT_FOUND": "Không tìm thấy nút trên Flow",
    "SELECTOR_AMBIGUOUS": "Không chắc nên bấm nút nào trên Flow",
    "SETTING_NOT_APPLIED": "Chưa đặt được thiết lập trên Flow",
    "MODEL_UNAVAILABLE": "Model không còn trên Flow",
    "CONFIG_INVALID": "Cấu hình tạo video chưa hợp lệ",
    "CONFIG_MISMATCH": "Cấu hình trên Flow chưa khớp",
    "PROMPT_MISMATCH": "Prompt trên Flow chưa khớp",
    "CREDIT_UNREADABLE": "Không đọc được chi phí credit",
    "CREDIT_OVER_LIMIT": "Chi phí vượt mức cho phép",
    "CREDIT_CHANGED": "Chi phí credit đã thay đổi",
    "CHECK_MISMATCH": "Lần kiểm tra đã cũ",
    "SUBMIT_UNKNOWN": "Chưa rõ Flow đã nhận yêu cầu",
    "GENERATION_TIMEOUT": "Flow tạo video lâu hơn dự kiến",
    "MATCH_AMBIGUOUS": "Chưa ghép được clip với cảnh",
    "DOWNLOAD_FAILED": "Tải clip về thất bại",
    "UI_ERROR": "Thao tác trên Flow thất bại",
    "NEED_SOURCE_VIDEO": "Chưa lấy được video gốc",
    "SCRIPT_MODEL_UNAVAILABLE": "Chưa có mô hình viết kịch bản",
    "SCRIPT_MODEL_FAILED": "Viết kịch bản chưa thành công",
    "BUDGET_EXCEEDED": "Hết mức credit cho phép",
    "RETRIES_EXHAUSTED": "Đã hết số lần tạo lại",
    "ASSEMBLE_FAILED": "Ghép video thất bại",
    "FINAL_QC_FAILED": "Video hoàn chỉnh chưa đạt kiểm tra",
    "INTERRUPTED": "Công việc bị gián đoạn",
    "QC_FAILED": "Clip chưa đạt kiểm tra",
    "PAUSED_BY_USER": "Đã tạm dừng",
    "BROWSER_CLOSED": "Cửa sổ Flow bị đóng",
    "NEED_CREDIT_BUDGET": "Chưa cho phép mức credit",
    "REFERENCE_NEEDED": "Cần chọn ảnh người tham chiếu",
    "REFERENCE_MISSING": "Mất file ảnh tham chiếu",
    "REFERENCE_ATTACH_FAILED": "Chưa gắn được ảnh tham chiếu trên Flow",
    "VOICE_NOT_CONFIGURED": "Chưa kết nối công cụ giọng",
    "VOICE_FAILED": "Chưa đọc được lời bằng giọng riêng",
    "VOICE_QUOTA": "Công cụ giọng đã hết hạn mức",
    "VOICE_AUTH": "Công cụ giọng từ chối truy cập",
    "VOICE_PROFILE_MISSING": "Chưa có hồ sơ giọng để dùng",
    "VOICE_PROFILE_UNAVAILABLE": "Hồ sơ giọng của công việc không còn",
    "VOICE_CHECK_FAILED": "Lời đọc chưa đạt kiểm tra",
    "VOICE_DURATION_INFEASIBLE": "Lời đọc dài hơn thời lượng video",
}

UNKNOWN_TITLE = "Cần anh xem lại"
UNKNOWN_ACTION = ("Ứng dụng đã dừng để anh xem lại. Xem chi tiết kỹ thuật và ảnh chụp lúc dừng (nếu có), "
                  "rồi bấm 'Chạy tiếp' khi đã sẵn sàng.")

DURATION_TITLE = "Chưa chọn được thời lượng trên Flow"
DURATION_ACTION = ("Ứng dụng đọc giao diện Flow để chọn thời lượng và đọc lại giá trị sau khi chọn; ứng dụng không "
                   "bao giờ âm thầm dùng thời lượng khác. Kiểm tra thời lượng này có được model đã chọn hỗ trợ trong "
                   "'Cấu hình tạo video', rồi bấm 'Kiểm tra lại (không tốn credit)'.")
_DURATION_CODES = {"SETTING_NOT_APPLIED", "SELECTOR_NOT_FOUND", "CONFIG_MISMATCH"}
_DURATION_WORDS = ("thời lượng", "duration")


def _about_duration(code: str, message: str, step: str | None) -> bool:
    if code not in _DURATION_CODES:
        return False
    text = f"{message or ''} {step or ''}".lower()
    return any(word in text for word in _DURATION_WORDS)


def friendly(code: str | None, message: str = "", step: str | None = None) -> dict | None:
    """Lời báo thân thiện cho giao diện: tiêu đề ngắn, việc cần làm, và chi tiết kỹ thuật (để trong mục mở rộng)."""
    if not code:
        return None
    detail = message or ""
    if _about_duration(code, detail, step):
        return {"code": code, "title": DURATION_TITLE, "action": DURATION_ACTION, "detail": detail}
    return {"code": code, "title": TITLES.get(code, UNKNOWN_TITLE),
            "action": USER_ACTIONS.get(code, UNKNOWN_ACTION), "detail": detail}


class MonitorPaused(Exception):
    """Anh bấm Tạm dừng khi ứng dụng đang chờ Flow tạo clip. Lần tạo đã gửi vẫn được giữ để theo dõi tiếp."""


class FlowPause(Exception):
    """Dừng đúng bước và chờ người dùng. Không tự thử lại, không tìm cách vượt chặn."""

    def __init__(self, code: str, message: str = "", step: str | None = None):
        self.code = code
        self.step = step
        self.user_action = USER_ACTIONS.get(code, "")
        super().__init__(message or self.user_action or code)
