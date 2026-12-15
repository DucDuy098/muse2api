# Khung hình cuối → khung hình đầu — thiết kế ngắn

## Mục đích
Cảnh nối liền (cùng nơi, cùng lúc, hành động tiếp diễn) phải bắt đầu đúng ở khung cuối cảnh trước để không nhảy vị trí, ánh sáng, trang phục.

## Mục tiêu
- Chia cảnh: JSON thêm `continues` (bool). AI đặt true khi cùng nơi, cùng lúc, hành động nối liền. Cảnh 1 luôn false.
- Bảng cảnh: ô "Nối tiếp cảnh trước" từ cảnh 2.
- Lô: cảnh có `continues` → lấy video cảnh trước (đã hoàn tất), cắt khung cuối (lùi 0.1 s), đính kèm sau bộ ảnh mẫu (nếu có) làm khung hình đầu. Prompt cảnh ghi rõ ảnh đính kèm cuối cùng là khung hình đầu.
- Không lấy được khung cuối → cảnh lỗi, lô chuỗi tạm dừng (như lỗi cảnh hiện nay).
- Ghép phim: cảnh nối tiếp mặc định cắt đầu 0.1 s.

## Không làm
- Tự kiểm tra Muse có bám khung đầu hay không.
- Nối khung cho lô độc lập (chỉ chuỗi đồng bộ).

## Ràng buộc
- Khung hình đầu không thuộc bộ ảnh mẫu (bộ ảnh mẫu chuỗi bị khóa theo hash); đi riêng qua `VideoRequest.first_frame`.
- Ảnh mẫu tối đa 8; khi lô vừa có cảnh nối tiếp vừa bật gửi lại ảnh mẫu thì ảnh mẫu tối đa 7 để lượt gửi lại + khung đầu ≤ 8.

## Cách làm đã cân nhắc
1. **Worker lô lấy khung khi gửi cảnh (chọn).** Lô chuỗi chạy lần lượt nên cảnh trước luôn xong trước khi gửi cảnh sau; ffmpeg đã có từ Ghép phim.
2. Cắt khung ngay khi mỗi cảnh hoàn tất và lưu sẵn: thêm trạng thái/tệp phải dọn, lợi ích không đáng.
3. Nối mọi cảnh hoặc chỉ tích tay: đã bàn, người dùng chọn AI đánh dấu + sửa tay.
