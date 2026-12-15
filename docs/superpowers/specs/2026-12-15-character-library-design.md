# Hồ sơ nhân vật — thiết kế ngắn

## Mục đích
Giữ đúng mặt/trang phục nhân vật qua mọi cảnh và qua nhiều phim (một kênh làm nhiều tập cùng bộ nhân vật). Lỗi nặng nhất của demo là nhân vật đổi mặt giữa các cảnh.

## Mục tiêu
- Trang **Nhân vật**: thẻ tên + ngoại hình cố định + 1–2 ảnh mẫu; thêm/sửa/xóa. Lưu `data/characters.json`, ảnh ở `data/characters/`.
- Trang **Kịch bản**: sau Chia cảnh, nhân vật trùng tên thư viện (không phân biệt hoa thường) tự lấy ngoại hình + ảnh thư viện, có nhãn "từ thư viện". Nút "Lấy từ thư viện" thêm nhân vật có sẵn; "Lưu vào thư viện" cho nhân vật mới (kèm chọn ảnh).
- Ảnh mẫu tự gom từ nhân vật thư viện có trong kịch bản, ưu tiên nhân vật xuất hiện nhiều cảnh, tối đa 8; quá thì báo nhân vật bị bỏ ảnh.
- Ảnh gắn tên: ghi chú chuỗi liệt kê "Ảnh 1: Phong Ca…", prompt cảnh ghi "Phong Ca (giống ảnh mẫu 1, 2): …".
- Tùy chọn "Gửi lại ảnh mẫu mỗi N cảnh" (mặc định tắt).

## Không làm
- Khung hình cuối → khung hình đầu cảnh sau.
- Ảnh tải lên tạm không qua thư viện (bỏ ô ảnh mẫu rời ở trang Kịch bản; muốn dùng ảnh thì lưu nhân vật vào thư viện).

## Ràng buộc
- Ảnh PNG/JPG/WEBP ≤ 5 MB, ≤ 2 ảnh/nhân vật, tổng gửi một chuỗi ≤ 8 ảnh / 20 MB (giới hạn `validate_references`).
- Tên nhân vật duy nhất trong thư viện (không phân biệt hoa thường), ≤ 200 nhân vật.
- Chuỗi đồng bộ hiện chặn bộ ảnh khác bộ đã gửi; gửi lại đúng bộ cũ thì hợp lệ.

## Cách làm đã cân nhắc
1. **Backend lưu thư viện, gom ảnh khi tạo lô (chọn).** Trang Kịch bản chỉ gửi `library_id`; backend đọc ảnh, xếp thứ tự, ghi nhãn vào ghi chú chuỗi. Bản nháp trình duyệt không phải chứa ảnh base64 (localStorage ~5 MB).
2. Lưu thư viện trong localStorage: không cần backend nhưng mất khi đổi máy/trình duyệt, ảnh làm tràn bộ nhớ.
3. Thêm trường nhãn ảnh xuyên suốt `VideoRequest`/`generation_prompts`: chính xác hơn nhưng chạm nhiều file; ghi chú chuỗi đã được chèn vào mọi cảnh nên đủ.

## Gửi lại ảnh
Lô đánh dấu cảnh cần gửi lại (`resend_refs`); `VideoRequest.resend_references` → `coherent_generate` đính lại bộ ảnh dù đã gửi.
