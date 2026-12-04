# Agent Tạo Video — hệ thống sản xuất video AI chạy trên máy Windows của bạn

Ứng dụng chạy cục bộ: giao diện web chỉ mở trên `127.0.0.1` (không ra mạng LAN hay Internet). Nó đọc danh sách video mẫu từ Google Sheet, quản lý công việc bằng SQLite, và điều khiển **Google Flow** qua một cửa sổ Chrome riêng để tạo clip, tải clip về rồi kiểm tra bằng ffprobe.

> **Trạng thái thật:**
> - Đã có mã và đã qua kiểm thử **trên trang giả lập**:
>   - Mốc 1: tạo một cảnh, tải về, ffprobe.
>   - Giao diện web, hàng đợi và khôi phục sau sự cố.
> - **Chưa** kiểm chứng trên Google Flow thật. Việc đó cần bạn đăng nhập và cho phép dùng credit.
> - **Chưa xây:**
>   - phân tích video nguồn và viết kịch bản tự động (cần kết nối mô hình);
>   - ghép video hoàn chỉnh;
>   - tab "Sản xuất" trên Sheet.

## Mở ứng dụng

1. Lần đầu, cài đặt bằng lệnh:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\setup.ps1
   ```
2. Bấm đúp **`Start.cmd`**. Script kiểm tra Python, thư viện, cấu hình, FFmpeg và Chrome, rồi báo lỗi bằng lời dễ hiểu nếu thiếu thứ gì. Sau đó nó mở `http://127.0.0.1:8765/`.
   - Nếu ứng dụng đang chạy, script chỉ mở lại trang.
   - Nếu cổng 8765 bị chương trình khác chiếm, chạy `.\start.ps1 -Port 8766`.
3. Tùy chọn: tạo lối tắt trên Desktop (script không ghi đè lối tắt đã có):
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\tao-shortcut.ps1
   ```
4. Để tắt, bấm **"Tắt ứng dụng an toàn"** trên tab Tổng quan. Ứng dụng chờ tác vụ đang chạy xong rồi mới tắt. Đóng cửa sổ dòng lệnh cũng được: khi mở lại, ứng dụng tự đối chiếu và **tạm dừng hàng đợi** nếu có việc dang dở.

## Giao diện

| Tab | Việc làm |
|---|---|
| Tổng quan | Trạng thái đăng nhập Flow, mở hoặc đóng cửa sổ đăng nhập, tạm dừng hoặc chạy tiếp hàng đợi, thư mục dữ liệu, công cụ trên máy, dữ liệu gửi đi đâu |
| Công việc | Từng cảnh: sửa prompt, **kiểm tra trên Flow (không tốn credit)**, rồi **tạo 1 lần** sau khi bạn xác nhận số credit. Xem clip và kết quả ffprobe, nhập clip tự tải, tạo lại riêng một cảnh, mở thư mục, tải ZIP |
| Nguồn (Sheet) | Đồng bộ tab "Trang tính1" (chỉ đọc), lọc rồi tạo công việc |
| Prompt mẫu | Nạp **quy tắc** (giọng văn, điều cấm...) và **prompt mẫu** (từ ô nhập hoặc file .txt/.md) để AI viết kịch bản bám theo. Mỗi công việc có bước riêng **"Đọc prompt quy tắc"** (trước "Đang viết kịch bản"): AI đọc các mục đang bật, rút bảng kiểm, rồi kịch bản được viết theo bảng kiểm và nguyên văn quy tắc (chưa nạp gì thì bước này tự bỏ qua; AI không bị huấn luyện lại; tắt/sửa là lần sau đổi ngay). Có nút thử "Chỉnh theo thư viện" để AI viết lại một prompt. Tổng các mục đang bật tới khoảng 60.000 ký tự đều được dùng (Ollama tự nới ngữ cảnh theo độ dài lời nhắc, tối đa 40.960 token với qwen3:8b; lời nhắc dài thì chạy chậm hơn); vượt mức đó thì mục cũ bị bỏ và có nhãn "Chưa được dùng (quá dài)" |
| Giọng nói | Hồ sơ giọng cá nhân: thêm bản thu, tạo giọng, nghe thử, duyệt, đặt mặc định. Xem [docs/GIONG_NOI.md](docs/GIONG_NOI.md) |
| Hàng đợi | Các tác vụ, nhật ký, hủy tác vụ chưa chạy |
| Cài đặt | Chọn thư mục dữ liệu. Ứng dụng không chuyển dữ liệu cũ; đổi thư mục xong cần khởi động lại và đăng nhập lại Flow |

## Dữ liệu gửi đi đâu

"Chạy local" nghĩa là **ứng dụng và dữ liệu nằm trên máy bạn**. Không phải mọi mô hình đều chạy offline. Mô hình nhận diện giọng (xem bên dưới) chạy offline sau khi tải. Hai công cụ giọng cá nhân VieNeu và VoxCPM2 cũng được thiết kế để chạy offline, nhưng chỉ xác nhận được khi `setup_voice.ps1` / `setup_voxcpm.ps1` chạy thử không mạng thành công trên máy bạn.

| Dịch vụ | Gửi gì | Khi nào |
|---|---|---|
| Google Sheets | Ứng dụng chỉ **đọc** tab "Trang tính1" (bản CSV xuất công khai) | Khi bấm đồng bộ |
| Google Flow | Prompt và thiết lập cảnh, gửi qua cửa sổ Chrome riêng có tài khoản bạn đã đăng nhập | Khi kiểm tra hoặc tạo |
| Claude / mô hình khác | **Chưa kết nối.** Phần kết nối mô hình được tách riêng, hiện báo "chưa cấu hình" | Không gửi gì |
| Mô hình viết kịch bản (Ollama trên máy hoặc Claude) | Nội dung tab "Prompt mẫu" đang bật, kèm bản phân tích video, mỗi lần viết kịch bản hoặc bấm "Chỉnh theo thư viện". Chọn Claude thì chữ này rời khỏi máy | Khi viết kịch bản |
| TikTok | Ứng dụng chỉ lưu đường link. Chưa tải video nguồn | Không gửi gì |
| Mô hình nhận diện giọng (GitHub) | **Chỉ tải về**, không gửi gì đi: mô hình CAM++ (~28 MB) và Silero VAD (~0,6 MB) từ trang phát hành của sherpa-onnx. Việc so giọng chạy trên CPU máy bạn, âm thanh không rời máy | Một lần, khi chạy `voice-model-install` |
| Công cụ giọng VieNeu (pypi.org, huggingface.co) | **Chỉ tải về** thư viện và khoảng 640 MB mô hình. Bản thu và lời thoại được xử lý trên máy | Một lần, khi chạy `setup_voice.ps1` |
| Công cụ giọng VoxCPM2 (download.pytorch.org, pypi.org, huggingface.co) | **Chỉ tải về** PyTorch bản CUDA, thư viện và khoảng 4,6 GB mô hình (tổng cộng chiếm khoảng 13 GB đĩa). Bản thu và lời thoại được xử lý trên card đồ họa của máy | Một lần, khi chạy `setup_voxcpm.ps1` |

## Những điều cần biết trước

- **Flow không có API công khai** cho gói Flow Pro. Ứng dụng điều khiển giao diện web bằng Playwright trong một profile Chrome riêng, đặt trong thư mục dữ liệu.
  - Không đọc và không xuất cookie.
  - Không dùng profile Chrome cá nhân của bạn.
  - Không vượt CAPTCHA.
  - Mỗi lúc chỉ có một bộ điều khiển Flow.
- **Watermark:** người dùng tại Việt Nam không dùng gói Ultra 20x sẽ nhận video có watermark hiển thị (theo trang trợ giúp Flow). Ứng dụng **không** xóa watermark.
- **Model sắp ngừng:** Veo 3.1 Fast, Veo 3.1 Quality và Omni Flash 1.1 ngừng từ 05/12/2026. Mặc định là **Omni 1.2 Flash** (tên trên giao diện Flow tiếng Việt).
- **Chi phí** (theo tài liệu ngày 29/11/2026):
  - Omni 1.2 Flash: 1 credit/giây ở 360p, 3 credit/giây ở 720p.
  - Veo 3.1 Lite: 10 credit.
  - Ứng dụng luôn đọc chi phí hiển thị trên giao diện Flow, không tự đoán.
- **Không tự mua credit.** Khi gặp hết credit, CAPTCHA, phiên hết hạn hoặc giao diện thay đổi, ứng dụng **dừng hàng đợi**, ghi lý do kèm ảnh chụp và giữ mọi kết quả đã có.
- Prompt không đảm bảo giữ đúng tuyệt đối khuôn mặt, giọng hay khẩu hình.

## Quy trình kiểm chứng một cảnh trên Flow thật

1. Ở tab Tổng quan, bấm **"Đăng nhập bằng Chrome thường"**. Ứng dụng mở một cửa sổ Chrome **bình thường** dùng profile riêng của ứng dụng, không gắn Playwright hay cổng điều khiển. Ở cửa sổ đó:
   - **tự đăng nhập** tài khoản Google có Flow Pro;
   - mở Flow;
   - **đóng cửa sổ**.

   Sau đó ứng dụng mở lại profile bằng Playwright để đọc trạng thái. Nếu đã đăng nhập, trạng thái thành `LOGGED_IN`.

   > Vì sao không đăng nhập ngay trong cửa sổ tự động: Google từ chối đăng nhập trong trình duyệt có công cụ tự động ("This browser or app may not be secure"). Ứng dụng **không** giấu dấu hiệu tự động để lách việc này. Google vẫn có thể yêu cầu đăng nhập lại hoặc chặn phiên khi phiên được dùng trong cửa sổ tự động. Khi đó ứng dụng dừng và báo, bạn có thể chuyển sang chế độ thủ công (nhập clip).
2. Tab Công việc → **"Tạo công việc thử Flow"** → cảnh `scene_01`. Bấm **"Kiểm tra trên Flow (không tốn credit)"**. Ứng dụng đặt thiết lập, điền prompt, đọc chi phí rồi **dừng trước nút tạo**. Xem ảnh chụp để đối chiếu.
3. Nếu đồng ý, nhập số credit tối đa, đánh dấu xác nhận rồi bấm **"Tạo 1 lần trên Flow"**. Ứng dụng từ chối nếu:
   - chi phí vượt mức bạn nhập;
   - lần kiểm tra đã quá 60 phút;
   - prompt hoặc selector đã đổi sau lần kiểm tra.

   Mỗi lần kiểm tra chỉ mở khóa được một lần tạo.
4. Clip được tải vào `jobs\<job>\clips\` và chạy ffprobe. Chỉ khi có file và file qua kiểm tra, cảnh mới ở trạng thái `VERIFIED`.

Nếu hết giờ sau khi đã bấm tạo, lần tạo chuyển sang `UNKNOWN`. Ứng dụng **không tự gửi lại**. Bạn bấm "Mở lại và đối chiếu", hoặc tự xem trên Flow rồi chọn kết quả.

## Kiểm tra giọng đọc giữa các clip

Flow tạo tiếng riêng cho từng clip nên giọng đọc có thể lệch nhau giữa các cảnh. Trước khi dựng video, ứng dụng lấy phần có lời của mỗi clip, tính "vân giọng" (mô hình CAM++ qua sherpa-onnx, chạy CPU) rồi so với giọng chiếm đa số.

- Kết quả hiện ở thẻ **Các cảnh** (nhãn "Giọng khớp" / "Giọng khác" kèm điểm cosine) và trong `reports\voice_check.json`.
- **Chỉ cảnh báo.** Không chặn việc dựng, không tự tạo lại cảnh (tạo lại tốn credit). Muốn tạo lại thì bấm nút ở mục bên dưới.
- Clip không có lời hoặc có dưới 1,5 giây lời thì không kết luận.
- Chưa tải mô hình thì bước này tự bỏ qua, mọi thứ khác chạy bình thường.
- Chỉnh ở `config.toml`: `[voice]` `enabled`, `threshold` (mặc định 0,55). **Ngưỡng chưa được kiểm chứng trên clip Flow thật**; nếu báo nhầm nhiều, hạ ngưỡng; nếu bỏ sót, nâng lên.
- Kiểm tra giọng chỉ **phát hiện** lệch giọng. Đã thử đổi giọng tự động (OpenVoice V2) trên clip Flow thật: kết quả không làm giọng giống hơn nên **không đưa vào quy trình**. Phần mã và mô hình thử nghiệm đó đã được xóa.

```powershell
.\chay.ps1 voice-model-install                      # tải mô hình, một lần
.\chay.ps1 voice-check <job_id>                     # so giọng các clip của một công việc (thoát mã 3 nếu lệch)
.\chay.ps1 voice-compare a.mp4 b.mp4 c.mp4 --matrix # so giọng vài file bất kỳ
```

### Nút "Tạo lại cảnh lệch giọng"

Ở thẻ **Các cảnh**, khi công việc đang ở bước duyệt (REVIEW) và kết quả kiểm tra giọng là "lệch" (còn mới, chưa bị cũ do clip thay đổi), sẽ có nút **Tạo lại cảnh lệch giọng**. Nút này:

1. Hiện hộp xác nhận: các cảnh sẽ tạo lại, **số credit ước tính**, ngân sách hiện tại và ngân sách mới. Bạn phải đồng ý thì mới chạy.
2. Loại bỏ clip của đúng các cảnh bị "Giọng khác" (file cũ vẫn giữ trong `clips`), tăng giới hạn thử lại đủ cho một lần tạo nữa và đặt ngân sách = credit đã dùng + số bạn xác nhận.
3. Sao lưu video cuối hiện tại vào `final\previous\final_<thời điểm>.mp4`, rồi chạy lại công việc: chỉ các cảnh bị loại được tạo lại trên Flow, sau đó tự kiểm giọng lại và dựng lại video cuối.

Lưu ý:

- **Không bảo đảm giọng sẽ khớp.** Cảnh tạo lại dùng cùng lời nhắc, Flow chọn giọng ngẫu nhiên nên clip mới vẫn có thể lệch; kết quả kiểm giọng mới được báo lại trung thực, bạn có thể bấm lại nếu muốn (tốn thêm credit).
- Số credit chỉ là **ước tính** từ lần tạo trước. Chi phí thật được đọc lại trên trang Flow, nếu ngân sách không đủ thì chạy dừng lại và báo, không tự tiêu thêm.
- Nếu chạy dừng giữa chừng, các cảnh đã loại sẽ chưa có clip; công việc chuyển sang "cần bạn xử lý", bấm "Chạy tiếp" để làm nốt. Clip cũ và video cuối cũ vẫn còn.
- Phần này mới được kiểm thử trên Flow giả lập, **chưa chạy trên Flow thật**.

### Nút "Sửa cảnh này" (sửa riêng một cảnh, không render lại cả video)

Xem xong video mà chưa ưng một cảnh nào, bạn sửa đúng cảnh đó: ở thẻ **Các cảnh**, khi công việc đang chờ duyệt (REVIEW), mỗi cảnh đã có clip đạt có mục **Sửa cảnh này**:

1. Ghi điều muốn đổi (ví dụ "cận cảnh hơn, ánh sáng ấm") rồi bấm **Nhờ AI sửa prompt**. AI chỉ viết lại prompt của cảnh đó (xem trước, **chưa lưu, chưa tốn credit**). Bạn cũng có thể tự sửa trực tiếp trong ô prompt, không cần AI.
2. Bấm **Tạo lại cảnh này**: hộp xác nhận hiện **số credit ước tính** (lấy từ lần tạo trước của cảnh) và ngân sách mới; bạn đồng ý thì mới chạy.
3. Chỉ cảnh đó được lưu prompt mới và tạo lại trên Flow; **các cảnh khác giữ nguyên clip**. Sau đó ứng dụng so giọng lại và dựng lại video cuối; clip cũ và video cũ (`final\previous`) vẫn được giữ.

Lưu ý: Flow cho kết quả khác nhau mỗi lần nên clip mới có thể vẫn chưa ưng (bạn sửa tiếp được, mỗi lần tốn credit và tối đa theo giới hạn thử lại). Lịch sử sửa (prompt cũ/mới, yêu cầu) lưu trong trạng thái công việc. Phần này mới được kiểm thử trên Flow giả lập và qua API, **chưa chạy trên Flow thật**.

## Thư mục dữ liệu

Mặc định là `data\` trong thư mục dự án (ổ F:). Đổi ở tab Cài đặt. Ứng dụng không tự xóa video nguồn hay kết quả. Mỗi công việc có thư mục riêng:

```
jobs\<job_id>\source  script  prompts  images  clips  final  reports  logs  flow_check
```

Thông tin bí mật được che trong nhật ký. `data\`, `config\config.toml` và `config\local_settings.json` không nên đưa lên Git.

## Dòng lệnh (vẫn dùng được)

`.\chay.ps1 <lệnh>`: `doctor`, `sheet-sync`, `sheet-list`, `job-create`, `job-list`, `job-show`, `flow-login` (đăng nhập bằng Chrome thường), `flow-session` (cửa sổ tự động để xem/chụp Flow), `flow-capture`, `flow-check`, `flow-test --allow-credits N`, `flow-resume`, `attempt-resolve`, `import-clip`, `qc`, `voice-model-install`, `voice-check`, `voice-compare`.

Dòng lệnh và giao diện web dùng chung một khóa: khi một bên đang điều khiển Flow, bên kia phải chờ.

## Kiểm thử

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
```

Hơn 300 kiểm thử, gồm:
- ánh xạ Sheet;
- chuyển trạng thái, giới hạn credit, khôi phục;
- bảo vệ web: chặn host lạ, token, Origin, đường dẫn thoát thư mục;
- luồng web kiểm tra → tạo → tải → ffprobe chạy trên `tests/mock_flow`;
- so giọng giữa các clip (bộ nhúng giả lập, không cần mô hình thật).

**Đó là kết quả trên trang giả lập**, không chứng minh selector đúng với Flow thật.

Chi tiết khảo sát: [docs/KHAO_SAT.md](docs/KHAO_SAT.md).
