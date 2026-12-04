# Giọng nói cá nhân

Tạo hồ sơ giọng từ bản thu được phép dùng, nghe duyệt một lần, rồi video tự đọc lời bằng hồ sơ đã chọn.

> **Trạng thái:** phần hồ sơ, kiểm tra bản thu và quy trình dựng đã có mã. Có hai công cụ tạo giọng chạy trên máy: **VieNeu-TTS** (CPU, cài bằng `setup_voice.ps1`) và **VoxCPM2** (card NVIDIA, cài bằng `setup_voxcpm.ps1`). Công cụ nào chưa cài thì ứng dụng báo "Chưa cài" và không tạo âm thanh giả. Cả hai đã chạy thật trên máy này (xem [Đã chạy thử](#đã-chạy-thử)), nhưng **chưa có người nghe kết luận** giọng nào giống hơn.

## Cách dùng

1. Cài công cụ giọng một lần (cần mạng):
   - VieNeu-TTS: tải thư viện từ pypi.org và khoảng 640 MB mô hình từ huggingface.co; thư viện chiếm thêm khoảng 800 MB đĩa trong `.venv-voice`.
     ```powershell
     powershell -ExecutionPolicy Bypass -File .\setup_voice.ps1
     ```
   - VoxCPM2: cần card NVIDIA. Tải PyTorch bản CUDA từ download.pytorch.org, thư viện từ pypi.org và khoảng 4,6 GB mô hình từ huggingface.co. **Chiếm khoảng 13 GB đĩa** (8,4 GB trong `.venv-voxcpm`, 4,6 GB trong `data\voice_models\voxcpm2`).
     ```powershell
     powershell -ExecutionPolicy Bypass -File .\setup_voxcpm.ps1
     ```
2. Mở trang **Giọng nói** → chọn công cụ "VieNeu-TTS (trên máy)" hoặc "VoxCPM2 (trên máy)". Đổi công cụ thì phải **tạo lại giọng** và **duyệt lại**.
3. **Thêm giọng**: đặt tên, tải file hoặc ghi âm, xác nhận quyền sử dụng.
4. Nghe lại bản gốc và bản xử lý, đọc kết quả kiểm tra, rồi **Tạo giọng**.
5. **Nghe thử** bằng văn bản mới. Ưng thì **Duyệt**, rồi **Đặt mặc định** nếu muốn.
6. Khi đã có **giọng mặc định đã nghe duyệt**, video mới tự chọn Lời thoại = giọng cá nhân (thuyết minh ngoài hình) thay cho giọng Flow tự đọc, kể cả video tạo theo lịch tự động. Anh vẫn đổi lại trên biểu mẫu được; chọn “Không lời thoại” thì giữ nguyên. Để trống hồ sơ thì dùng giọng mặc định.

## Bản thu

- Định dạng: wav, mp3, m4a, aac, ogg, opus, flac, webm. Tối đa 50 MB, từ 3 giây đến 10 phút.
- **VieNeu chỉ dùng 8 giây đầu** (sau khi cắt lặng) làm mẫu giọng. **VoxCPM2 dùng tối đa khoảng 16 giây đầu**, cắt ở chỗ nghỉ dài nhất từ giây thứ 9 trở đi. Hãy để đoạn nói rõ, đều, đúng chất giọng ở ngay đầu.
- Ứng dụng đo: định dạng, thời lượng, clipping, âm lượng, khoảng lặng, tiếng nền ở chỗ nghỉ.
- "Nhiều người nói" chỉ kiểm tra được khi đã tải mô hình nhận diện giọng (`.\chay.ps1 voice-model-install`) và bản thu có khoảng 9 giây lời trở lên.
- **Không có công cụ nhận diện nhạc.** Ứng dụng không bao giờ kết luận bản thu "sạch tạp âm".
- File gốc được chép nguyên vẹn. Bản xử lý chỉ gộp một kênh, bỏ lặng đầu/cuối và chỉnh âm lượng; không lọc nhiễu, không đổi cao độ.

## Quyền sử dụng và dữ liệu

- Chỉ nhận giọng của bạn hoặc giọng được chủ giọng cho phép. Ứng dụng lưu lời xác nhận, tên chủ giọng (nếu là người khác) và thời điểm.
- VieNeu và VoxCPM2 **không xác minh chủ giọng** về mặt kỹ thuật. Trách nhiệm xác nhận thuộc về người dùng. Điều khoản của mô hình yêu cầu có sự cho phép và cấm mạo danh.
- File nằm trong `data\voices\<mã hồ sơ>\`. Xóa hồ sơ thì xóa bản thu và bản nghe thử trên máy. Lời đọc đã tạo trong thư mục từng công việc **vẫn còn**.
- Lúc dùng, VieNeu chạy với `HF_HUB_OFFLINE=1`, không gửi bản thu hay lời thoại ra ngoài.
- Khi đọc mẫu giọng, thư viện VieNeu ghi một bản tạm đã cắt lặng vào `%USERPROFILE%\.cache\vieneu\tmp` rồi tự xóa.
- Âm thanh tạo ra **không có dấu chìm (watermark)** với bản đã cài: bản 3.8.6 chỉ đóng dấu khi có thư viện tùy chọn `resemble-perth`, và script cài không cài thư viện này.
- VoxCPM2 cũng chạy với `HF_HUB_OFFLINE=1`, nạp mô hình từ `data\voice_models\voxcpm2` và **không tải bộ lọc nhiễu** (bộ lọc này phải tải thêm từ ModelScope). Đoạn mẫu đã cắt được ghi vào thư mục tạm và xóa sau mỗi lần đọc. Mã của gói `voxcpm` 2.0.3 đã cài không có phần đóng dấu chìm.

## Trong quy trình dựng video

Kịch bản → **đọc lời** → kiểm tra → đo thời lượng thật → căn phần cắt mỗi cảnh → tạo clip → dựng.

Trên trang tiến độ, bước này hiện là **“Đọc lời bằng giọng cá nhân”** (sau “Đang viết kịch bản”). Công việc dùng giọng Flow hoặc không lời thì bước hiện “Bỏ qua” kèm lý do.

- Thứ tự chọn giọng: giọng riêng của công việc → giọng mặc định. Cấu hình giọng được **chụp lại** cho công việc; đổi mặc định sau đó không ảnh hưởng công việc cũ.
- **Mỗi cảnh được đọc riêng** để lời khớp đúng cảnh. Đây là khác biệt so với cách đọc liền toàn bài: nhịp giữa các cảnh có thể không liền mạch, hãy nghe khi duyệt video.
- Lời dài hơn giới hạn của công cụ được chia ở ranh giới câu, cùng một hồ sơ; điểm nối được ghi lại để nghe kiểm tra.
- Lời dài hơn thời lượng: ứng dụng nhờ mô hình viết ngắn lại **một lần** (chỉ khi chưa tốn credit). Vẫn không vừa thì dừng. Không tăng tốc giọng, không cắt câu.
- Công cụ lỗi, hết hạn mức hoặc hồ sơ không còn: công việc tạm dừng. Không tự đổi sang giọng khác.
- Đổi giọng cho công việc đang nháp, tạm dừng hoặc cần can thiệp ở thẻ **Lời đọc bằng giọng cá nhân**.
- Công việc đang để Flow đọc lời (hoặc không lời) và **chưa gửi cảnh nào lên Flow** có nút **Dùng giọng cá nhân cho video này** ở cùng thẻ: kịch bản được viết lại thành lời thuyết minh rồi đọc bằng giọng đã chọn. Đã gửi cảnh lên Flow thì không chuyển được (clip đã có lời Flow đọc); hãy tạo công việc mới.
- VoxCPM2 trên card 6 GB chậm: video ~48 giây lời đọc có thể mất khoảng 15–25 phút cho bước này.

### Hình và tiếng

- Chế độ này là **giọng kể ngoài hình**. Prompt clip yêu cầu không có lời nói, và khi dựng **toàn bộ tiếng của clip bị tắt** (kể cả tiếng động tự nhiên), chỉ còn lời đọc.
- **Không hỗ trợ nhân vật nói khớp khẩu hình** bằng giọng cá nhân. Prompt không đảm bảo tuyệt đối: nếu clip vẫn có người mấp máy miệng, hãy sửa hoặc tạo lại cảnh đó.

## Kiểm tra lời đọc

Văn bản nghe thử mặc định có tên nguyên liệu, số và đơn vị, câu hỏi, câu hướng dẫn và câu kết.

Khi nghe thử, kiểm tra báo lỗi không khóa nút **Duyệt** (người nghe quyết định, hộp xác nhận sẽ nhắc lỗi). Trong công việc dựng video, lỗi chặn làm công việc tạm dừng.

| Kiểm tra | Cách làm | Giới hạn |
|---|---|---|
| Nhịp đọc | Âm tiết trên giây của đoạn có lời | Chỉ bắt được lỗi rõ rệt |
| Thiếu/lặp từ | faster-whisper trên máy nghe lại và so chữ | Cần cài công cụ này; máy nghe cũng có thể sai |
| Giống giọng mẫu | Cosine của mô hình CAM++ | Cần tải mô hình; điểm số chỉ để tham khảo, ngưỡng chưa hiệu chỉnh cho giọng tổng hợp |
| Phát âm tiếng Việt, độ ổn định | **Người nghe** | Không có kiểm tra tự động |

## Đã chạy thử

Ngày 02/12/2026, `vieneu==3.8.6`, dữ liệu tạm, mẫu giọng là **một giọng dựng sẵn của VieNeu** (không phải bản thu của người thật):

- Cài đặt và chạy thử với `HF_HUB_OFFLINE=1` đạt. Chưa thử khi rút hẳn mạng.
- Tạo hồ sơ, đọc đoạn thử 16 giây (mất khoảng 17 giây trên CPU): máy nghe khớp 98% số từ, điểm so giọng 0,882.
- Mở lại bằng tiến trình mới: hồ sơ còn và đọc được câu mới.
- Dựng một video 10 giây có lời đọc, bằng **trang Flow giả**. Chưa dựng bằng Flow thật.

**Hạn chế đã thấy: câu ngắn đọc kém.** Với các câu 3–5 chữ ("Rửa sạch nho", "Ép và rót ra ly"), máy nghe nhận ra rất ít từ, kể cả khi dùng giọng dựng sẵn không nhân bản; công việc tạm dừng với `VOICE_CHECK_FAILED`. Chưa rõ bao nhiêu là do giọng đọc sai và bao nhiêu là do máy nghe sai (cần người nghe). Trong video thử, ba câu đủ ý (4–9 chữ) qua được kiểm tra, nhưng câu nào cũng có cảnh báo lệch 1–2 từ. Nên viết lời mỗi cảnh thành câu đủ ý và nghe kỹ khi duyệt.

**Người dùng nghe bản nhân bản của VieNeu và thấy giọng khác hẳn bản mẫu**, dù máy chấm khớp 92% số từ và điểm so giọng 0,793. Vậy điểm so giọng **không phản ánh được** độ giống mà tai người cảm nhận.

### VoxCPM2

Ngày 02/12/2026, `voxcpm==2.0.3`, `torch==2.8.0+cu128`, RTX 3060 Laptop 6 GB. Mẫu là bản thu 36 giây người dùng đã tải lên; cùng đoạn thử 252 ký tự như bản nghe thử VieNeu của người dùng, chia 2 đoạn, `cfg_value=2.0`, 10 bước, hạt giống 42:

| Cách lấy mẫu | Lời đọc dài | Thời gian xử lý | Bộ nhớ card cao nhất | Máy nghe khớp | Điểm so giọng |
|---|---|---|---|---|---|
| 15,7 giây đầu | 18,8 s | 318 s | 6,8 GB | 96,9% | 0,804 |
| 15,7 giây đầu + chép lời | 16,7 s | 331 s | 6,6 GB | 93,8% | 0,803 |
| Cả 36 giây | 18,8 s | 410 s | 7,7 GB | 95,4% | 0,781 |
| (VieNeu, 8 giây đầu, để so) | 16,1 s | — | CPU | 92,3% | 0,793 |

- Cài đặt và chạy thử với `HF_HUB_OFFLINE=1` đạt. Chưa thử khi rút hẳn mạng.
- **Rất chậm**: 17–32 giây xử lý cho mỗi giây lời đọc, cộng khoảng 25 giây nạp mô hình mỗi lần gọi. Một phút lời đọc mất khoảng 17–32 phút.
- Chạy qua đúng đường của ứng dụng (`create_voice` rồi `narration.synthesize`) đạt: tạo giọng 56 giây, đọc lại đoạn thử 18,8 giây mất 593 giây (chậm hơn lần đầu, có thể do lúc đó máy đang chạy việc khác và thiếu RAM); mẫu được cắt ở 15,73 giây.
- Bộ nhớ card cần **vượt 6 GB**; Windows lấn sang RAM hệ thống nên mới chạy được, và đó là lý do chậm. Trong lúc đọc, đừng chạy việc khác dùng card đồ họa.
- Ứng dụng chọn cách thứ nhất (mẫu ~16 giây, không chép lời): nhanh và nhẹ hơn dùng cả 36 giây; thêm chép lời không cải thiện số đo mà lại phải sửa lời chép cho đúng.
- Điểm so giọng của VoxCPM2 và VieNeu gần như bằng nhau, nên **chỉ tai người mới phân biệt được**. Các file thử đã được xóa theo yêu cầu của người dùng.

## Công cụ đang kết nối: VieNeu-TTS v3 Turbo

Thông tin lấy từ tài liệu công khai, tra ngày 02/12/2026.

| Mục | Nội dung |
|---|---|
| Tiếng Việt | Có, kèm xen tiếng Anh |
| Cách tạo giọng | Nhân bản từ đoạn mẫu ngắn, không cần chép lời, không huấn luyện |
| Chạy | CPU qua ONNX, âm thanh 48 kHz; mỗi đoạn tối đa 256 ký tự |
| Giấy phép | Apache-2.0, phải ghi công |
| Chi phí | Không tính phí |
| Xóa dữ liệu | Chỉ có file trên máy |
| Offline | Thiết kế để chạy offline sau khi tải; `setup_voice.ps1` chạy thử không mạng và chỉ đánh dấu đã cài khi đạt |
| Phiên bản ghim | `vieneu==3.8.6` |

Nguồn: <https://pypi.org/project/vieneu>, <https://github.com/pnnbao97/VieNeu-TTS>, <https://huggingface.co/pnnbao-ump/VieNeu-TTS-v3-Turbo>.

Các lệnh gọi trong `app\voice_worker\vieneu_worker.py` đã đối chiếu với gói 3.8.6 đã cài.

## Công cụ đang kết nối: VoxCPM2

| Mục | Nội dung |
|---|---|
| Tiếng Việt | Có trong danh sách ngôn ngữ của mô hình |
| Cách tạo giọng | Nhân bản từ đoạn mẫu, không bắt buộc chép lời, không huấn luyện |
| Chạy | Card NVIDIA (CUDA), âm thanh 48 kHz. Tài liệu ghi cần khoảng 8 GB bộ nhớ card; ứng dụng không tự chuyển sang CPU |
| Độ dài mỗi đoạn | Tài liệu không nêu giới hạn; ứng dụng tự chia đoạn tối đa 256 ký tự |
| Giấy phép | Apache-2.0 |
| Chi phí | Không tính phí |
| Xóa dữ liệu | Chỉ có file trên máy |
| Offline | Nạp mô hình từ thư mục trên máy với `HF_HUB_OFFLINE=1`; `setup_voxcpm.ps1` chạy thử không mạng và chỉ đánh dấu đã cài khi đạt |
| Phiên bản ghim | `voxcpm==2.0.3`, `torch==2.8.0` (CUDA 12.8), mô hình `openbmb/VoxCPM2` bản `7936080b` |

Nguồn: <https://pypi.org/project/voxcpm>, <https://github.com/OpenBMB/VoxCPM>, <https://huggingface.co/openbmb/VoxCPM2>.

Các lệnh gọi trong `app\voice_worker\voxcpm_worker.py` đã đối chiếu với gói 2.0.3 đã cài. Tài liệu trên GitHub mới hơn bản này (ví dụ tham số `seed`); bản 2.0.3 không có tham số đó nên ứng dụng đặt hạt giống trực tiếp cho PyTorch.

## Phương án khác đã xem xét (chưa tích hợp)

**Chạy trên máy**

- ViZipvoice: Apache-2.0, cần chép lời bản mẫu, không cài qua pip.
- F5-TTS ViVoice: giấy phép không cho dùng thương mại.
- viXTTS: giấy phép Coqui, yếu với câu ngắn.
- Fish Speech: bản miễn phí không cho dùng thương mại.

**Dịch vụ ngoài** (đều phải gửi bản thu đi, không chạy offline, có thể tính phí)

- Gemini API TTS nhân bản giọng: có tiếng Việt, yêu cầu bản ghi đọc câu đồng ý, gói trả phí, xóa được qua API, đóng dấu SynthID. <https://aistudio.google.com/docs/voice-replication>
- ElevenLabs, MiniMax: có tiếng Việt, trả phí.
- Google Chirp 3 và Azure personal voice: phải được duyệt quyền truy cập.
- FPT.AI, Viettel AI: không tìm thấy API nhân bản giọng chính thức. Vbee có tính năng nhân bản, chưa kiểm chứng API.

**Gói Google AI Pro / Flow Pro không bao gồm API nhân bản giọng.** Ứng dụng không tự mua gói và không tự chuyển sang dịch vụ trả phí.

## Thêm công cụ khác

Viết một lớp theo `VoiceProvider` trong `app\connectors\`, đăng ký bằng `voice_base.register`. Công cụ ngoài máy phải khai `kind="api"` và `sends_to`, ứng dụng sẽ yêu cầu đồng ý trước khi gửi bản thu. Khóa API đọc từ biến môi trường.
