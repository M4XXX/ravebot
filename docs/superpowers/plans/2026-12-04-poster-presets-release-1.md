# Poster Presets, Release 1: Compact Card, Lineup Parts, Shapes and Effects

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Poster page gets a compact settings card, and the poster template gets independent lineup parts, time colours along the lineup, `line` and `frame` elements, and glow, drop shadow and gradient effects, all editable in the poster editor.

**Architecture:** New template keys are optional flat dataclass fields (effects live on `Element`, so the lineup element carries the lineup's effects) plus a nested `LineupPart` tuple on `LineupStyle`; `to_json` drops every key at its default so existing digests hold. The renderer keeps today's drawing path when no effect is set, and draws effects from one L-mode mask per element (new `bot/poster/effects.py`). Lineup parts are a second layout path used only when `LineupStyle.parts` is not empty. The editor JS mirrors the new fields.

**Tech Stack:** Python 3.13+, Pillow, aiohttp (web admin), plain JavaScript editor (`bot/web/static/poster-editor.js`), pytest.

**Spec:** `docs/superpowers/specs/2026-12-04-poster-presets-design.md` (this plan is release 1 of 3 in its "Delivery order": images and presets get their own plans later).

## Global Constraints

- Run tests with `.venv/bin/python -m pytest <path> -q`, lint with `.venv/bin/ruff check .`, types with `.venv/bin/pyright`. Line length 100.
- No em dashes in any file (`tests/test_no_em_dash.py`). All texts in English.
- Canvas is 1080 x 1920 (`CANVAS`). The default template must not change; a template stored before this release must load, render and digest exactly as before.
- Every new template key is optional and left out by `to_json` while it has its default value.
- All input is validated by `from_json` as today (exact keys, exact scalar types, `#RRGGBB` colours, ranges); the editor JS only mirrors limits.
- The editor JS never uses `innerHTML`, `outerHTML`, `insertAdjacentHTML` or `document.write` (tested); texts are set with `textContent`.
- Commits: author `M4XXX <44500247+M4XXX@users.noreply.github.com>`, no co-author or AI attribution lines (the user's CLAUDE.md overrides any harness attribution text), check the staged diff for secrets before each commit.
- Branch: `poster-presets` (the design doc is committed there first, see Task 0 note). The CHANGELOG `[Unreleased]` section gets one entry in Task 7. No version bump or release in this plan.

## Rulings (decided here, binding for all tasks)

- **Effect fields on `Element`** (defaults in brackets): `thickness` [4] (1..40), `radius` [0] (0..200), `glow` [0] (0 = off, else 2..40), `glow_color` [""] ("" = own colour, else `#RRGGBB`), `shadow` [False], `shadow_x` [4] and `shadow_y` [4] (-20..20), `shadow_blur` [4] (0..20), `shadow_color` ["#000000"], `shadow_opacity` [60] (0..100), `gradient` [False], `gradient_color` ["#FFFFFF"] (second colour, the first is `color`), `gradient_angle` [90] (0..360; 0 = left to right, 90 = top to bottom, across the element box). Gradient is ignored for `line` and `frame`.
- **Shapes:** `SHAPE_TYPES = ("line", "frame")`, at most `MAX_SHAPES = 10` of each per template. Not in `SINGLE_TYPES`. A `line` is drawn horizontally across the full box width, `thickness` px high, centred vertically in the box; a `frame` is a rounded rectangle outline along the box edge, `thickness` wide, corner `radius`; a frame needs `2 * thickness <= min(w, h)`. Drawn in element list order (list order is z-order).
- **Lineup effects** come from the lineup `Element`'s effect fields and apply to all lineup text; the logo column is not affected. With `gradient` on, the gradient replaces all part colours.
- **`LineupPart`** (frozen dataclass): `kind` (`"time"|"name"|"genre"|"logo"`), `enabled: bool = True`, `x: int` and `w: int` (percent of the row width; `0 <= x <= 100`, `1 <= w <= 100`, `x + w <= 100`), `align: str = "left"` (`"left"|"center"|"right"`), `color: str = ""` ("" = lineup colour), `place: str = "column"` (`"column"|"above"|"below"`). `name` and `logo` must be `"column"`. `time` and `genre` with `above` or `below` are stacked inside the name column (above items, the name, below items; time before genre within a group) at `detail_size` and ignore their own `x`/`w`/`align`; their alignment follows the name part's `align`.
- **`LineupStyle` new keys:** `parts: tuple[LineupPart, ...] = ()` (empty = today's layout, the old keys `show_genre`, `show_logos`, `logo_side`, `detail_above` apply; non-empty = exactly one part per kind, and the old four keys are ignored), `time_colors: tuple[str, ...] = ()` (0 to 4 `#RRGGBB`), `time_run: int = 1` (1..12), `genre_follows_time: bool = False`. Time colours apply only with parts.
- **Part text sizes:** name uses `name_size`; time in its own column uses `name_size`; genre in its own column and any stacked item use `detail_size`. Row height, two-column mode, fonts (`name_font` for the name, `detail_font` for time and genre) and `max_name_size` are unchanged.
- **Time colour of row i** (i counts slots in reading order, which is the slot order): `time_colors[(i // time_run) % len(time_colors)]` when `time_colors` is not empty, else the time part's `color`, else the lineup colour. The genre uses the same colour as the time of its row when `genre_follows_time`, else its own part colour or the lineup colour.
- **Alignment drawing:** `_Text.draw` gets `align: str | None = None`; `None` keeps today's `centre` behaviour, otherwise `left`/`center`/`right` aligns the ink inside the box.
- **Compat guard:** a render of the default template with no effects and no parts is pixel-identical to today's (pinned hash in Task 3).

## Review Focus

1. Template stored before this release: `from_json` then `to_json` returns the identical string, render is unchanged. Test in Task 2 and Task 3.
2. Lineup with 1, 9 and 100 DJs in parts mode, long names, empty genre, disabled parts: every part box stays inside its row, nothing raises. Test in Task 4.
3. Hostile or broken input (wrong types, out-of-range numbers, bad colours, duplicate part kinds, name part stacked, 11 lines) is refused by `from_json` with `TemplateError`, never a 500. Test in Task 2.
4. Effects on an element whose box touches the canvas edge, with maximum glow, still render within a few hundred milliseconds for a 12 DJ lineup and never raise. Test in Task 3.
5. Settings card: a refused save keeps typed values, problems still listed, all existing form field names unchanged. Test in Task 1.

---

### Task 0: Branch state

- [ ] Run `git status`; on branch `poster-presets` commit the design doc and this plan: `git add docs/superpowers/specs/2026-12-04-poster-presets-design.md docs/superpowers/plans/2026-12-04-poster-presets-release-1.md && git commit -m "Add poster presets design and release 1 plan"` (author M4XXX).

### Task 1: Compact "Event posters" card

**Files:**
- Modify: `bot/web/poster_page.py` (`_settings_card`, add card CSS next to `_ASSETS_CSS`/`_EDITOR_CSS` style), `tests/web/test_poster_routes.py`

**Interfaces:**
- Consumes: `labeled_input`, `_checkbox`, `_csrf_field`, `_e`, `PosterPageData` (unchanged).
- Produces: `_settings_card(data, csrf, values)` with the same signature, same form (`action="/poster/settings"`, fields `enabled`, `channel`, `general`, `start`, csrf) and the same messages.

- [ ] **Step 1: Tests first** in `tests/web/test_poster_routes.py`: keep the existing card tests passing, and add `test_settings_card_is_three_rows` (card HTML contains classes `pc-head`, `pc-channel`, `pc-foot` in that order, the status text `All requirements are met.` is inside `pc-head` when ready, and the problem list text appears after `pc-head` and before `pc-channel` when not ready) and `test_settings_card_keeps_typed_values_after_refusal` (post an invalid channel, the page keeps the typed value and the three checkbox states, problems still listed).
- [ ] **Step 2:** Run them; the first fails.
- [ ] **Step 3: Rewrite `_settings_card`.** Same form element wrapping the three rows: `pc-head` (title `Event posters`, a status pill `<span class="pill ok">` with text `All requirements are met.` or `<span class="pill err">` with `N problem(s)`, the `enabled` checkbox on the right), problems list (unchanged markup) directly under `pc-head` when `data.missing`, `pc-channel` (label `Image channel ID`, the `channel` input via `labeled_input` with `clear=True`, the current-channel text `#name (id)` / `not found on the server` / `No image channel is set.` inline, the hint from today as `helper`), `pc-foot` (`general` and `start` checkboxes with today's labels, `Save settings` submit on the right). Rows use `display:flex; flex-wrap:wrap; gap`; add `.pill`, `.pill.ok`, `.pill.err` CSS to the card's `<style>` block (colours as the `.msg.ok` / `.msg.err` ones). Keep every check/attribute used by `admin-forms.js` (`check="digits"`, `clear=True`, `inputmode`).
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/web/test_poster_routes.py -q` (all pass; fix markup assertions that only matched the old layout).
- [ ] **Step 5:** Commit `Make the Event posters card compact`.

### Task 2: Template model: shapes, effect fields, lineup parts, time colours

**Files:**
- Modify: `bot/poster/template.py`, `tests/poster/test_template.py`

**Interfaces:**
- Produces (exact names later tasks use): `Element` new fields as in Rulings; `LineupPart` dataclass; `LineupStyle.parts`, `.time_colors`, `.time_run`, `.genre_follows_time`; constants `SHAPE_TYPES`, `MAX_SHAPES`, `PART_KINDS`, `PART_ALIGNS`, `PART_PLACES`, `MAX_TIME_COLORS = 4`, `MAX_TIME_RUN = 12`, `MAX_GLOW = 40`; `from_json`/`to_json` handle all of it; `default_template()` unchanged.

- [ ] **Step 1: Tests** in `tests/poster/test_template.py`, with the spec's exact values:
  - `test_new_keys_left_out_at_default`: `to_json(default_template())` equals the pre-change string (record it from the current code first and pin it as a literal) and has none of the new key names.
  - `test_new_keys_stored_when_used` and round trip for: an element with `glow=12, glow_color="#00FFFF"`, one with each shadow field, one with gradient fields, a `frame` (`thickness=6, radius=20`), a `line`, a lineup with four parts, `time_colors=("#FF0000","#0000FF")`, `time_run=3`, `genre_follows_time=True`.
  - `test_shapes_are_not_single_elements`: a template with 10 lines and 10 frames is accepted; 11 lines or 11 frames are refused.
  - `test_rejects_out_of_range` additions (parametrised): `glow` 1 and 41, `shadow_x` 21, `shadow_blur` 21, `shadow_opacity` 101, `gradient_angle` 361, `thickness` 0 and 41, `radius` 201, frame with `thickness` too large for its box, `glow_color` `"red"`, `shadow_color` `"#12"`, `gradient_color` `"x"`, part `x` 101, `w` 0, `x + w` over 100, part `align` `"top"`, part `place` `"middle"`, name part with `place="above"`, logo part with `place="below"`, duplicate part kind, only three parts, unknown part kind, `time_colors` with 5 entries or a bad colour, `time_run` 0 and 13, `parts` not a list, a part not an object, wrong scalar types (bool for int).
  - `test_old_stored_json_still_parses` stays; add that a stored template without any new key equals the same template built with defaults.
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement** in `template.py`: add the fields and constants; extend `_OPTIONAL_KEYS` (Element: all new element keys; LineupStyle: `parts`, `time_colors`, `time_run`, `genre_follows_time`) and make `_drop_defaults` drop `parts`/`time_colors` when empty (after `asdict` they are lists); in `from_json` build the lineup through a new `_build_lineup(raw)` that checks `parts` and `time_colors` are lists, converts them to tuples (parts via `_build(LineupPart, ...)`, colours must be `str`), then `_build(LineupStyle, ...)`; extend `_validate_element` (allow `SHAPE_TYPES`, ranges, colours, frame thickness rule), `_validate` (shape counts) and `_validate_lineup` (all part rules, colours, run). `Counter` rule for `SINGLE_TYPES` unchanged.
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/poster tests/web/test_poster_routes.py -q`, ruff, pyright. All pass.
- [ ] **Step 5:** Commit `Add shapes, effects, lineup parts and time colours to the poster template`.

### Task 3: Renderer: effects, lines and frames

**Files:**
- Create: `bot/poster/effects.py`, `tests/poster/test_effects.py`
- Modify: `bot/poster/render.py` (`_Text.draw`, `render_image`, new `_draw_shape`), `tests/poster/test_render.py`

**Interfaces:**
- Consumes: Task 2 fields.
- Produces in `effects.py`: `@dataclass(frozen=True) class Effects` (fields mirror the element's effect keys: `glow, glow_color, shadow, shadow_x, shadow_y, shadow_blur, shadow_color, shadow_opacity, gradient, gradient_color, gradient_angle`); `effects_of(element: Element) -> Effects | None` (None when `glow == 0`, no shadow and no gradient); `paint_behind(canvas: Image.Image, mask: Image.Image, fx: Effects, own_color: str) -> None` (shadow first, then glow, both from the L `mask`, painted into `canvas` in place; glow is a blurred, brightened copy of the mask in `glow_color` or `own_color`, screen-blended); `paint_gradient(canvas, mask, box: tuple[int, int, int, int], fx: Effects, own_color: str) -> None` (pastes a two-colour gradient across `box` through `mask`).
- Produces in `render.py`: `_Text.draw(..., target: str = "canvas", align: str | None = None)` with targets `"canvas"` (today's behaviour), `"union"` (outline and fill both into an L draw as 255), `"fill"` (fill pass only into an L draw), `"outline"` (outline pass only onto the canvas); `_with_effects(canvas, element, fx, draw_text)` where `draw_text(draw, target)` draws the element's text; shapes drawn by `_draw_shape(canvas, element)`.

- [ ] **Step 1: Pin the guard.** On the unchanged code compute `hashlib.sha256(render_image(sample_data(6, t), t, None, {}, fonts).tobytes()).hexdigest()` for `t = default_template()` and write `test_default_render_is_unchanged` in `tests/poster/test_render.py` asserting that literal (comment: refactor guard, regenerate only on a deliberate rendering change). Also add tests: element with defaults rendered equals element with all effect keys explicitly at default.
- [ ] **Step 2: Tests** in `test_effects.py` and `test_render.py` (all fail first): `effects_of` returns None for defaults and an `Effects` for each single feature; `paint_behind` with shadow changes pixels only where the offset mask is and leaves a fully black mask untouched; glow lights pixels outside the shape and none beyond `glow` px + margin; `paint_gradient` first column equals `color` and last column equals `gradient_color` at angle 0, first row / last row at angle 90; a title with glow, shadow and gradient renders (size 1080x1920, differs from the plain render only inside the title box plus glow margin); a `line` draws `thickness` rows of its colour at the vertical centre of its box and nothing else; a `frame` colours its edge, leaves the centre untouched, and a radius leaves the corner pixel untouched; a frame/line touching the canvas edge with `glow=40` renders; a disabled shape draws nothing; lineup with effects renders for 12 DJs in under 2 seconds (generous bound, `time.perf_counter`).
- [ ] **Step 3: Implement** `effects.py` with Pillow only (`ImageFilter.GaussianBlur`, `ImageChops.screen`, `Image.linear_gradient`/arithmetic for the angle), operating on full-canvas masks. Refactor `_Text.draw` into an origin helper plus the pass loop to add `target` and `align`; with `target="canvas"` and `align=None` the behaviour and output stay identical (guard test). In `render_image`: text types and `lineup` go through `_with_effects` only when `effects_of(element)` is not None, else the existing calls; `_with_effects` order is: draw the union mask, `paint_behind`, then if gradient: outline pass onto the canvas, fill mask, `paint_gradient` over the element box, else draw the text normally. `line` and `frame` elements: draw the shape into an L mask, `paint_behind` when effects exist, then `canvas.paste(element.color, mask=mask)`.
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/poster -q`, ruff, pyright. All pass (guard test included).
- [ ] **Step 5:** Commit `Render glow, shadow, gradient, lines and frames`.

### Task 4: Renderer: lineup parts and time colours

**Files:**
- Modify: `bot/poster/render.py` (`_draw_lineup`, new `PartBox`, `part_boxes`, `_draw_lineup_parts`), `tests/poster/test_render.py`

**Interfaces:**
- Consumes: Task 2 model, Task 3 `_with_effects`, `_Text.draw(align=...)`.
- Produces: `@dataclass(frozen=True) class PartBox` with `kind: str, x: int, y: int, w: int, h: int, size: int, align: str, color: str` (`color` "" = lineup colour; `size` 0 for the logo) and `part_boxes(row: Box, style: LineupStyle, name_size: int, detail_size: int) -> tuple[PartBox, ...]` returning only enabled parts, all inside `row`. `lineup_layout(...)` and its `rows` are unchanged; `_draw_lineup` uses `part_boxes` when `style.parts` is not empty and today's code otherwise.

- [ ] **Step 1: Tests** (fail first), using a helper that builds `replace(style, parts=...)`:
  - `test_parts_boxes_inside_row` for counts 1, 9 and 100 and part sets: all four in own columns; genre `below`; time `above` and genre `below` stacked; one part disabled; zero-width-ish part `w=1`.
  - Column geometry: `x=10, w=30` on a 1000 px row gives `x = row.x + 100`, `w = 300`; stacked items share the name box's `x`, `w`, in order above, name, below, and never overlap each other vertically.
  - Logo part: square side `min(w px, row.h - LOGO_GAP)`, aligned left/center/right inside its column.
  - `test_time_colours`: with `time_colors=("#FF0000","#0000FF")`, `time_run=2` the rows 0,1 use red, 2,3 blue, 4,5 red (assert through a helper `_time_color(style, element, index) -> str` that `_draw_lineup_parts` uses); with no colours it falls back to the part colour, then the element colour; `genre_follows_time` makes the genre colour equal the time colour of its row.
  - Rendering: a parts template with right-aligned name differs from the left-aligned one and keeps all name ink inside the row box; empty genre draws nothing and does not raise; a name part disabled draws no name and does not raise; legacy template (no parts) output is unchanged (guard test from Task 3 still passes); effects plus parts render.
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement** per the Rulings (column geometry in integer pixels from the percentages, clamped to the row; stack height scaled down like the existing `LineupLayout.parts` when it exceeds the row; text fitted with `text.fit` into each part box, name with `baseline_size=name_size`, alignment through `align=`; logos through `_paste_fitted` into the part box; per-row colour from `_time_color`/part colour; the whole lineup is drawn inside one `draw_text` callback so `_with_effects` works unchanged).
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/poster -q`, ruff, pyright. All pass.
- [ ] **Step 5:** Commit `Draw the lineup from independent parts with time colours`.

### Task 5: Editor: shapes and effects panel

**Files:**
- Modify: `bot/web/static/poster-editor.js`, `bot/web/poster_page.py` (the add-buttons markup only), `tests/web/test_poster_routes.py`

**Interfaces:**
- Consumes: Task 2 JSON keys (the page embeds `asdict(template)`, so every key is present).
- Produces: buttons `#pe-add-line` and `#pe-add-frame`; functions `shapeFields(element)` and `effectFields(element)` in the editor; new constants mirroring `MAX_SHAPES`, `MAX_GLOW`, effect ranges; `LABELS.line = "Line"`, `LABELS.frame = "Frame"`.

- [ ] **Step 1: Tests** in `tests/web/test_poster_routes.py`: the page contains `id="pe-add-line"` and `id="pe-add-frame"`; the served script contains `shapeFields`, `effectFields`, `pe-add-line`; the existing no-dangerous-calls tests still pass; a preview POST (`/poster/preview`) with a template holding a frame, a line and a text with glow, shadow and gradient returns a 1080x1920 JPEG; a preview with an invalid shape (thickness 0) returns 400 and stores nothing.
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement:** `addShape(type)` creates `line` (`x 32, y 900, w 1016, h 20, thickness 4, color "#FFFFFF"`) or `frame` (`x 32, y 900, w 1016, h 300, thickness 4, radius 20`) with every effect key at its default, unique ids `line1`, `frame1` ...; shapes are removable like own texts (x button in the list) and the add buttons disable at 10 of their type; `drawProps` shows `shapeFields` (colour, thickness, and radius for frames) for shapes and `effectFields` for text kinds, lineup, `line` and `frame` (checkbox or number per effect: glow strength with 0 = off, glow colour or "same as text", shadow on/off with x, y, blur, colour, opacity, gradient on/off with second colour and angle; gradient fields hidden for shapes; only show an effect's detail fields while it is on, as `frostFields` does); `fit(element)` and the 20 px minimum stay (document in a comment that a line's height is only its grab area). `LABELS` and list labels for the new types. Add the two buttons next to `#pe-add` in `_editor_card`.
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/web -q`, ruff. Then smoke-test the editor in a browser (run skill `run` or Playwright): add a line and a frame, set glow and shadow on the title, check the preview image updates, no console errors.
- [ ] **Step 5:** Commit `Add line, frame and effect settings to the poster editor`.

### Task 6: Editor: lineup parts and time colours panel

**Files:**
- Modify: `bot/web/static/poster-editor.js`, `tests/web/test_poster_routes.py`

**Interfaces:**
- Produces: `lineupPartFields(element)` called from `lineupFields`; constants `PART_KINDS`, `PART_ALIGNS`, `PART_PLACES`, `MAX_TIME_COLORS`, `MAX_TIME_RUN` mirroring `template.py`.

- [ ] **Step 1: Tests:** the served script contains `lineupPartFields`; preview POST with a lineup of four parts, `time_colors`, `time_run=2` and `genre_follows_time` returns a JPEG; preview with a duplicate part kind returns 400.
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement:** in the lineup panel, while `template.lineup.parts` is empty keep today's controls and add a button "Use separate columns" that sets `parts` to: time (`x 0, w 18, align left, place column`), name (`x 20, w 55, align left`), genre (`place below`, `x 20, w 55`), logo (`x 80, w 20, align center`) with `enabled` mirroring the old `show_genre` and `show_logos`; with parts present hide the four legacy controls (logo side, show genre, show logos, time and genre position), show per part: enabled, place (name and logo only offer `column`), x and w in percent (`numberInput`, clamped so `x + w <= 100`), alignment, colour with a "use lineup colour" checkbox (empty string), then time colours (0 to 4 colour inputs with add and remove, run length number, "Genre follows time colour" checkbox) and a button "Back to simple layout" that clears `parts` and `time_colors`. Every change calls `changed()`. Keep the existing max-name-size, fonts, time format and two-column controls in both modes.
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/web -q`, ruff. Browser smoke test: switch to separate columns, change a part's alignment, add two time colours with run 2, preview updates; save the template through the confirm page and reload: parts persist; "Back to simple layout" restores the legacy controls.
- [ ] **Step 5:** Commit `Add lineup parts and time colours to the poster editor`.

### Task 7: Docs and whole-branch check

**Files:**
- Modify: `CHANGELOG.md`, `README.md` (only if it describes the poster editor; keep to one short paragraph), the poster section of the admin docs if one exists (grep `docs/` and `README.md` for "poster editor")

- [ ] **Step 1:** Add one entry under `## [Unreleased]` / `### Added` in CHANGELOG.md: compact Event posters card; poster editor: lineup parts (time, name, genre, logo placed and aligned independently), time colours along the lineup, divider lines and frames, glow, drop shadow and gradient effects; existing templates and posters unchanged. No em dashes.
- [ ] **Step 2:** Run the full suite `.venv/bin/python -m pytest -q`, `.venv/bin/ruff check .`, `.venv/bin/pyright`. All green, including `tests/test_no_em_dash.py`.
- [ ] **Step 3:** Confirm no event gets a new review from the upgrade: the pinned `to_json(default_template())` literal (Task 2) and the pinned render hash (Task 3) still pass in the full run.
- [ ] **Step 4:** Commit `Document poster editor effects and lineup parts`. Whole-branch review and finishing the branch follow the superpowers flow (merge, push and release decisions are the owner's).
