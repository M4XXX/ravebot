# Event Posters, Part 2: Template Editor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Admins edit the poster template by drag and drop on the admin page, test it with any number of DJs and upload logo, QR code and fonts.

**Architecture:** A server-rendered aiohttp page plus one own script file that edits the template JSON in the browser. All validation and rendering stays on the server and reuses part 1.

**Tech Stack:** aiohttp, plain JavaScript (no libraries, no build step), Pillow, pytest, Playwright for the manual check.

**Spec:** `docs/superpowers/specs/2026-11-29-event-poster-design.md`. Requires part 1.

## Global Constraints

- No external scripts, styles or fonts. Script policy only on `/poster`: `script-src 'self'; connect-src 'self'; img-src 'self' blob: https://cdn.discordapp.com`; every other page keeps today's header.
- Existing session and CSRF protection on every route; all POSTs refuse during maintenance.
- Elements: title, date, subtitle, DJ lineup, club logo, QR code, footer, up to 10 own text boxes.
- Test lineup 1 to 100 DJs. Saving applies to all events.
- Uploads: logo and QR as in `bot/services/logo.py::process_logo`; fonts TTF or OTF up to 5 MB, at most 10.
- Same commit, test and branch rules as part 1.

## Review Focus

1. The browser sends a hand-made or oversized template: refused with a message, stored template unchanged (Task 2).
2. A broken or malicious font file: refused at upload; a stored font that fails later falls back to the default (Task 3).
3. Preview pressed repeatedly: renders run one at a time, the bot stays responsive (Task 2).
4. A box dragged outside the canvas or resized to nothing: clamped in the editor, rejected by the server otherwise (Tasks 2, 4).
5. A deleted font still named in the template: preview and posters render with the default (Task 3).

## File Structure

| File | Responsibility |
|---|---|
| `bot/web/poster_service.py` | Page data, validation, preview, uploads |
| `bot/web/poster_page.py` | HTML |
| `bot/web/poster_routes.py` | Routes, registered from `create_app` |
| `bot/web/static/poster-editor.js` | Editor |

---

### Task 1: Page and settings

**Files:** Create `bot/web/poster_service.py`, `poster_page.py`, `poster_routes.py`; Modify `bot/web/app.py`, `bot/web/pages.py` (navigation), `bot/web/service.py`, `tests/test_security_guard.py`; Test `tests/web/test_poster_routes.py`

**Interfaces — Produces:** `PosterPageService(ctx, bot)` with `async page_data() -> PosterPageData | None` (settings, missing requirements, template JSON, font ids, assets, upcoming events) and `async save_settings(raw: dict[str, str]) -> ActionResult` (keys `enabled`, `channel`, `general`, `start`; checkbox present = on). Routes `GET /poster`, `POST /poster/settings`.

- [ ] Tests: login required; page shows switches, channel and missing requirements; settings saved; bad channel id refused; CSRF; maintenance 503; guard test lists the routes.
- [ ] FAIL, implement, PASS. Commit `feat: poster admin page`.

### Task 2: Save and preview

**Files:** Modify the three poster web files, `bot/web/app.py` (`TEMPLATE_PATHS`, CSP per path); Test `tests/web/test_poster_routes.py`

**Interfaces — Produces:**
- `POST /poster/preview` fields `template`, `count` (empty or 1..100), `event` (id or empty) -> `image/jpeg`; 400 with text on `TemplateError`. `count` set -> `sample_data(count, …)`; otherwise the chosen real event; neither -> 6 samples. Background: the stored copy of that event's poster, else the newest collected channel image (downloaded without marking it used), else the neutral fill.
- `POST /poster/template/save` fields `template`, `confirm`: without `confirm`, a confirmation page naming `PosterService.affected_events(template)`; with `confirm=1` store and `notify_changed()`.
- `POST /poster/template/reset`: same confirmation, stores `default_template()`.

One preview renders at a time (`asyncio.Lock`), in a thread. Body limit for these paths: 64 KB.

- [ ] Tests: preview 1080x1920 JPEG; counts 1, 2, 20, 100 work, 0 and 101 refused; invalid and oversized template -> 400/413 and stored value unchanged; save asks first and shows the count; confirm stores; reset; CSP of `/poster` has `script-src 'self'`, `/` does not; concurrent previews do not overlap.
- [ ] FAIL, implement, PASS. Commit `feat: poster preview and template saving`.

### Task 3: Uploads

**Files:** Modify poster web files, `bot/web/app.py` (`UPLOAD_PATHS`), `bot/services/posters.py` (load assets and uploaded fonts into `FontLibrary`); Test `tests/web/test_poster_routes.py`, `tests/poster/test_fonts.py`

**Interfaces — Produces:** `POST /poster/assets/add` (`kind` = `club_logo|qr|font`, `file`), `POST /poster/assets/remove` (`id`). Uploaded font id `upload:<asset id>`. A font is accepted if `ImageFont.truetype` loads it, fontTools reads its cmap and a test string renders. The form states that the uploader is responsible for the licence.

- [ ] Tests: logo replaces the old one; non-image refused; text file named `.ttf`, 6 MB font and an 11th font refused; removed font in use renders with `michroma`; upload changes the poster digest.
- [ ] FAIL, implement, PASS. Commit `feat: poster logo, QR code and font uploads`.

### Task 4: Drag and drop editor

**Files:** Create `bot/web/static/poster-editor.js`; Modify `bot/web/poster_page.py`, `poster_routes.py` (`GET /static/poster-editor.js`), `Dockerfile` only if the file is not copied; Test `tests/web/test_poster_routes.py`

Layout as in the approved mockup: element list with switches and "Add own text" on the left, 9:16 canvas in the middle with the last preview as its background and one box per element, settings of the selected element on the right (text, font, colour, size, X, Y, width, height; lineup: both fonts, largest name size, time format, genre, logos, logo side, two-column threshold), whole-poster darkening and outline, "Test with N DJs" with minus and plus, event picker, Real preview, Save, Reset.

Contract: the template travels in `<script type="application/json" id="poster-template">` (escape `<`) and is written back into the hidden `template` field. Pointer events move and resize; coordinates are canvas pixels, rounded, clamped inside 1080x1920 with width and height >= 20. Arrow keys move the selected box by 1 px, with Shift by 10. Text is set with `textContent` only, never `innerHTML`. Leaving with unsaved changes asks first.

- [ ] Tests: script route serves JavaScript behind login; page embeds the stored template safely (a text containing `</script>` stays inside the JSON); no inline script or event handler attributes in the page.
- [ ] FAIL, implement, PASS.
- [ ] Browser check with Playwright against a locally started admin page: drag, resize, add and remove a text box, test with 2 and 20 DJs, save, reload shows the saved layout, no console or CSP errors. Screenshot to the scratchpad.
- [ ] Commit `feat: drag and drop poster editor`.

### Task 5: Documentation and verification

**Files:** `docs/user-guide.md`, `docs/developer-guide.md`, `CHANGELOG.md`

- [ ] Document the page, uploads and licence notice. Full suite, ruff, `scripts/smoke-container.sh` with podman.
- [ ] Owner checks the editor from their other computer.
- [ ] Commit `docs: poster editor`.
