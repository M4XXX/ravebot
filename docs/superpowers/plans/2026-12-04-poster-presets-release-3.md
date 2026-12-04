# Poster Presets, Release 3: Presets

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The poster editor gets a preset selector with five built-in layouts (Logo column, Centred columns, Time and genre, Framed boxes, Standard) and the server's own custom presets. The editor shows "Based on" with a modified marker and offers Reset to preset, Save as preset, Update preset and Delete preset. Nothing changes what posters use except today's confirmed "Save template".

**Architecture:** Built-in presets are complete `Template` values in a new pure module `bot/poster/presets.py`, together with the preset name rules. Custom presets are rows of a new table `poster_presets` (migration 0027). They are stored as `to_json` text and read back with `from_json`. Every image asset id is cleared before a custom preset is stored. The template a poster uses remembers its preset in two new columns of `poster_templates` (`preset_ref`, `preset_name`). These are outside the template JSON, so digests are untouched. Picking, resetting and modified detection happen only in the editor JS. Save, update and delete of presets are `fetch` POSTs that return JSON, like the preview, so unsaved edits stay in the editor.

**Tech Stack:** Python 3.13+, Pillow, asyncpg, Alembic, aiohttp (web admin), plain JavaScript editor (`bot/web/static/poster-editor.js`), pytest.

**Spec:** `docs/superpowers/specs/2026-12-04-poster-presets-design.md`, sections "Built-in presets", "Behaviour" (Picking and resetting, Saving), "Compatibility", "Constraints", "Anti-goals" (release 3 of 3 in its "Delivery order"). Builds on release 1 and release 2 (`docs/superpowers/plans/2026-12-04-poster-presets-release-2.md`), both on branch `poster-presets`.

## Global Constraints

- Run tests with `.venv/bin/python -m pytest <path> -q`, lint with `.venv/bin/ruff check .`, types with `.venv/bin/pyright bot` (CI gates `pyright bot`). Line length 100.
- No em dashes in any file (`tests/test_no_em_dash.py`). All texts in English.
- Canvas is 1080 x 1920 (`CANVAS`). The default template must not change. A template stored before this release must load, render and digest exactly as before, and `to_json`, `input_digest` and `render` must give identical results for it. The release 1 and 2 guards (pinned `to_json` literal, render hash, digest) keep passing.
- Every new template key stays optional and dropped at default (this release adds none).
- Choosing, resetting, saving, updating or deleting a preset never writes `poster_templates` and never calls `notify_changed`. Only `/poster/template/save` with `confirm=1` does that, after today's confirmation with the affected-events count.
- Custom preset input is validated by `from_json` like a template; the editor JS only mirrors limits.
- Built-in presets use only bundled fonts (`BUILTIN_IDS` in `bot/poster/fonts.py`), never set an image (`asset == 0`, `source == "text"` everywhere), and use only placeholders (`{title}`, `{date}`, `{timezone}`, `{location}`, `{genre}`, `{start_time}`, `{notes}`, `{dj_count}`) and neutral wording. They never contain club names or slogans from the reference posters.
- The editor JS never uses `innerHTML`, `outerHTML`, `insertAdjacentHTML` or `document.write` (tested); texts are set with `textContent`.
- Web security as for the other poster routes: session, CSRF, escaped output, body limits (`MAX_TEMPLATE` for routes carrying a template, `MAX_BODY` otherwise).
- Commits: author `M4XXX <44500247+M4XXX@users.noreply.github.com>`, no co-author or AI attribution lines (the user's CLAUDE.md overrides any harness attribution text), check the staged diff for secrets before each commit.
- Branch: `poster-presets`. The CHANGELOG `[Unreleased]` section gets one entry in Task 7. No version bump, no release, no merge in this plan.

## Rulings (decided here, binding for all tasks)

- **Built-in presets** (`bot/poster/presets.py`): `@dataclass(frozen=True) class BuiltinPreset: key: str; name: str; template: Template`. `BUILTIN_PRESETS` lists them in the order of the spec's table: `logo-column` "Logo column", `centred-columns` "Centred columns", `time-and-genre` "Time and genre", `framed-boxes` "Framed boxes", `standard` "Standard". `standard` is exactly `default_template()`. Helpers: `builtin_preset(key: str) -> BuiltinPreset | None` and `BUILTIN_NAMES` (the names).
- **Structure of the four traced presets** (coordinates, colours, fonts, sizes are traced by the implementer from the reference looks; all `SINGLE_TYPES` present, disabled where unused). In all four, the lineup uses `parts` and the logo part is a column at the right edge (`x + w == 100`, `align "right"`).
  - Logo column: title top centre, date below. An empty `image` element `badge` top-right. Parts: time `above` the name, name column left-aligned, genre `below`. Large `club_logo` bottom-left, `qr` bottom-right, a `line` above the footer.
  - Centred columns: `club_logo` and title on top. A centred own text heading (`Lineup`) between two `line` elements. Name column right-aligned on the left, time column to its right, genre disabled. Own text `{notes}` block, then footer (`{location}`) and `qr` at the bottom.
  - Time and genre: wide title, date `{date} · {timezone}`. Time column left, name column with genre `below`. `line` elements between title block, lineup and bottom block. `time_colors` of two colours with `time_run` 3 and `genre_follows_time`. Footer and own text at the bottom.
  - Framed boxes: `frame` elements around title, an own text tagline (neutral, for example `Live DJ sets`), subtitle, date, the lineup and the footer. Parts: time column, name column with genre `below`. `glow` on the frames and those texts; the other presets have glow 0.
- **Preset checks** (test helpers in `tests/poster/test_presets.py`, used for every built-in): `from_json(to_json(t)) == t`. Every enabled drawn box lies inside `CANVAS`. Drawn boxes are text elements, `image`, `club_logo`, `qr`, each `line` reduced to its drawn band (`thickness` px, centred vertically), and for each count 1..12 every lineup part box: `part_boxes(row, style, layout.name_size, layout.detail_size)` over `lineup_layout(n, lineup, style).rows`, or `layout.parts(row)` without parts. They do not overlap pairwise, and each lies either fully inside a frame's inner area (box inset by `thickness`) or fully outside the frame's box. Lineup part boxes lie inside the lineup element box.
- **Table** `poster_presets` (migration `0027_poster_presets.py`, revises `0026`): `id SERIAL PRIMARY KEY, guild_id BIGINT NOT NULL, name TEXT NOT NULL, template TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now()`, plus `CREATE UNIQUE INDEX poster_presets_name ON poster_presets (guild_id, lower(name))`. The same migration adds `poster_templates.preset_ref TEXT NOT NULL DEFAULT ''` and `preset_name TEXT NOT NULL DEFAULT ''`; the downgrade drops both columns and the table.
- **Backup and restore** follow `poster_templates`: `bot/backup/export.py` and `restore.py` take every public table, so `poster_presets` is exported and restored without code changes. It stays out of the Notion bot data mirror (`BOTDATA_TABLES` is an allowlist; add `poster_presets` to the excluded list in the `bot/sync/botdata.py` docstring). Add it to `TABLES` in `tests/pg/conftest.py` and to the `TRUNCATE` in `tests/pg/test_posters_repo.py`.
- **Preset refs:** `"builtin:<key>"`, `"custom:<id>"` or `""` (none). The editor sends the ref of its current base with Save template (hidden field `preset`). The server stores it with the current preset name only when it names a built-in key or a custom preset of this guild; otherwise it stores `""`. Reset to default stores `""`. Display: a built-in shows its name, an existing custom preset its current name, and a missing custom preset `<preset_name> (removed)`.
- **Names:** `preset_name_error(name: str, taken: Iterable[str]) -> str | None` in `presets.py`. The name is stripped first. Rules: 1..`MAX_PRESET_NAME` (40) characters; no character of category `Cc`, `Cs`, `Zl`, `Zp`; not equal to a built-in name, comparing with `casefold()`; not equal to a name in `taken`, also with `casefold()`. `MAX_PRESETS = 20` per guild. Texts: `PRESET_NAME_LENGTH = "The preset name must be 1 to 40 characters."`, `PRESET_NAME_CONTROL = "The preset name must not contain control characters."`, `PRESET_NAME_BUILTIN = "This name belongs to a built-in preset. Choose another name."`, `PRESET_NAME_TAKEN = "A preset with this name already exists."`, `PRESET_LIMIT = "There are already 20 presets. Delete one first."`, `PRESET_UNKNOWN = "This preset no longer exists."`. The unique index catches a race (`asyncpg.UniqueViolationError` means `PRESET_NAME_TAKEN`).
- **No images in presets:** `without_images(t: Template) -> Template` (presets.py) sets `asset=0` on every element. Save as preset and Update preset store `to_json(without_images(t))`.
- **Routes** (all POST, login and CSRF, registered in `bot/web/poster_routes.py`): `/poster/presets/save` (`name`, `template`), `/poster/presets/update` (`preset`, `template`), `/poster/presets/delete` (`preset`). Save and update join `TEMPLATE_PATHS` in `bot/web/app.py`. Success is `200 application/json` `{"presets": [<custom entries>], "selected": "<ref>"}`. Refusal is `400 text/plain` with the message; maintenance is 503, as for the preview. A `builtin:` ref on update or delete is refused with `PRESET_UNKNOWN`.
- **Editor data:** `_json_block("poster-presets", [...])` with entries `{"ref", "name", "builtin": bool, "template": asdict(t)}` (built-ins first, then custom ordered by `lower(name)`, `id`; unreadable stored rows are skipped with a warning). `_json_block("poster-based-on", {"ref", "name", "removed": bool})`.
- **Modified marker:** the JS compares `canonical(template)` with `canonical(base.template)`, where `canonical` serialises with sorted keys. This works because the page data is `asdict` with every key, and editor-created elements and parts carry every key (`effectDefaults`, `defaultParts`).

## Review Focus

1. Every built-in preset passes the preset checks for 1 to 12 DJs and renders without raising. `standard` gives `to_json` equal to `to_json(default_template())`. No preset sets an image, uses an uploaded font or contains a club name. Tests in Task 1 and Task 2.
2. No preset action changes what posters use: the three preset routes never write `poster_templates` and never call `notify_changed`. Save template still goes through the confirmation, and Cancel keeps the edits and the base. Tests in Task 4 and Task 5.
3. Hostile input on the preset routes gets a 400 (or 413), never a 500: names breaking each rule, a 21st preset, invalid template JSON, `custom:<id>` of another guild or not a number, `builtin:standard` on update or delete, a template over `MAX_TEMPLATE`. Also missing CSRF (403) and no login (redirect). Tests in Task 4 and Task 5.
4. Preset refs live outside the template JSON: saving the same layout with another base leaves the digest and the affected count at 0. A deleted custom base shows `(removed)`, and an unknown ref is stored as `""`. Tests in Task 4 and Task 5.
5. Migration up and down SQL; `poster_presets` is in the backup export and absent from `BOTDATA_TABLES`; an older template row without the new columns reads `("", "")`. Test in Task 3.

---

### Task 1: Built-in preset module, checks and Standard

**Files:**
- Create: `bot/poster/presets.py`, `tests/poster/test_presets.py`

**Interfaces:**
- Consumes: `Template`, `default_template`, `from_json`, `to_json`, `CANVAS`, `SHAPE_TYPES`, `IMAGE_TYPE` (template.py); `lineup_layout`, `part_boxes`, `TEXT_TYPES` (render.py); `BUILTIN_IDS` (fonts.py); `sample_data` (data.py).
- Produces: `BuiltinPreset`, `BUILTIN_PRESETS`, `BUILTIN_NAMES`, `builtin_preset`, `MAX_PRESET_NAME = 40`, `MAX_PRESETS = 20`, `preset_name_error`, `without_images`, the `PRESET_*` texts. In this task `BUILTIN_PRESETS` holds only `standard`; Task 2 adds the other four in front of it.

- [ ] **Step 1: Tests** in `tests/poster/test_presets.py`:
  - Helpers `_drawn_boxes(t, count)`, `_frames(t)`, and `check_preset(t)` (the Rulings' preset checks), parametrised over `BUILTIN_PRESETS`. They self-test: `check_preset` raises `AssertionError` on a copy of the default template whose date box is moved onto the title, on one whose `line` crosses the subtitle, and on one with a text half inside a frame.
  - Per preset: the round trip holds; every element and lineup font is in `BUILTIN_IDS`; every `asset == 0` and `source == "text"`; every placeholder found by `re.findall(r"\{(\w+)\}", text)` is in the allowed set; no text contains (case-insensitive) `dark side`, `verrückt`, `club neon`, `placeholder club`; `render_image(sample_data(n, t), t, None, {}, fonts)` for n in 1, 6, 12 gives 1080x1920.
  - `builtin_preset("standard").template == default_template()`, and its `to_json` is equal; `builtin_preset("nope") is None`; keys and names are unique.
  - `preset_name_error`: `None` for `"My layout"` and for `" padded "` (stripped, 6 characters). Errors: `PRESET_NAME_LENGTH` for `""`, `"   "` and 41 characters; `PRESET_NAME_CONTROL` for `"a\tb"`, `"a b"`; `PRESET_NAME_BUILTIN` for `"standard"` and `"LOGO COLUMN"`; `PRESET_NAME_TAKEN` for `"mine"` with `taken=["Mine"]`. 40 characters of `"ä"` are accepted.
  - `without_images` clears `asset` on title and image elements and keeps everything else equal.
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement** the module (pure, no I/O) per the Rulings.
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/poster -q`, ruff, pyright. All pass.
- [ ] **Step 5:** Commit `Add the built-in poster preset module and name rules`.

### Task 2: The four traced built-in layouts

**Files:**
- Modify: `bot/poster/presets.py`, `tests/poster/test_presets.py`

**Interfaces:**
- Produces: `logo-column`, `centred-columns`, `time-and-genre`, `framed-boxes` in `BUILTIN_PRESETS`, before `standard`.

- [ ] **Step 1: Tests:** the order of keys and names matches the Rulings. Structure assertions per preset, with exact values from the Rulings:
  - Logo column: one `image` element `badge` whose box is in the top-right quarter; time part `place == "above"`, genre `below`.
  - Centred columns: name part `align == "right"` and its `x` is below the time part's `x`; genre disabled; exactly two `line` elements.
  - Time and genre: `len(time_colors) == 2`, `time_run == 3`, `genre_follows_time`.
  - Framed boxes: at least five `frame` elements, glow > 0 on every frame; the other presets have glow 0 everywhere.
  - All four: the logo part has `x + w == 100` and `align == "right"`.
  - The parametrised checks from Task 1 now cover all five.
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement:** trace each look on the 1080 x 1920 canvas in the table's order, one private builder function per preset (`_logo_column()` and so on), each returning a `Template`. Keep coordinates as literals with one comment per block. If a check fails, adjust boxes, never the check.
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/poster -q`, ruff, pyright. Render the five presets with 12 sample DJs to PNGs in the scratch directory and look at them: readable, no clipped text, the looks are recognisable.
- [ ] **Step 5:** Commit `Add the Logo column, Centred columns, Time and genre and Framed boxes presets`.

### Task 3: Migration and database layer for custom presets

**Files:**
- Create: `migrations/versions/0027_poster_presets.py`, `tests/test_migration_0027.py`
- Modify: `bot/db/posters.py`, `tests/db/test_posters.py`, `tests/test_migration_chain.py` (head `"0027"`), `bot/sync/botdata.py` (docstring), `tests/pg/conftest.py`, `tests/pg/test_posters_repo.py`

**Interfaces:**
- Produces in `bot/db/posters.py`: `@dataclass(frozen=True) class PosterPreset: id: int; guild_id: int; name: str; template: str`; `list_presets(pool, guild_id) -> list[PosterPreset]` (`ORDER BY lower(name), id`); `create_preset(pool, guild_id, name, template) -> int`; `update_preset(pool, guild_id, preset_id, template) -> bool` (also sets `updated_at`); `delete_preset(pool, guild_id, preset_id) -> bool` (True when a row was deleted); `get_template_preset(pool, guild_id) -> tuple[str, str]` (`("", "")` without a row); `save_template(pool, guild_id, raw, preset_ref: str = "", preset_name: str = "")` writing both columns on insert and update.

- [ ] **Step 1: Tests:**
  - `test_migration_0027.py`: chain `("0027", "0026")`. The upgrade SQL contains `CREATE TABLE poster_presets (`, `name TEXT NOT NULL`, `template TEXT NOT NULL`, `CREATE UNIQUE INDEX poster_presets_name ON poster_presets (guild_id, lower(name))`, `ADD COLUMN preset_ref TEXT NOT NULL DEFAULT ''` and `ADD COLUMN preset_name TEXT NOT NULL DEFAULT ''`. The downgrade drops both.
  - `tests/db/test_posters.py`: SQL and arguments of each new function, all scoped by `guild_id = $1`; `save_template` passes the ref and name.
  - `tests/pg/test_posters_repo.py` (opt-in): create, list order, a case-insensitive duplicate raises `UniqueViolationError`, update and delete return False for another guild's id, and `get_template_preset` round-trips.
  - Bot data: `"poster_presets" not in BOTDATA_TABLES`.
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement** per the Rulings.
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/test_migration_0027.py tests/test_migration_chain.py tests/db tests/sync tests/backup -q`, ruff, pyright (pg tests too when the URL is set). All pass.
- [ ] **Step 5:** Commit `Add the poster presets table`.

### Task 4: Page service: presets, based-on and template save

**Files:**
- Modify: `bot/web/poster_service.py`, `tests/web/test_poster_routes.py` (`Store` gains `presets`, `preset_ref`, `preset_name` and the new functions; the `store` fixture patches them)

**Interfaces:**
- Consumes: Task 1 to 3.
- Produces: `PosterPageData.presets: list[dict]` and `.based_on: dict`; `class PresetError(ValueError)`; `PosterPageService.save_preset(raw_name: str, raw_template: str) -> str` (new ref), `update_preset(ref: str, raw_template: str) -> str`, `delete_preset(ref: str) -> None`, `custom_presets() -> list[dict]`; `store_template(template, preset_ref: str = "")`. All preset methods raise `PresetError` or `TemplateError` for refused input.

- [ ] **Step 1: Tests** (service level through the fakes):
  - `page_data().presets`: five built-ins first, then custom presets by name; a stored row with broken JSON is skipped.
  - `save_preset`: stores `to_json(without_images(t))` under the stripped name and returns `custom:<id>`. Each name rule refuses with its text, a 21st preset gives `PRESET_LIMIT`, invalid JSON gives `TemplateError`. In every case `store.template` is unchanged and `service.changed == 0`.
  - `update_preset("custom:<id>")` overwrites the template without images and keeps the name; `builtin:standard`, `custom:abc` and `custom:<unknown id>` give `PRESET_UNKNOWN`.
  - `delete_preset` removes the preset; the stored `preset_name` stays.
  - `store_template(t, "custom:3")` stores ref and current name; `"builtin:framed-boxes"` stores `Framed boxes`; `"custom:999"`, `"builtin:nope"` and `"x"` store `("", "")`.
  - `based_on` for a deleted custom ref is `{"ref": "custom:3", "name": "Mine", "removed": True}`.
  - `affected(t)` is 0 for the stored layout saved with another base.
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement** per the Rulings (refs parsed by one helper `_parse_ref(ref) -> tuple[str, str | int] | None`; database errors are logged and raised as `PresetError("The preset could not be saved. Please try again.")`).
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/web -q`, ruff, pyright. All pass.
- [ ] **Step 5:** Commit `Store custom poster presets and the template's preset`.

### Task 5: Routes and page markup

**Files:**
- Modify: `bot/web/poster_routes.py`, `bot/web/poster_page.py` (`_editor_card`, `render_poster`, `render_template_confirm`), `bot/web/app.py` (`TEMPLATE_PATHS`), `tests/web/test_poster_routes.py`

**Interfaces:**
- Consumes: Task 4 service.
- Produces: the three preset routes; the page markup `#pe-preset` (select), `#pe-based-on`, `#pe-modified`, buttons `#pe-preset-reset`, `#pe-preset-save`, `#pe-preset-update`, `#pe-preset-delete` above `#pe-props`; hidden `preset` inputs in `#pe-save` and on the confirmation (Confirm and Cancel forms); `render_poster(..., preset_ref: str | None = None)` and `render_template_confirm(..., preset: str = "")`.

- [ ] **Step 1: Tests:**
  - `ROUTES` gains the three paths (login and CSRF tests cover them); `test_oversized_body_is_413` covers save and update.
  - Save as preset returns JSON with the new entry and `selected`. A refused name gives 400 text/plain with the rule text, and maintenance gives 503.
  - Update and delete with `builtin:standard` give 400.
  - The page embeds `poster-presets` and `poster-based-on` safely (`<` escaped; a preset named `</script>` does not end the block).
  - Save template with `preset=builtin:logo-column`: the confirmation carries the ref in both forms; Confirm stores it; Cancel re-renders with the edits and `poster-based-on` showing that base.
  - No preset route changes `store.template` or `service.changed`.
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement** per the Rulings. Responses use `web.json_response`. The routes read `preset` with `_field`, and the `store` flow passes it through `render_template_confirm` and `page(..., preset_ref=...)`.
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/web -q`, ruff, pyright. All pass.
- [ ] **Step 5:** Commit `Add the poster preset routes and selector markup`.

### Task 6: Editor: selector, based-on, preset actions

**Files:**
- Modify: `bot/web/static/poster-editor.js`, `tests/web/test_poster_routes.py`

**Interfaces:**
- Consumes: Task 5 markup and JSON blocks.
- Produces: JS `canonical(value)`, `isModified()`, `loadPreset(ref)`, `drawPresetBar()`, `postPreset(path, fields)`; constants `MAX_PRESET_NAME`, `MAX_PRESETS`.

- [ ] **Step 1: Tests:** the served script contains `canonical`, `loadPreset`, `/poster/presets/save`, `window.confirm`; the no-dangerous-calls test still passes.
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement:**
  - The selector lists `Built-in` and `Your presets` option groups. Picking one calls `loadPreset`, which asks with `window.confirm("Replace your unsaved changes with this preset?")` when the editor differs from what it last loaded. Then it deep-copies the preset template into `template`, sets the base ref, redraws, calls `changed()` (preview, unsaved), and keeps the selection in sync.
  - `#pe-based-on` shows `Based on: <name>`, or `<name> (removed)`, or nothing. `#pe-modified` is shown while `isModified()`; it is re-checked in `changed()`.
  - Reset to preset reloads the base (built-in: the shipped template from the block) and is disabled without a base.
  - Save as preset uses `window.prompt` for the name, with client checks mirroring length and count. It POSTs `name`, `template` and `csrf`, then updates the list and base from the JSON. A 400 text shows in `#pe-status`.
  - Update preset (custom base only) and Delete preset (custom only, `window.confirm`) work the same way; after a delete the base shows `(removed)`.
  - Save template fills the hidden `preset` field with the base ref.
  - `defaultParts` creates every `LineupPart` key.
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/web -q`, ruff. Browser smoke test (skill `run` or Playwright):
  1. Pick each built-in and check the preview.
  2. Edit something; the modified marker appears. Reset to preset clears it.
  3. Save as preset, change something, Update preset, reload: the preset persists and the stored template is unchanged.
  4. Save template through the confirmation; after reload the based-on shows.
  5. Delete the preset; it shows `(removed)`.
  6. Pick a preset with unsaved edits; the confirm appears. No console errors.
- [ ] **Step 5:** Commit `Add the preset selector and actions to the poster editor`.

### Task 7: Docs and whole-branch check

**Files:**
- Modify: `CHANGELOG.md`, `docs/user-guide.md` (section 7.12, the "Template editor" bullets: a new "Presets" bullet; "Save and reset")

- [ ] **Step 1:** Add one entry under `## [Unreleased]` / `### Added`. Poster presets: five built-in layouts (Logo column, Centred columns, Time and genre, Framed boxes, Standard); up to 20 custom presets per server (save as, update, delete); "Based on" with a modified marker and Reset to preset; picking or saving a preset changes no poster until the template is saved and confirmed; image choices are not stored in presets. The user guide gets the same, with the name rules. No em dashes.
- [ ] **Step 2:** Run the full suite `.venv/bin/python -m pytest -q`, `.venv/bin/ruff check .`, `.venv/bin/pyright bot`. All green, including `tests/test_no_em_dash.py`.
- [ ] **Step 3:** Confirm no event gets a new review from the upgrade: the release 1 and 2 guards (pinned `to_json` literal, render hash, digest) pass in the full run.
- [ ] **Step 4:** Commit `Document poster presets`. Whole-branch review follows the superpowers flow; merge, push and release decisions are the owner's.
