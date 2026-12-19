# Cover ChatGPT Brain Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a Cover project send frame analysis, prompt writing and take judging to a logged-in ChatGPT web tab, falling back to Muse.

**Architecture:** New `chatgpt_web.py` launches a visible Chrome (own port + profile) and drives chatgpt.com's composer over CDP. `vision_chat` in `viral_cover.py` picks the brain from `project['brain']` and falls back to Muse with a note.

**Tech Stack:** Python, existing `cdp.CDP`, FastAPI, Next.js page `frontend/app/cover/page.tsx`.

**Spec:** `docs/superpowers/specs/2026-12-19-cover-chatgpt-brain-design.md`

## Global Constraints
- ChatGPT Chrome separate from Muse Chrome: port `MUSE2API_CHATGPT_CDP_PORT` default `19211`, profile `<profile_root>/chatgpt`, NOT headless.
- Start URL `MUSE2API_CHATGPT_URL` default `https://chatgpt.com/` (user may put `?model=...` to pin Astra).
- No calls to chatgpt.com internal API, no anti-bot bypass. Challenge page → error telling user to solve it in the window.
- One ChatGPT request at a time (module lock).
- UI warns: OpenAI terms forbid automating ChatGPT web; use a spare account.

## Review Focus
- Not logged in → clear error "Chưa đăng nhập ChatGPT", falls back to Muse with note.
- User closed the ChatGPT window → next call relaunches Chrome.
- Reply still streaming when read → only read after stop button gone and text stable.
- Old answer read as new → count assistant messages before sending; require a new one.
- Project files without `brain` key → treated as `muse`.

---

### Task 1: `chatgpt_web.py`

**Files:** Create `chatgpt_web.py`; Modify `config.py`; Test `tests/test_chatgpt_web.py`

**Interfaces — Produces:**
- `class ChatGPTError(RuntimeError)`
- `open_login() -> None` — launch/focus the window on the start URL.
- `status() -> dict` — `{'running': bool, 'logged_in': bool, 'challenge': bool}`; never launches Chrome.
- `chat(prompt: str, images: list[str], timeout: int = 600) -> str` — images are data URLs; new chat each call.
- `pick_reply(before: int, msgs: list[str]) -> str | None` — pure: returns last message if `len(msgs) > before`, else None.

- [ ] Test `pick_reply(1, ['a'])` is None, `pick_reply(1, ['a', 'b'])` == 'b'; `data_files([...])` writes decoded bytes to temp jpg paths.
- [ ] Implement: launch like `engine.Engine._start_locked` minus `--headless`; attach images via `DOM.setFileInputFiles` on composer `input[type=file]`; type via `Input.insertText` into `#prompt-textarea`; click `[data-testid="send-button"]`; wait until `[data-testid="stop-button"]` gone and last `[data-message-author-role="assistant"]` text stable 3 polls.
- [ ] Run `python -m pytest tests/test_chatgpt_web.py -q` → pass. Commit.

### Task 2: Route `vision_chat`

**Files:** Modify `viral_cover.py`; Test `tests/test_viral_cover.py`

**Interfaces — Consumes:** `chatgpt_web.chat`, `chatgpt_web.ChatGPTError`. **Produces:** `vision_chat(prompt, images, brain='muse') -> tuple[str, str]` (reply, note). `PATCH /admin/cover/{pid}/brain` body `{'brain': 'muse'|'chatgpt'}`; `GET /admin/cover/chatgpt/status`; `POST /admin/cover/chatgpt/open`.

- [ ] Callers (`write_core`, `revise_core`, `score_core`) pass `p.get('brain', 'muse')`; non-empty note is prepended to `warnings` (write/revise) or stored as `review['note']` (judge).
- [ ] Test brain patch persists and rejects other values; with `brain='chatgpt'` and `chatgpt_web.chat` raising, write falls back to Muse and warnings start with the note.
- [ ] Run full `python -m pytest tests -q` → pass. Commit.

### Task 3: Cover page controls

**Files:** Modify `frontend/app/cover/page.tsx`

- [ ] Select "Não AI: Muse / ChatGPT" next to the limits controls, calls brain patch.
- [ ] When ChatGPT selected: status chip (Đã đăng nhập / Chưa đăng nhập / Cần xác minh) from status endpoint, button "Mở ChatGPT để đăng nhập", one-line ToS warning.
- [ ] `npx tsc --noEmit` in `frontend` → no errors. Verify in browser preview. Commit.

### Task 4: Live check
- [ ] User logs in once; run write prompt on a real project with ChatGPT; confirm reply parsed. Update the Cover Viral plan doc.
