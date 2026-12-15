# Ghép phim + phụ đề Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ghép video đã chọn trong Thư viện thành một phim có phụ đề, xuất vào `data/media`.

**Architecture:** Module `film_merge.py` gồm hàm thuần (tạo SRT, dựng lệnh ffmpeg) + `install(g)` đăng ký API chạy ghép ở thread nền, một lượt một lúc. Trang Thư viện web thêm chế độ chọn + hộp thoại Ghép phim gọi API và theo dõi tiến độ.

**Tech Stack:** Python/FastAPI, ffmpeg (qua `imageio-ffmpeg` hoặc PATH), Next.js + shadcn/ui.

**Spec:** `docs/superpowers/specs/2026-12-15-film-merge-design.md`

## Global Constraints
- Đầu ra: `phim_YYYYMMDD_HHMM.mp4` (+ `.srt` cùng tên) trong `CFG.media_dir`; trùng tên thì thêm `_2`, `_3`.
- Chuẩn hóa mọi cảnh: 1280x720, 24fps, giữ tỷ lệ + viền đen (`scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24`), audio 48kHz stereo AAC; cảnh không có audio thì chèn im lặng (`anullsrc`).
- Crossfade 0.5s khi bật.
- Tên file đầu vào: chỉ tên trần, phải tồn tại trong `media_dir`, đuôi `.mp4/.webm/.mov`.
- Tối đa 100 cảnh; trim mỗi đầu 0–5s; cảnh sau trim phải còn ≥ 1s (và > 0.5s crossfade).
- Quyền: `webauth.require_role("member")`.
- Thông báo lỗi tiếng Việt.

## Review Focus
- Cảnh không có track audio → ffmpeg lỗi nếu concat audio thẳng; phải chèn im lặng. Test: Task 2 `test_merge_clip_without_audio`.
- Đường dẫn Windows có dấu `:` / `\` trong filter `subtitles=` → ffmpeg parse sai; chạy ffmpeg với `cwd` = thư mục tạm và tham chiếu `subs.srt` tương đối. Test: Task 2 `test_merge_burn_subtitles`.
- Ô lời thoại trống ở vài cảnh → bỏ qua, không sinh cue rỗng. Test: Task 1 `test_srt_skips_empty_scenes`.
- Bấm Xuất hai lần → lượt thứ hai trả 409, không chạy song song. Test: Task 3 `test_second_job_rejected_while_running`.
- Thiếu ffmpeg → API trả 503 "Chưa có ffmpeg…" thay vì 500. Test: Task 3 `test_missing_ffmpeg_returns_503`.

---

### Task 1: Hàm thuần — thời lượng, SRT, offset crossfade

**Files:**
- Create: `film_merge.py`
- Test: `tests/test_film_merge.py`

**Interfaces:**
- Produces:
  - `Scene = dict` với khóa `name: str, text: str, trim_start: float, trim_end: float, duration: float` (duration = độ dài gốc, do caller probe).
  - `scene_lengths(scenes: list[dict]) -> list[float]` — `duration - trim_start - trim_end`.
  - `build_srt(scenes: list[dict], crossfade: float) -> str` — mỗi cảnh: tách `text` theo dòng, bỏ dòng trống, chia đều độ dài cảnh; cảnh i bắt đầu tại `sum(len[:i]) - i*crossfade`. Định dạng `HH:MM:SS,mmm`. Đánh số cue từ 1 liên tục.
  - `validate_scenes(media_dir: str, scenes: list[dict]) -> None` — raise `ValueError` (thông báo tiếng Việt) theo Global Constraints, trừ ràng buộc độ dài (cần duration).

- [ ] **Step 1: Viết test**

```python
def test_srt_even_split():
    s=[{'name':'a.mp4','text':'Câu một\nCâu hai','trim_start':0,'trim_end':0,'duration':10}]
    assert build_srt(s,0) == "1\n00:00:00,000 --> 00:00:05,000\nCâu một\n\n2\n00:00:05,000 --> 00:00:10,000\nCâu hai\n"

def test_srt_offsets_with_trim_and_crossfade():
    s=[{'name':'a.mp4','text':'A','trim_start':1,'trim_end':1,'duration':10},
       {'name':'b.mp4','text':'B','trim_start':0,'trim_end':0,'duration':10}]
    out=build_srt(s,0.5)
    assert "00:00:00,000 --> 00:00:08,000\nA" in out
    assert "00:00:07,500 --> 00:00:17,500\nB" in out

def test_srt_skips_empty_scenes():
    s=[{'name':'a.mp4','text':'  \n','trim_start':0,'trim_end':0,'duration':10},
       {'name':'b.mp4','text':'X','trim_start':0,'trim_end':0,'duration':10}]
    assert build_srt(s,0) == "1\n00:00:10,000 --> 00:00:20,000\nX\n"

def test_validate_rejects_bad_names(tmp_path):
    (tmp_path/'ok.mp4').write_bytes(b'x')
    for bad in ['../x.mp4','sub/ok.mp4','missing.mp4','ok.png']:
        with pytest.raises(ValueError): validate_scenes(str(tmp_path),[{'name':bad,'text':'','trim_start':0,'trim_end':0}])
    with pytest.raises(ValueError): validate_scenes(str(tmp_path),[{'name':'ok.mp4','text':'','trim_start':6,'trim_end':0}])
    with pytest.raises(ValueError): validate_scenes(str(tmp_path),[])
    validate_scenes(str(tmp_path),[{'name':'ok.mp4','text':'','trim_start':0,'trim_end':0}])
```

- [ ] **Step 2:** `.venv/Scripts/python -m pytest tests/test_film_merge.py -q` → FAIL (import lỗi).
- [ ] **Step 3:** Viết `scene_lengths`, `build_srt`, `validate_scenes` trong `film_merge.py`.
- [ ] **Step 4:** Chạy lại → PASS.
- [ ] **Step 5:** Commit `film_merge.py tests/test_film_merge.py`.

### Task 2: Chạy ffmpeg — probe + ghép

**Files:**
- Modify: `film_merge.py`, `requirements.txt` (thêm `imageio-ffmpeg>=0.5`)
- Test: `tests/test_film_merge.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `ffmpeg_exe() -> str | None` — `imageio_ffmpeg.get_ffmpeg_exe()` nếu import được, rồi `shutil.which('ffmpeg')`, không có trả `None`.
  - `probe(ff: str, path: str) -> tuple[float, bool]` — (duration giây, có audio) bằng cách parse stderr của `ff -i path` (`Duration: HH:MM:SS.xx`, dòng `Audio:`).
  - `merge(ff: str, media_dir: str, scenes: list[dict], crossfade: bool, subtitle_mode: str, srt_text: str | None, on_progress: Callable[[float], None]) -> str` — trả tên file mp4 đã tạo. `subtitle_mode ∈ {'burn','soft','none'}`. `srt_text` có giá trị thì dùng thay `build_srt`. Luôn ghi `.srt` cạnh mp4 khi có cue. Ghi vào file tạm rồi rename; lỗi thì xóa file dở. Raise `RuntimeError` với dòng lỗi cuối của ffmpeg.
- Cách dựng: một lệnh ffmpeg, mỗi cảnh một input `-ss trim_start -t len -i`. `filter_complex`: chuẩn hóa từng cảnh (Global Constraints) → `concat` khi không crossfade, hoặc chuỗi `xfade=transition=fade:duration=0.5:offset=…` + `acrossfade=d=0.5`. Burn: thêm `subtitles=subs.srt:force_style='FontName=Arial,FontSize=22,Outline=2'`, `cwd` = thư mục tạm chứa `subs.srt`. Soft: thêm input srt, `-c:s mov_text`. Mã hóa `libx264 -preset veryfast -crf 20`, `aac 160k`, `-movflags +faststart`. Tiến độ: parse `time=` trong stderr / tổng độ dài.

- [ ] **Step 1: Viết test** (skip toàn bộ nếu `ffmpeg_exe()` là None). Fixture sinh 2 clip 2s bằng lavfi: `testsrc=size=640x360:rate=30` + `sine` (có audio) và một clip 1280x720 không audio.

```python
def test_merge_concat_and_soft_subs(tmp_path, clips):
    name=merge(FF,str(tmp_path),scenes(clips,text='Xin chào'),False,'soft',None,lambda p:None)
    dur,has_audio=probe(FF,str(tmp_path/name))
    assert re.fullmatch(r'phim_\d{8}_\d{4}(_\d+)?\.mp4',name) and abs(dur-4)<0.3 and has_audio
    assert (tmp_path/name).with_suffix('.srt').read_text('utf-8').startswith('1\n')

def test_merge_crossfade_shortens(tmp_path, clips):
    dur,_=probe(FF,str(tmp_path/merge(FF,str(tmp_path),scenes(clips),True,'none',None,lambda p:None)))
    assert abs(dur-3.5)<0.3

def test_merge_burn_subtitles(tmp_path, clips): ...   # 'burn' chạy được, không lỗi path, có mp4
def test_merge_clip_without_audio(tmp_path, clips): ... # clip không audio ghép với clip có audio → có audio, dài đúng
def test_merge_failure_leaves_no_file(tmp_path, clips): ... # input hỏng (file .mp4 rác) → RuntimeError, không còn phim_*.mp4
```

- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Viết `ffmpeg_exe`, `probe`, `merge`; thêm `imageio-ffmpeg>=0.5` vào `requirements.txt`; `pip install` vào `.venv`.
- [ ] **Step 4:** Chạy → PASS.
- [ ] **Step 5:** Commit.

### Task 3: API nền

**Files:**
- Modify: `film_merge.py` (thêm `install(g)`), `app.py` (đăng ký ngay sau `_install_generation_sequence(globals())`)
- Test: `tests/test_film_merge_api.py`

**Interfaces:**
- Consumes: Task 1–2; `g['app']`, `g['CFG'].media_dir`, `g['webauth'].require_role`.
- Produces:
  - `POST /admin/films` body `{scenes:[{name,text,trim_start,trim_end}], crossfade: bool, subtitle_mode: 'burn'|'soft'|'none', srt?: str}` → `{id}`. 400 khi validate lỗi (kể cả độ dài sau trim, kiểm bằng `probe`), 409 "Đang ghép một phim khác" khi có job chạy, 503 "Chưa có ffmpeg. Chạy lại 01_CAI_DAT.bat" khi thiếu ffmpeg.
  - `GET /admin/films/{id}` → `{id, status: 'running'|'done'|'error', progress: float 0..1, filename?: str, url?: str, error?: str}`; 404 khi không có. Jobs giữ trong dict bộ nhớ (`# ponytail: mất khi khởi động lại, đủ cho một lượt ghép`).

- [ ] **Step 1: Viết test** dựng `FastAPI()` riêng, `g={'app':app,'CFG':SimpleNamespace(media_dir=tmp),'webauth':SimpleNamespace(require_role=lambda r:(lambda:{'role':'owner'}))}`, `install(g)`, `TestClient`. Monkeypatch `film_merge.merge` bằng hàm chờ `threading.Event`.
  - `test_job_lifecycle`: POST → 200 id; GET → running; set event → GET done, `filename`.
  - `test_second_job_rejected_while_running`: POST lần 2 khi đang chạy → 409.
  - `test_invalid_scene_400`: tên `../x.mp4` → 400.
  - `test_missing_ffmpeg_returns_503`: monkeypatch `ffmpeg_exe` trả None → 503.
- [ ] **Step 2:** Chạy → FAIL.
- [ ] **Step 3:** Viết `install(g)` + dòng đăng ký trong `app.py`.
- [ ] **Step 4:** Chạy → PASS; chạy cả `tests/test_film_merge*.py tests/test_media_retention.py`.
- [ ] **Step 5:** Commit.

### Task 4: Giao diện Thư viện

**Files:**
- Modify: `frontend/app/library/page.tsx`, `frontend/lib/types.ts` (thêm `FilmJob`)
- Create: `frontend/components/film-dialog.tsx`

**Interfaces:**
- Consumes: Task 3 API.
- Produces: `FilmDialog({ items: MediaItem[], open, onOpenChange, onDone: () => void })`.
- Hành vi: nút "Ghép phim" trên đầu trang bật chế độ chọn (ô tích trên thẻ video, ảnh không chọn được); nút "Ghép N cảnh" mở dialog. Dialog: danh sách cảnh theo thứ tự chọn, nút ↑/↓ để đổi thứ tự, mỗi cảnh: thumbnail nhỏ, textarea "Lời thoại (mỗi dòng một câu)", 2 ô số "Cắt đầu / Cắt cuối (giây)". Phía dưới: checkbox "Chuyển cảnh mờ", select phụ đề (In vào hình / Track phụ đề / Không), nút "Nạp .srt" (đọc file text, khi có thì ẩn textarea và ghi chú "Dùng file .srt"). "Xuất" → POST, poll GET mỗi 1s, hiện `Progress`; xong → toast + `onDone()` tải lại Thư viện, mở preview phim mới; lỗi → toast lỗi.

- [ ] **Step 1:** Viết component + sửa trang.
- [ ] **Step 2:** `cd frontend && npm run lint && npm run build` → không lỗi.
- [ ] **Step 3:** Chạy dịch vụ, mở Thư viện trong browser pane: chọn 3 video, ghép có phụ đề in vào hình → phim mới hiện trong Thư viện, phát được, phụ đề tiếng Việt có dấu.
- [ ] **Step 4:** Commit.

### Task 5: Chạy thử với 36 cảnh demo
- [ ] Gọi `merge` trực tiếp với 36 file demo (scratchpad), lời thoại lấy từ `transcript.txt` đã lọc, crossfade bật, burn. Kỳ vọng: phim ~342s (36×10 − 35×0.5), phụ đề đúng cảnh. Lấy vài frame kiểm tra phụ đề có dấu.
