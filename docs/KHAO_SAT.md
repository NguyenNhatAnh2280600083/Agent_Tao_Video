# Khảo sát môi trường và nguồn tham khảo (29/11/2026)

## Máy và công cụ

- Windows 11 Pro for Workstations, PowerShell 5.1.
- Thư mục dự án ban đầu chưa có mã và không phải kho git, nên không ghi đè công việc có sẵn.
- Python 3.12.10, môi trường ảo `.venv` gồm playwright 1.65.2 và pytest 9.2.0.
- ffmpeg/ffprobe 9.0.2 có trong PATH.
- Google Chrome 157 đã cài. Playwright dùng `channel="chrome"`, không tải trình duyệt khác.
- Claude CLI có trên máy nhưng **không** nằm trong PATH và chưa được tích hợp. Mốc 2 sẽ đặt mọi lời gọi model sau một giao diện kết nối riêng. Gói đăng ký Claude không mặc định đi kèm API key.

## Google Sheet (đọc thật)

- Tab "Trang tính1" có 100 dòng: Nước ép 30, Sinh tố 30, Món ăn 40. Không có link trùng hay thiếu link (tại thời điểm đọc). Mã không giả định số dòng cố định.
- Tiêu đề cột E là "Lượt xem TTAnon" kèm xuống dòng và ngày "29/11/2026". Đây là số liệu chụp tại thời điểm ghi, **không** phải lượt xem hiện tại.
- Bảng đọc được qua đường xuất CSV công khai. Ứng dụng xử lý tiêu đề có khoảng trắng, xuống dòng hoặc BOM; thử lại khi gặp 429/5xx; không thử lại khi gặp 403.
- STT 34 là "Sinh tố dâu chuối sữa", kênh @drinkswithleelee.

## Google Flow (support.google.com/flow)

- Không có API công khai để tạo video cho gói Flow. Ứng dụng điều khiển giao diện web. Địa chỉ thật đang dùng: https://flow.google.com
- Model hiện có (theo tài liệu): Omni Flash 1.2 (3–15 giây) và Veo 3.1 Lite (4/6/8 giây, 720p). Veo 3.1 Fast, Veo 3.1 Quality và Omni Flash 1.1 ngừng từ 05/12/2026. Trên giao diện tiếng Việt, tên model hiện là "Omni 1.2 Flash".
- Credit:
  - Omni 1.2 Flash: 360p tốn 1 credit/giây (tối đa 10 giây), 720p tốn 3 credit/giây.
  - Veo 3.1 Lite: 10 credit.
  - Gói Pro được +1.000 credit mỗi tháng.
- Prompt tiếng Anh được khuyến nghị.
- Người dùng tại Việt Nam không dùng gói Ultra 20x sẽ nhận video có **watermark hiển thị**.
- Các trang đã tham khảo: answer/16526234, 16353333, 16353334, 16352836, 16353544, 16935308, 16935718.
- **Quan sát thật trên máy này (30/11/2026):** khi đăng nhập trong cửa sổ Chrome do Playwright mở, Google hiện trang từ chối, và ứng dụng ghi nhận trạng thái `LOGIN_BLOCKED_BY_GOOGLE`.
  - Ứng dụng không giấu dấu hiệu tự động hóa.
  - Cách xử lý: người dùng đăng nhập trong Chrome **thường** (cùng profile riêng của ứng dụng, không cổng điều khiển). Sau đó Playwright mới mở profile này.
  - Đã kiểm chứng: sau khi đăng nhập bằng Chrome thường, cửa sổ do Playwright mở vẫn giữ phiên (`flow-verify` → LOGGED_IN).

### Giao diện Flow thật (kiểm chứng ngày 30/11/2026, giao diện tiếng Việt)

Đã đối chiếu bằng ảnh chụp và cây trợ năng (chỉ xem, không tạo). `config/flow_selectors.json` được viết theo các nhãn này.

- Trang chủ có nút "Dự án mới". Trang dự án có ô "Bạn muốn tạo những gì?" và nút tạo "Bắt đầu tạo" (mũi tên).
- Bảng cài đặt mở bằng nút "Điều kiện kích hoạt cài đặt". Nút này hiện dòng tóm tắt, vd. "Video · 360p · 4 giây crop_9_16 x1".
- Trong bảng có:
  - radio Hình ảnh / Video, radio Khung hình / Thành phần, radio 16:9 / 9:16;
  - nút "Chọn nhóm mô hình" mở menu: Omni 1.2 Flash, Omni 1.1 Flash (sẽ ngừng 05/12), Veo 3.1 - Lite, Veo 3.1 - Fast (sẽ ngừng), Veo 3.1 - Quality (sẽ ngừng);
  - radio 360p / 720p, thanh trượt "Độ dài" kèm chữ "Độ dài N giây", radio x1..x4;
  - dòng "Quá trình tạo sẽ tốn" + liên kết "N tín dụng".
- Mặc định khi mở dự án mới: Video · 720p · 8 giây · **x2** (48 tín dụng với Omni 1.2 Flash). Ứng dụng luôn đặt lại số kết quả theo cảnh (mặc định x1) và kiểm lại trước khi bấm.
- Ô kết quả là phần tử `flow-grid-tile-container`. Đường dẫn ảnh thu nhỏ (bỏ tham số) không đổi sau khi tải lại và khác nhau giữa 11 ô, nên được dùng làm mã ô. Trên Flow thật, `src` là địa chỉ đầy đủ (`https://flow.google.com/asb/...`), không phải đường dẫn tương đối.
- Tải xuống: chuột phải vào ô → "Tải xuống" (rê chuột vào) → menu con. Với clip tạo ở 360p, menu con có "270p | Ảnh GIF động", "360p | Kích thước gốc", "720p | Đã tăng độ phân giải". Với clip 720p, bản gốc là "720p Kích thước gốc". Ứng dụng chỉ chọn "Kích thước gốc"; bản tăng độ phân giải, GIF và mọi lựa chọn ghi giá credit đều bị bỏ qua.
  - Khớp theo tên trợ năng (`get_by_role(name=regex)`) **không** tìm thấy mục "Kích thước gốc" dù mục đang hiện. Driver nay duyệt các menuitem đang hiện và so chữ hiển thị sau khi chuẩn hóa Unicode NFC và gộp khoảng trắng. Cách này đã chọn đúng trên menu thật.
- **Lần chạy `flow-check` thật đã ĐẠT** tới trước nút tạo: đặt Omni 1.2 Flash, 9:16, 360p, 4 giây, x1; đọc chi phí **4 tín dụng**; tóm tắt trên Flow khớp; chưa bấm tạo, chưa dùng credit.
- **Lần tạo thật đầu tiên (30/11/2026, người dùng cho phép 4 tín dụng), lần tạo `att_2c21a4f4e4df`:**
  - Cấu hình: Omni 1.2 Flash, 9:16, 360p, 4 giây, x1. Gửi một lần; ô mới được nhận diện; xong (READY) sau khoảng 27 giây.
  - Lần tải đầu dừng ở `DOWNLOAD_FAILED` vì lỗi khớp nhãn nêu trên. Sau khi sửa, `flow-resume` tải được clip **mà không gửi lại**.
  - File `data/jobs/job_0d24c629a5/clips/scene_01_att_2c21a4f4e4df.mp4`, kiểm bằng ffprobe: H.264 360×640, 24 fps, 4,032 giây, có tiếng AAC (max −16,9 dB), 1,43 MB. Trạng thái VERIFIED.
  - Có dấu hình mờ nhỏ ở góc phải dưới, đúng như tài liệu về người dùng tại Việt Nam.
- **Vẫn CHƯA kiểm chứng:** ô lúc tạo thất bại, thông báo hết credit, và cảnh báo hoặc chặn trong lúc tạo.
- **Danh mục model đọc từ Flow thật (nút "Đồng bộ lựa chọn từ Flow", lần `tsk_820bec17ce5b`, 30/11/2026; chỉ mở bảng cài đặt và đọc, không nhập prompt, không bấm tạo):**
  - Mỗi model có cách chọn thời lượng **khác nhau**, nên driver nhận cả ba kiểu: thanh trượt, nút "N giây", và chỉ có dòng tóm tắt.
  - Omni 1.2 Flash: Khung hình / Thành phần; 16:9, 9:16; 360p, 720p; x1–x4; **thanh trượt 3–15 giây ở cả 360p và 720p**. Chi phí mẫu: 60 tín dụng ở 720p, 15 giây, x1. Không có công tắc âm thanh.
  - Omni 1.1 Flash: ghi "Sẽ ngừng hoạt động vào ngày 5 thg 12". Thời lượng chọn bằng **nút 4 / 6 / 8 / 10 giây** (không có thanh trượt) ở cả 360p và 720p. Chi phí mẫu: 15 tín dụng ở 720p, 10 giây.
  - Veo 3.1 - Lite / - Fast / - Quality (Fast và Quality sắp ngừng 5/12): **không có nút chọn độ phân giải lẫn thời lượng**. Dòng tóm tắt hiện cố định 720p · 8 giây. Ứng dụng ghi các giá trị này là "đã thấy" nhưng chưa đủ (`complete: false`). Giá trị khác bị từ chối khi kiểm tra cấu hình (`SETTING_NOT_APPLIED`). Chi phí mẫu ở 720p, 8 giây, x1: Lite 10, Fast 20, Quality 100 tín dụng.
- **Kiểm tra cấu hình thật (`tsk_ce9b51fd0440`):**
  - Cấu hình mặc định Omni 1.2 Flash, 360p, 4 giây, 9:16, x1 → ĐẠT.
  - Đọc lại khớp, tóm tắt "Video · 360p · 4 giây crop_9_16 x1", Flow hiện 4 tín dụng.
  - Không bấm tạo; số lần tạo vẫn là 1 (lần đã được cho phép ở trên).
- **Chỉ kiểm thử trên mock (chưa kiểm chứng trên Flow thật):**
  - ghi đè cấu hình theo cảnh, áp cấu hình cho job, model dự phòng;
  - trường hợp mất model hoặc thiếu nút chọn;
  - lần tạo clip thật bằng cấu hình mới (chưa được cấp thêm credit).
- Profile riêng của ứng dụng có các tiện ích Chrome được đồng bộ từ tài khoản (TobyFlow, "ShinSuLab Nối Video Flow", "Ambient light for YouTube" và hai tiện ích khác). Chúng chạy khi mở Chrome thường để đăng nhập; cửa sổ do Playwright mở thì tắt tiện ích. Ứng dụng không dùng các tiện ích này.

## Chạy local (cập nhật yêu cầu)

- Giao diện web dùng FastAPI và chỉ nghe trên `127.0.0.1:8765`. Lớp bảo vệ:
  - kiểm tra Host;
  - mã phiên ngẫu nhiên cho mọi yêu cầu ghi;
  - kiểm tra Origin và Sec-Fetch-Site;
  - CSP chỉ cho nguồn từ chính ứng dụng.
- Hàng đợi chạy trong ứng dụng, độc lập với hội thoại, và ghi trạng thái bền vào SQLite (WAL). Mỗi lúc chỉ có một bộ điều khiển Flow (khóa file).
- Khởi động bằng `Start.cmd` → `start.ps1`. Script kiểm tra .venv, thư viện, cấu hình, FFmpeg và Chrome, kiểm tra cổng bận, rồi chạy `python -m app.web`.
- Không có mô hình AI chạy trên máy. Phần kết nối viết kịch bản được tách riêng và hiện báo "chưa cấu hình".
- **Chạy ngầm cửa sổ Flow (mặc định từ 30/11/2026, `app/flow/window.py`):**
  - Chrome vẫn mở **có giao diện**, không phải headless, nhưng cửa sổ được đặt ngoài màn hình (`--window-position=-32000,-32000`).
  - Ba cờ chính thức `--disable-backgrounding-occluded-windows`, `--disable-renderer-backgrounding`, `--disable-background-timer-throttling` giữ trang không bị giảm tốc.
  - Không giả user-agent và không đổi dấu hiệu tự động hóa.
  - Không dùng headless vì đó là một trình duyệt khác với Chrome bạn dùng để đăng nhập, Google có thể chặn hoặc bắt xác minh.
  - Cửa sổ đăng nhập (Chrome thường) luôn hiện.
  - Tab Tổng quan có lựa chọn "Chạy ngầm / Hiện cửa sổ", cùng hai nút "Hiện cửa sổ để xem" và "Ẩn lại" khi tác vụ đang chạy. Hai nút di chuyển cửa sổ bằng lệnh `Browser.setWindowBounds` của Chrome DevTools Protocol và được áp dụng trong vòng chờ của driver.
  - **Flow thật:** lần đồng bộ `tsk_ef51db1b57ac` chạy hết ở chế độ ngầm. Cửa sổ Flow nằm ở khoảng (-22699, -21948), ngoài màn hình. Đọc đủ 5 model, không bấm tạo, số lần tạo vẫn là 1.
  - **Chỉ thử trên mock (Chrome thật có giao diện, trang giả lập):** nút hiện/ẩn khi đang chạy (`tests/test_window.py`). Chưa thử tạo clip thật ở chế độ ngầm.

## Điều khoản liên quan

- Điều khoản Google và chính sách sử dụng AI tạo sinh: policies.google.com/terms, policies.google.com/terms/generative-ai/use-policy
- TikTok:
  - Điều khoản hạn chế tự động thu thập và tải nội dung (tiktok.com/legal/page/row/terms-of-service/en).
  - oEmbed (developers.tiktok.com/doc/embed-videos/) chỉ trả về siêu dữ liệu nhúng.
  - Vì vậy Mốc 2 sẽ ưu tiên file MP4 do người dùng cung cấp, và mọi phân tích phải ghi rõ đã thực sự xem hình, nghe tiếng hay chỉ có siêu dữ liệu.
- Claude Code: code.claude.com/docs/en/legal-and-compliance, code.claude.com/docs/en/headless
