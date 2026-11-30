# Poster Editor Improvements Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Faster poster editing: sample DJ logos, snapping guides, live preview, font for all, frosted glass behind any element, lineup time above the name.

**Architecture:** Two new template fields groups (frosted glass per element, lineup detail position) flow through the existing template model, digest and Pillow renderer; everything else is editor JavaScript on top of the existing `/poster/preview` endpoint, which already renders unsaved templates.

**Tech Stack:** Python 3.13, Pillow, aiohttp, plain JavaScript (no libraries), pytest, Playwright for the browser check.

**Spec:** `docs/superpowers/specs/2026-11-30-poster-editor-and-admin-pages-design.md`, Part A.

## Global Constraints

- New template fields must not change the content digest of a poster whose template does not use them (otherwise every approved poster goes back to review). Stored templates without the fields load with defaults.
- Defaults: frosted glass off, blur 16 (range 0–40), tone +30 (range −100 black … +100 white); lineup time below the name.
- Frosted area: box plus 12 px margin, clipped to the canvas, corner radius 16.
- Snapping: within 8 canvas px (canvas 1080x1920); each guide snaps once per drag; re-grab resets; arrow keys and number fields never snap.
- Live preview: 500 ms after the last change, one request in flight, newest state wins; a 400 keeps the last good image and shows the message.
- No external scripts, styles or fonts; no inline script; text only via `textContent`; server validates every field; all POSTs refuse during maintenance.
- Commits authored as the configured git user, no AI attribution lines. Branch `feat/event-posters`, no push.

## Review Focus

1. A template saved before this change (no new keys) → loads, renders identically, digest identical (Task 1).
2. Frost on an element touching the canvas edge → margin clipped, no crash (Task 2).
3. Frost on a disabled element → nothing drawn (Task 2).
4. Live preview while the server answers 400 or 503 → last good image stays, message shown, no request storm (Task 5).
5. A box dragged along a guide, pulled away and back in the same drag → no second snap (Task 5).

## File Structure

| File | Change |
|---|---|
| `bot/poster/template.py` | new fields, validation, `to_json` omits new keys at default |
| `bot/poster/render.py` | frosted glass pass, detail-above layout |
| `bot/poster/data.py` | sample logos in `sample_data` |
| `bot/web/static/poster-editor.js` | new settings, font for all, snapping, live preview |
| `bot/web/poster_page.py` | markup for the new controls (no inline script) |
| `tests/poster/test_template.py`, `test_render.py`, `test_data.py`, `tests/web/test_poster_routes.py` | tests |
| `docs/user-guide.md`, `docs/developer-guide.md`, `CHANGELOG.md` | docs |

---

### Task 1: Template fields

**Files:** Modify `bot/poster/template.py`; Test `tests/poster/test_template.py`

**Interfaces — Produces:**
- `Element` gains `frost: bool = False`, `frost_blur: int = 16`, `frost_tone: int = 30`.
- `LineupStyle` gains `detail_above: bool = False`.
- Constants `MAX_FROST_BLUR = 40`, `MIN_FROST_TONE, MAX_FROST_TONE = -100, 100`.
- `to_json(t)` leaves out these four keys when they equal their default (so old digests are unchanged); `from_json` accepts them present or absent.

- [ ] **Step 1: Write failing tests**

```python
def test_old_template_json_round_trips_unchanged():
    raw = to_json(default_template())
    assert "frost" not in raw and "detail_above" not in raw
    assert to_json(from_json(raw)) == raw

def test_frost_fields_are_stored_when_used():
    t = default_template()
    qr = next(e for e in t.elements if e.type == "qr")
    t2 = replace(t, elements=tuple(replace(e, frost=True, frost_tone=-40) if e is qr else e for e in t.elements))
    data = json.loads(to_json(t2))
    stored = next(e for e in data["elements"] if e["type"] == "qr")
    assert stored["frost"] is True and stored["frost_tone"] == -40 and "frost_blur" not in stored
    assert from_json(to_json(t2)) == t2

@pytest.mark.parametrize("field,value", [("frost_blur", -1), ("frost_blur", 41), ("frost_tone", -101), ("frost_tone", 101)])
def test_frost_ranges_refused(field, value): ...  # TemplateError

def test_detail_above_stored_only_when_true(): ...
def test_old_stored_json_still_parses():
    old_raw = '<to_json(default_template()) as committed before this task, pasted as a literal>'
    assert to_json(from_json(old_raw)) == old_raw  # same string -> same "template" entry -> same digest
```

- [ ] **Step 2: Run** `uv run pytest -q tests/poster/test_template.py` → FAIL (unknown keys / attributes).
- [ ] **Step 3: Implement** fields, range checks in `_validate_element` / `_validate_lineup`, and `to_json` that drops the four optional keys at their defaults (walk `asdict` output; keep every other key exactly as today).
- [ ] **Step 4: Run** `uv run pytest -q tests/poster` → PASS.
- [ ] **Step 5: Commit** `feat: frosted glass and lineup time position in the poster template`

### Task 2: Renderer

**Files:** Modify `bot/poster/render.py`; Test `tests/poster/test_render.py`

**Interfaces — Consumes:** Task 1 fields. **Produces:** constants `FROST_MARGIN = 12`, `FROST_RADIUS = 16`, `FROST_MAX_TINT = 0.6`; `LineupLayout` gains `detail_above: bool = False` (set from the style in `lineup_layout`).

Frost pass: in `render_image`, after `_background` and before drawing any element, for every enabled element with `frost`: crop the box grown by `FROST_MARGIN` (clipped to the canvas), `GaussianBlur(frost_blur)`, blend towards white (`tone > 0`) or black (`tone < 0`) with alpha `abs(tone) / 100 * FROST_MAX_TINT`, paste back through a rounded-rectangle mask of radius `FROST_RADIUS`. All frosts are applied before any element is drawn, so one frosted box never blurs another element's text.

Detail above: in `LineupLayout.parts`, when `detail_above`, the detail box comes first and the name box below it, same heights and gap.

- [ ] **Step 1: Failing tests**: `test_frost_changes_only_the_frosted_area` (pixels outside box+margin equal the unfrosted render; inside differ), `test_frost_tone_brightens_and_darkens` (mean brightness of the area higher with +100 than −100), `test_frost_at_canvas_edge_is_clipped` (box at x=0,y=0 renders), `test_disabled_element_has_no_frost`, `test_detail_above_puts_detail_box_over_name` (`parts()` detail.y < name.y; default keeps name first).
- [ ] **Step 2: Run** `uv run pytest -q tests/poster/test_render.py` → FAIL.
- [ ] **Step 3: Implement** as described.
- [ ] **Step 4: Run** `uv run pytest -q tests/poster` → PASS.
- [ ] **Step 5: Commit** `feat: render frosted glass and the time above the DJ name`

### Task 3: Sample DJ logos

**Files:** Modify `bot/poster/data.py`; Test `tests/poster/test_data.py`

**Interfaces — Produces:** `sample_logo(n: int) -> bytes` — a PNG, 256x256, transparent background, filled circle in colour `_SAMPLE_COLORS[(n - 1) % len(_SAMPLE_COLORS)]` (8 distinct saturated colours) with the DJ's initials (first letters of up to two words of `_sample_name(n)`) centred in white, drawn with the default font (`michroma`) via the font library or Pillow's default if unavailable; cached with `functools.lru_cache`. `sample_data` passes these logos for every sample slot. Real events unchanged.

- [ ] **Step 1: Failing tests**: `test_sample_data_has_logos` (every slot of `sample_data(20, default_template())` has PNG bytes), `test_sample_logos_differ_by_colour` (n=1 and n=2 differ), `test_sample_logo_is_cached` (same object for same n).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** `uv run pytest -q tests/poster tests/web/test_poster_routes.py` → PASS.
- [ ] **Step 5: Commit** `feat: sample logos in the poster test preview`

### Task 4: Editor settings: frosted glass, time position, font for all

**Files:** Modify `bot/web/static/poster-editor.js`, `bot/web/poster_page.py`; Test `tests/web/test_poster_routes.py`

**Interfaces — Consumes:** Task 1 field names (`frost`, `frost_blur`, `frost_tone`, `detail_above`) and ranges.

- Selected element panel (every element type): checkbox "Frosted glass behind the box"; when on, "Blur strength" (number/range 0–40) and "Tone" (range −100…+100, labels "Darker" / "Brighter").
- Lineup panel: select "Time and genre" with options "below the name" / "above the name" → `detail_above`.
- Whole poster: select "Font for all elements" (font list) + button "Apply to all": sets `font` of every element and `lineup.name_font` and `lineup.detail_font`; marks the template changed.
- New elements created by "Add own text" carry the three frost keys at defaults.

- [ ] **Step 1: Failing tests**: page still passes `_assert_no_inline_code`; the embedded template round-trips the new keys (a stored template with `frost: true` on the QR shows in the JSON block); `POST /poster/preview` with frost and `detail_above` set returns 200 JPEG; out-of-range `frost_blur` returns 400 and the message names the element.
- [ ] **Step 2: Run** `uv run pytest -q tests/web/test_poster_routes.py` → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: frosted glass, time position and font for all in the poster editor`

### Task 5: Snapping and live preview

**Files:** Modify `bot/web/static/poster-editor.js`; Test `tests/web/test_poster_routes.py` (static checks) + Playwright check

Snapping (move and corner resize): candidate lines are the canvas centre lines (x=540, y=960) and, for every other enabled box, its left, right, top, bottom edges and centre lines. On each pointer move compute the box's own left/centre/right and top/centre/bottom (for resize: only the moved edges). For a candidate within 8 px not in this drag's `used` set: snap to it, add it to `used`, show its guide. A line that has snapped is never snapped again in the same drag even when the box comes back. Guides are absolutely positioned 1 px elements in the canvas, removed on pointer up; `used` is cleared on pointer down. Keyboard and number field changes skip snapping.

Live preview: every template change calls `schedulePreview()`: restart a 500 ms timer; on fire, if a request is in flight set `pending = true`, else send the current template (same request as the "Real preview" button). When a request finishes and `pending` is set, clear it and send once more with the newest template. On 400/503 show the text in the status line and keep the current background image. The Real preview button sends immediately (and stays disabled while a request is in flight).

- [ ] **Step 1: Failing static test**: `test_editor_script_has_no_dangerous_dom_calls` checks the served JS for `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write` (none).
- [ ] **Step 2: Run** → passes already or FAIL; keep it as a guard. **Step 3: Implement** snapping and live preview.
- [ ] **Step 4: Browser check** (throwaway launcher in the scratchpad that runs `create_app` with the test fakes, never committed): drag the QR box near the centre line → snaps and guide shows; keep dragging away and back → no second snap; release, grab again → snaps; resize a box edge onto another box edge → snaps; arrow keys move 1 px without snapping; change a font → preview image changes within ~1 s without clicking; rapid edits send at most one request in flight (check network panel); "Font for all" changes all fonts in the next preview; frost on QR with tone −100 and +100 visibly darker/brighter; lineup "above the name" shows times above; sample DJs show logos. No console or CSP errors. Screenshots to the scratchpad.
- [ ] **Step 5: Run** `uv run pytest -q` and `uv run ruff check bot tests` → pass.
- [ ] **Step 6: Commit** `feat: snapping guides and live preview in the poster editor`

### Task 6: Documentation

**Files:** `docs/user-guide.md` (poster editor section), `docs/developer-guide.md` (template fields, digest rule for optional keys, editor behaviour), `CHANGELOG.md` (Unreleased).

- [ ] Describe snapping (once per drag), live preview, font for all, frosted glass (blur, tone), time above the name, sample logos. State that adding optional template keys must keep `to_json` omitting their defaults.
- [ ] Run `uv run pytest -q`, `uv run ruff check bot tests` → pass.
- [ ] Commit `docs: poster editor improvements`
