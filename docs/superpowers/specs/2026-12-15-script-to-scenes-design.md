# Kịch bản → cảnh — thiết kế ngắn

## Mục đích
Người dùng có một câu chuyện/kịch bản và muốn ra phim nhiều cảnh như demo kiếm hiệp mà không tự viết từng prompt; nhân vật phải giữ giống nhau giữa các cảnh.

## Mục tiêu
- Trang web mới **Kịch bản**: dán truyện/kịch bản, chọn số cảnh (hoặc để AI quyết) → **Chia cảnh**.
- Muse chat trả JSON: hồ sơ nhân vật `{name, look}` + danh sách cảnh `{visual, characters[], dialogue[{speaker,line}], camera}`. Giữ lời thoại có sẵn, thiếu thì AI viết.
- Bảng sửa được: nhân vật (tên, ngoại hình), cảnh (mô tả, nhân vật, lời thoại dạng `Tên: câu` mỗi dòng, góc máy), thêm/xóa/đổi thứ tự.
- **Tạo lô video**: lô chế độ chuỗi đồng bộ (`coherent`, song song 1). Prompt mỗi cảnh = mô tả + ngoại hình đúng nhân vật có mặt + góc máy + `X nói: «…»`. Hồ sơ nhân vật → `continuity_notes`. Kèm ảnh mẫu nhân vật tùy chọn (≤ 8, vai trò `character`).
- Lời thoại từng cảnh lưu trong lô; Thư viện trả `dialogue` theo file, Ghép phim tự điền ô lời thoại.

## Không làm
- Ảnh mẫu riêng từng cảnh, nhiều lô song song, sửa trang Hàng loạt.
- Lưu bản nháp kịch bản phía server (chỉ giữ trong trình duyệt).

## Ràng buộc
- Muse chat và tạo video dùng chung `GEN_LOCK`: chia cảnh chờ lượt như chat thường.
- Muse có thể bọc JSON trong ```json hoặc thêm chữ thừa → bộ đọc phải tìm khối JSON và báo lỗi tiếng Việt rõ khi hỏng.
- Tối đa 100 cảnh, 20 nhân vật, kịch bản ≤ 30000 ký tự (giới hạn prompt chat hiện có).

## Cách làm đã cân nhắc
1. **Backend có hàm thuần + 2 endpoint (chọn).** `script_scenes.py`: dựng prompt chia cảnh, đọc JSON, dựng prompt cảnh/ghi chú chuỗi. `POST /admin/script/split` gọi `chat_completions` nội bộ; `POST /admin/script/batch` dựng prompt rồi gọi hàm tạo lô tách ra từ `batch_addon`. Test được bằng pytest.
2. Dựng prompt ở frontend rồi gọi thẳng `/admin/batches`: ít code backend nhưng không test bằng pytest, prompt nằm rải trong TSX.
3. Dùng Muse chat trên trang Chat rồi copy: không cần code nhưng người dùng tự dán JSON — trái mục đích.

## Để người làm tự quyết
- Lời thoại đưa sang Ghép phim: chỉ câu nói, không kèm tên người nói.
