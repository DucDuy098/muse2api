# Cover Viral: ChatGPT web làm "não AI"

## Mục đích
Muse chat đang làm cả ba việc đọc frame, viết prompt, chấm take. Người dùng muốn ChatGPT (model Astra, tài khoản ChatGPT web) làm ba việc này để kết quả tốt hơn. Muse vẫn tạo ảnh/video.

## Mục tiêu
- Trang Cover có ô chọn "Não AI: Muse / ChatGPT", lưu theo project.
- Khi chọn ChatGPT: viết prompt, sửa prompt, chấm take đi qua ChatGPT web với đúng prompt + ảnh như hiện tại.
- Nút "Mở ChatGPT để đăng nhập": mở Chrome có cửa sổ, hồ sơ riêng; người dùng tự đăng nhập và chọn model Astra một lần. Hồ sơ giữ đăng nhập.
- ChatGPT lỗi (chưa đăng nhập, bị chặn, hết lượt, quá giờ) thì tự dùng Muse, và hiện cảnh báo cho biết take đó dùng Muse.

## Không làm
- Không có MCP Server (website vẫn điều khiển luồng).
- Không gọi API nội bộ chatgpt.com, không lách chống bot. Gặp ô xác minh: dừng, báo người dùng tự xử lý trong cửa sổ Chrome đó.
- Không tự chọn model qua code; dùng model người dùng đã chọn trong ChatGPT.
- Không hỗ trợ nhiều tài khoản ChatGPT.

## Ràng buộc
- Chrome ChatGPT tách khỏi Chrome Muse (Muse chạy headless và xóa cookie khi đổi tài khoản, `engine.py:332`). Port CDP và thư mục hồ sơ riêng.
- Cần máy có màn hình để đăng nhập; bản Docker/headless chỉ dùng được Muse.
- Rủi ro: điều khoản OpenAI cấm tự động hóa ChatGPT web, tài khoản có thể bị khóa. Ghi rõ trên UI, khuyên dùng tài khoản phụ.
- Mỗi lúc chỉ một yêu cầu tới ChatGPT (một lock).

## Các cách đã cân nhắc
1. **Chrome riêng, đăng nhập một lần, điều khiển giao diện qua CDP** — được chọn. Ít bị Cloudflare chặn nhất, giống cách điều khiển Muse.
2. Nạp cookie như Muse — cookie Cloudflare gắn trình duyệt/IP, hỏng nhanh.
3. Gọi thẳng API nội bộ — phải lách chống bot; loại.

## Cách làm (đã chốt)
- Module mới `chatgpt_web.py`: mở/kết nối Chrome bằng `cdp.CDP`, hàm `chat(prompt, images) -> str` (đính ảnh, gõ, gửi, chờ trả lời xong, trả text). Hàm `status()` cho biết đã đăng nhập chưa.
- `vision_chat` trong `viral_cover.py` là điểm duy nhất cả ba việc đi qua: chọn não theo project, ChatGPT lỗi thì gọi Muse.
- Cấu hình: port CDP và thư mục hồ sơ ChatGPT trong `config.py`.

## Để người làm tự quyết
Selector DOM của chatgpt.com, cách nhận biết trả lời đã xong, thời gian chờ mặc định, vị trí nút trên trang Cover.
