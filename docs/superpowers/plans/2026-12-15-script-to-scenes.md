# Kịch bản → cảnh Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Dán kịch bản → Muse chia cảnh → sửa bảng → tạo lô video chuỗi đồng bộ; lời thoại theo sang Ghép phim.

**Architecture:** `script_scenes.py` chứa hàm thuần (prompt chia cảnh, đọc JSON, prompt cảnh) và `install(g)` thêm 2 endpoint. `batch_addon` tách phần tạo lô thành `create_from(d)` và lưu `dialogue` theo cảnh. `/admin/media` trả `dialogue`. Trang web `/script` mới.

**Tech Stack:** FastAPI, Muse chat qua `chat_completions` nội bộ, Next.js + shadcn/ui.

**Spec:** `docs/superpowers/specs/2026-12-15-script-to-scenes-design.md`

## Global Constraints
- ≤ 100 cảnh, ≤ 20 nhân vật, kịch bản ≤ 30000 ký tự, `scene_count` 1–100 hoặc null.
- Lô tạo ra: `kind='video'`, `generation_mode='coherent'`, `concurrency=1`, `prompt_language='vi'`, `duration=10`.
- Quyền: `webauth.require_role("member")`. Lỗi tiếng Việt.

## Review Focus
- Muse trả JSON trong ```json + chữ dẫn → vẫn đọc được. Test: Task 1 `test_parse_fenced_json_with_chatter`.
- Muse trả JSON hỏng / thiếu `scenes` → 502 với thông báo "AI trả về không đúng định dạng". Test: Task 1 `test_parse_rejects_garbage`, Task 2 `test_split_bad_reply_502`.
- Cảnh nhắc tên nhân vật không có trong hồ sơ → prompt vẫn tạo, bỏ qua ngoại hình của tên lạ. Test: Task 1 `test_scene_prompt_unknown_character`.
- Cảnh không lời thoại → prompt ghi rõ không có lời nói, `dialogue` rỗng. Test: Task 1 `test_scene_prompt_no_dialogue`.
- `dialogues` khác độ dài `prompts` khi tạo lô → 400. Test: Task 2 `test_batch_dialogues_length_mismatch`.

---

### Task 1: Hàm thuần `script_scenes.py`
**Files:** Create `script_scenes.py`, `tests/test_script_scenes.py`
**Produces:**
- `split_prompt(script: str, scene_count: int | None) -> str` — yêu cầu Muse chỉ trả JSON `{"characters":[{"name","look"}],"scenes":[{"visual","characters","dialogue":[{"speaker","line"}],"camera"}]}`, giữ lời thoại có sẵn, mỗi cảnh ~10 giây.
- `parse_reply(text: str) -> dict` — lấy khối từ `{` đầu tới `}` cuối (bỏ fence), `json.loads`, chuẩn hóa chuỗi (strip, mặc định `''`/`[]`), bỏ dòng thoại rỗng; raise `ValueError('AI trả về không đúng định dạng…')` khi không có `scenes` hợp lệ; cắt theo giới hạn.
- `scene_prompt(scene: dict, characters: list[dict]) -> str`, `continuity_notes(characters) -> str`, `dialogue_text(scene) -> str` (các `line` nối `\n`).
- [ ] Test (fenced JSON + chatter, garbage, unknown character, no dialogue, prompt chứa `look` của nhân vật có mặt và `X nói: «…»`, `dialogue_text`). → FAIL → code → PASS → commit.

### Task 2: Endpoint + lô lưu lời thoại
**Files:** Modify `script_scenes.py` (install), `batch_addon.py` (`create_from`, `dialogues`, `g['create_batch']`, `g['_batch_dialogue_for']`), `app.py` (đăng ký sau batch; `/admin/media` thêm `dialogue`); Test `tests/test_script_scenes_api.py`
**Produces:**
- `POST /admin/script/split {script, scene_count?}` → `{characters, scenes}`; 502 khi Muse lỗi/JSON hỏng.
- `POST /admin/script/batch {characters, scenes, size, account_id?, reference_images?, reference_roles?}` → `{id}` (id lô).
- `batch create_from(d)` nhận `dialogues: list[str]` tùy chọn, cùng độ dài `prompts`, lưu `item['dialogue']`.
- [ ] Test với `g` giả: split gọi `chat_completions` giả trả JSON → 200; trả rác → 502; batch gọi `create_batch` giả nhận đúng prompts/notes/dialogues/mode; `create_from` báo 400 khi lệch độ dài. → PASS → commit.

### Task 3: Trang `/script` + Ghép phim tự điền
**Files:** Create `frontend/app/script/page.tsx`; Modify `frontend/components/app-shell.tsx` (menu "Kịch bản"), `frontend/lib/types.ts`, `frontend/components/film-dialog.tsx` (khởi tạo `text` từ `item.dialogue`).
- Bản nháp (kịch bản + bảng) giữ trong `localStorage` (try/catch).
- [ ] `npx eslint` + `npx tsc --noEmit` + `npm run build` sạch; chạy thử trên bản test riêng với Muse giả không có → kiểm tra UI bằng dữ liệu dán tay JSON; commit.
