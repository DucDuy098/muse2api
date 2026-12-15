# Ghép phim + phụ đề — thiết kế ngắn

## Mục đích
Người dùng tạo nhiều cảnh video 10s (lô / chuỗi đồng bộ) rồi phải tự dựng bằng phần mềm khác. Tính năng này ghép các cảnh trong Thư viện thành một phim có phụ đề, xuất thẳng file để đăng.

## Mục tiêu
- Chọn video trong Thư viện (web), sắp thứ tự.
- Mỗi cảnh: ô lời thoại (mỗi dòng một câu, chia đều thời gian cảnh), cắt đầu/cuối (giây).
- Tùy chọn: chuyển cảnh mờ (crossfade), phụ đề in cứng hoặc track mềm. Nạp `.srt` có sẵn thay cho ô lời thoại.
- Xuất `phim_YYYYMMDD_HHMM.mp4` + `.srt` vào `data/media`, hiện trong Thư viện.
- Chuẩn hóa 1280x720 24fps (giữ tỷ lệ, thêm viền) khi cảnh lệch thông số.

## Không làm
- Whisper tự nghe lời thoại, TTS, nhạc nền, GUI desktop (code PySide không có trong repo).
- Gắn số cảnh vào file khi tạo.

## Ràng buộc
- ffmpeg lấy từ `imageio-ffmpeg` (thêm vào requirements) hoặc `ffmpeg` trên PATH; thiếu thì báo lỗi rõ.
- Ghép chạy nền, tối đa một lượt ghép cùng lúc; không chặn hàng đợi tạo Muse.
- Tên file đầu vào chỉ lấy từ `data/media` (chặn path traversal như `/admin/media/delete`).

## Cách làm đã cân nhắc
1. **ffmpeg chạy ở backend (chọn).** Một module `film_merge.py` dựng lệnh ffmpeg, endpoint `POST /admin/films` tạo task nền, `GET /admin/films/{id}` trả tiến độ. Dùng lại media dir + auth hiện có.
2. Ghép trong trình duyệt (ffmpeg.wasm): không cần cài gì trên server nhưng chậm, nặng ~30MB tải mỗi lần, khó in cứng phụ đề tiếng Việt.
3. Xuất project cho phần mềm dựng (CapCut/Premiere XML): người dùng vẫn phải mở phần mềm khác — trái mục đích.

## Phần để người làm tự quyết
- Font phụ đề in cứng: dùng font hệ thống Windows có dấu tiếng Việt (Arial) qua filter `subtitles` + `fontsdir`.
- Crossfade dùng `xfade`/`acrossfade`, mặc định 0.5s khi bật.
