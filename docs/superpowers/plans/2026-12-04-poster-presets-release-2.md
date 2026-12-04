# Poster Presets, Release 2: Images

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A server keeps up to 20 named uploaded images, managed on the Poster page next to the club logo and QR code. A template can place them in up to 10 `image` elements, and the title can show an image instead of its text, falling back to the text when the image is missing.

**Architecture:** A new asset kind `image` in `poster_assets` (migration 0026 widens the kind check). The template keeps the asset id in two new optional `Element` keys, `asset` and `source`. Both are dropped by `to_json` at their default. The renderer gets image bytes from the existing `assets` mapping under the key `image:<id>`. An id with no matching `image` asset is drawn as nothing; the stored template is never rewritten. The digest gets an `images` entry only when a template uses an image, so existing digests stay the same. The editor gets an image element, a title source switch and an image picker fed from a new JSON block.

**Tech Stack:** Python 3.13+, Pillow, asyncpg, Alembic, aiohttp (web admin), plain JavaScript editor (`bot/web/static/poster-editor.js`), pytest.

**Spec:** `docs/superpowers/specs/2026-12-04-poster-presets-design.md`, section "Images" (release 2 of 3 in its "Delivery order"). Builds on release 1 (`docs/superpowers/plans/2026-12-04-poster-presets-release-1.md`), already on branch `poster-presets`.

## Global Constraints

- Run tests with `.venv/bin/python -m pytest <path> -q`, lint with `.venv/bin/ruff check .`, types with `.venv/bin/pyright bot` (CI gates `pyright bot`). Line length 100.
- No em dashes in any file (`tests/test_no_em_dash.py`). All texts in English.
- Canvas is 1080 x 1920 (`CANVAS`). The default template must not change. A template stored before this release must load, render and digest exactly as before, and `to_json`, `input_digest` and `render` must give identical results for it.
- Every new template key is optional and left out by `to_json` while it has its default value.
- All input is validated by `from_json` as today (exact keys, exact scalar types, ranges); the editor JS only mirrors limits.
- Uploaded images are untrusted: they go through `process_logo_async` (`bot/services/logo.py`: 5 MB, 4096 px per side, 16 MP, PNG/JPEG only, re-encoded PNG) like the club logo, and the renderer opens them with `_open(..., LOGO_MAX_PIXELS, ...)`.
- The editor JS never uses `innerHTML`, `outerHTML`, `insertAdjacentHTML` or `document.write` (tested); texts are set with `textContent`.
- Web security as for the other poster routes: session, CSRF (routes registered in `bot/web/poster_routes.py` behind `create_app`), escaped output (`_e`), body limits (`MAX_UPLOAD` for `/poster/assets/add`, `MAX_TEMPLATE` for template paths).
- Commits: author `M4XXX <44500247+M4XXX@users.noreply.github.com>`, no co-author or AI attribution lines (the user's CLAUDE.md overrides any harness attribution text), check the staged diff for secrets before each commit.
- Branch: `poster-presets`. The CHANGELOG `[Unreleased]` section gets one entry in Task 6. No version bump, no release, no merge in this plan.

## Rulings (decided here, binding for all tasks)

- **Asset kind:** `image` joins `club_logo`, `qr`, `font` in `poster_assets.kind`. Migration `0026_poster_images.py` (revises `0025`) replaces the column check `poster_assets_kind_check` with `CHECK (kind IN ('club_logo', 'qr', 'font', 'image'))`. The downgrade deletes the `image` rows, then restores the old check. The single-row index `poster_assets_single` is unchanged: images are added, never replaced.
- **Limits:** `MAX_IMAGE_ASSETS = 20` per server (checked in `PosterPageService.add_asset` before the insert, as `MAX_FONTS`), same byte, pixel and format limits as the club logo. Name: the optional form field `name`, cleaned with `one_line` and cut to `MAX_ASSET_NAME` (100). When it is empty, the file name is used, as today. Names need not be unique.
- **Element keys** (defaults in brackets): `asset: int` [0] (0 = no image, else 1..`MAX_ASSET_ID` = 2**31 - 1), `source: str` ["text"] (`TITLE_SOURCES = ("text", "image")`). `IMAGE_TYPE = "image"`, `MAX_IMAGES = 10` image elements per template; `image` is not in `SINGLE_TYPES`. `source == "image"` is only allowed on the `title` element. `asset != 0` is only allowed on `title` and `image` elements. Like `club_logo`, an `image` element ignores text, font, colour, size and the effect keys (frost still works). No check that the id exists: assets may be deleted after the template was saved.
- **Asset lookup:** `IMAGE_KEY_PREFIX = "image:"` and `image_key(asset_id: int) -> str` in `bot/poster/data.py`. `PosterService._inputs` puts every asset of kind `image` into `assets[image_key(asset.id)]`. Club logo, QR and fonts are unchanged.
- **Drawing:** an enabled `image` element with `asset != 0` is drawn with `_paste_fitted(canvas, assets.get(image_key(e.asset)), box, Image.Resampling.LANCZOS)` (aspect ratio kept, fitted and centred). Otherwise it draws nothing. `_paste_fitted` returns `bool` (True when something was pasted); existing callers ignore it. A title with `source == "image"` and `asset != 0` is pasted the same way and its text and effects are skipped. When nothing was pasted (no id, missing, foreign kind, undecodable), the text title is drawn as today. Image elements are drawn in list order like the others.
- **Deleted asset:** the stored template keeps the id; "cleared at the next render" means the renderer and digest treat it as missing. `asset_users(t: Template, asset_id: int) -> tuple[str, ...]` (template.py) returns the ids of the elements whose `asset` equals `asset_id`. `remove_asset` reads the stored template before deleting. When parts used the asset, it returns `ActionResult(True, ASSET_REMOVED_USED.format(parts=...))` with labels `Title` and `image box <id>`, joined with ", ". `ASSET_REMOVED_USED = "Removed. It was used by: {parts}. These parts now draw nothing; the title shows its text."` The route then renders the page with that message (200) instead of redirecting.
- **Digest:** `input_digest` adds `content["images"] = {element_id: _sha(assets.get(image_key(e.asset)))}` for enabled `image` elements with `asset != 0` and an enabled title with `source == "image"` and `asset != 0`. The key is only added when that dict is not empty. `"image"` joins `_NO_TEXT_TYPES`.
- **Editor data:** the page embeds `_json_block("poster-images", [{"id": a.id, "name": a.name}, ...])` for assets of kind `image`, in id order. The thumbnail route `ASSET_IMAGE_PATH` serves kinds `club_logo`, `qr` and `image` (`get_image_asset` widened), never fonts.

## Review Focus

1. Template stored before this release: `from_json` then `to_json` returns the identical string, and the digest (pinned literal) and render (pinned hash from release 1) are unchanged. Tests in Task 2 and Task 3.
2. A template naming a deleted, undecodable or non-image asset id (a club logo's id, 2**31 - 1) renders without raising: the image element draws nothing and the title falls back to its text; the preview returns 200. Test in Task 3 and Task 4.
3. Hostile input is refused with `TemplateError` or a 400 page, never a 500: `asset` -1, 2**31, `true`, `"1"`; `source` `"image"` on a date element; `asset` on a text element; 11 image elements; a non-image upload, a 21st image, a 6 MB file. Tests in Task 2 and Task 4.
4. Thumbnails: `GET /poster/assets/image` serves an image asset of this guild only, never a font, and with `Cache-Control: no-store`. Test in Task 1 and Task 4.
5. The largest legal template, as the editor sends it (`asdict` with every key; 10 text boxes, 10 lines, 10 frames, 10 images, four parts), url-encoded fits `MAX_TEMPLATE`. Test in Task 5.

---

### Task 1: Migration and database layer for image assets

**Files:**
- Create: `migrations/versions/0026_poster_images.py`, `tests/test_migration_0026.py`
- Modify: `bot/db/posters.py` (`AssetInfo.kind` comment, `get_image_asset`), `tests/db/test_posters.py`, `tests/test_migration_chain.py` (head `"0026"`), `tests/pg/test_posters_repo.py`

**Interfaces:**
- Consumes: `put_asset`, `list_assets`, `load_assets`, `delete_asset` (unchanged; `image` rows are inserted because the `ON CONFLICT` index only covers `club_logo` and `qr`).
- Produces: revision `"0026"` (down `"0025"`); `get_image_asset(pool, guild_id, asset_id)` with `kind IN ('club_logo', 'qr', 'image')`.

- [ ] **Step 1: Tests first.** `tests/test_migration_0026.py` in the style of `test_migration_0024.py`: `(revision, down_revision) == ("0026", "0025")`; upgrade SQL contains `ALTER TABLE poster_assets DROP CONSTRAINT poster_assets_kind_check` and `ADD CONSTRAINT poster_assets_kind_check CHECK (kind IN ('club_logo', 'qr', 'font', 'image'))`; downgrade SQL contains `DELETE FROM poster_assets WHERE kind = 'image'` before `CHECK (kind IN ('club_logo', 'qr', 'font'))`. `test_migration_chain.py`: head `["0026"]`. `tests/db/test_posters.py`: rename `test_get_image_asset_reads_only_logo_or_qr_of_the_guild` to `..._logo_qr_or_image_...` asserting `"guild_id = $1 AND id = $2 AND kind IN ('club_logo', 'qr', 'image')"`. `tests/pg/test_posters_repo.py` (opt-in real SQL): two `put_asset(..., "image", ...)` calls give two rows with different ids; `get_image_asset` returns an image's bytes and `None` for a font id.
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement** the migration (`op.execute` statements, docstring like 0025) and widen `get_image_asset` (docstring: "club logo, QR code or image, never a font").
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/test_migration_0026.py tests/test_migration_chain.py tests/db/test_posters.py -q`, ruff, pyright. All pass. If `RAVEBOT_TEST_POSTGRES_URL` is set, also `tests/pg/test_posters_repo.py`.
- [ ] **Step 5:** Commit `Add the image asset kind for posters`.

### Task 2: Template model: image elements and title source

**Files:**
- Modify: `bot/poster/template.py`, `tests/poster/test_template.py`

**Interfaces:**
- Produces: `Element.asset`, `Element.source`; constants `IMAGE_TYPE`, `MAX_IMAGES`, `TITLE_SOURCES`, `MAX_ASSET_ID`; `asset_users(t, asset_id) -> tuple[str, ...]`; `_OPTIONAL_KEYS[Element]` gains `"asset"`, `"source"`.

- [ ] **Step 1: Tests:**
  - `test_image_keys_left_out_at_default`: the pinned `to_json(default_template())` literal from release 1 still matches; no `"asset"` or `"source"` in it.
  - Round trip of a template with `Element("image1", "image", 700, 80, 300, 300, asset=7)` and the title with `source="image", asset=7`: both keys are stored and `from_json(to_json(t)) == t`.
  - 10 image elements accepted, 11 refused (`"At most 10 image elements are allowed."`).
  - Refused (parametrised, `TemplateError`): `asset` -1, 2**31, `True`, `"1"`; `source` `"logo"`; `source="image"` on `date`, on `text`, on `image`; `asset=3` on `text`, `club_logo`, `lineup`.
  - Accepted: title with `source="image", asset=0` (falls back to text at render); `image` element with `asset=0`.
  - `asset_users`: template with title `asset=5` and image elements `image1` (`asset=5`) and `image2` (`asset=6`) returns `("title", "image1")` for 5 and `()` for 9.
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement:** add the two fields at the end of `Element`; allow `IMAGE_TYPE` in `_validate_element`; range and placement rules in a new `_validate_image(e)` called from `_validate_element`; count rule in `_validate`; `asset_users`. Update the module docstring (image elements ignore text, font, colour and size like `club_logo`).
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/poster tests/web/test_poster_routes.py -q`, ruff, pyright. All pass.
- [ ] **Step 5:** Commit `Add image elements and the title source to the poster template`.

### Task 3: Renderer, digest and poster inputs

**Files:**
- Modify: `bot/poster/render.py` (`_paste_fitted`, `render_image`), `bot/poster/data.py` (`image_key`, `_NO_TEXT_TYPES`, `input_digest`), `bot/services/posters.py` (`_inputs`), `tests/poster/test_render.py`, `tests/poster/test_data.py`, `tests/services/test_posters.py`

**Interfaces:**
- Consumes: Task 2 fields.
- Produces: `IMAGE_KEY_PREFIX`, `image_key(asset_id: int) -> str` in `data.py`; `_paste_fitted(...) -> bool`; `_Inputs.assets` holding `image:<id>` keys.

- [ ] **Step 1: Pin the digest guard** on the unchanged code: `input_digest(sample_data(6, t), t, {}, fonts)` for `t = default_template()` as literal `test_default_digest_is_unchanged` in `test_data.py` (comment: regenerate only on a deliberate change). The render hash guard from release 1 stays.
- [ ] **Step 2: Tests** (fail first):
  - Render: an `image` element with `asset=4` and `assets={"image:4": red 40x20 PNG}` colours pixels only inside its box, with aspect ratio 2:1 kept and centred. With `asset=0`, with `assets={}`, or with `assets={"image:4": b"junk"}`, the canvas equals the render without the element.
  - Title with `source="image", asset=4` and a PNG: the title box shows the image and no text ink outside the pasted image; with a missing asset the render equals the plain text-title render (byte-equal images).
  - Title in image mode with glow set: no glow is drawn when the image is pasted.
  - Digest: unchanged for a template whose image element has `asset=0`; changes when the image bytes of a used asset change; changes when a used asset disappears from `assets`; unchanged when the bytes of an asset used only by a disabled image element change; `"image"` elements add no text.
  - `tests/services/test_posters.py`: `_inputs` with stored assets `club_logo`, `font`, `image` (id 8) gives `assets == {"club_logo": ..., "image:8": ...}` and the font under `upload:<id>`.
- [ ] **Step 3: Implement** per the Rulings. In `render_image` the title branch tries the image first, and the `image` branch sits next to `club_logo`. Keep the plain text path byte-identical (guard tests).
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/poster tests/services/test_posters.py -q`, ruff, pyright. All pass, including both guards.
- [ ] **Step 5:** Commit `Draw image elements and the image title`.

### Task 4: Poster page: image uploads and removal

**Files:**
- Modify: `bot/web/poster_service.py` (`add_asset`, `remove_asset`, `IMAGE_KINDS`, texts), `bot/web/poster_page.py` (`_ASSET_CARDS`, `_asset_card`, `_asset_label`, `_editor_card` JSON block), `bot/web/poster_routes.py` (`post_asset_add` reads `name`, `post_asset_remove` renders used-parts message), `tests/web/test_poster_routes.py`

**Interfaces:**
- Consumes: Task 1 kind, Task 2 `asset_users`.
- Produces: `add_asset(kind, filename, data, name: str = "")`; `IMAGE_KINDS = ("club_logo", "qr", "image")`; `MAX_IMAGE_ASSETS = 20`; texts `IMAGE_LIMIT = "There are already 20 images. Remove one first."`, `ASSET_KIND = "Choose what to upload: club logo, QR code, image or font."`, `ASSET_REMOVED_USED`; card kind `image` titled `Images`; JSON block `poster-images`.

- [ ] **Step 1: Tests** (extend `Store`: `put_asset` already appends non-single kinds; `get_image_asset` allows `image`):
  - Upload `kind=image` with `name=" Mascot "` stores kind `image` named `Mascot`, re-encoded PNG, `service.changed == 1`; without `name` the file name is used; two uploads give two assets.
  - 21st image refused with `IMAGE_LIMIT` (400), nothing stored; text file and 6 MB file refused with `IMAGE_INVALID`.
  - The page shows an `Images` card between `QR code` and `Fonts` with a `name="name"` input (`maxlength="100"`), a thumbnail `src="/poster/assets/image?id=N"` and the name as text per image; names are escaped (`<b>` name shows as `&lt;b&gt;`).
  - The page embeds `poster-images` with `[{"id": N, "name": "Mascot"}]` only for kind `image`.
  - Thumbnail route returns the PNG for an image id and 404 for a font id.
  - Remove an image used by the stored template's title and `image1`: 200 page with `Removed. It was used by: Title, image box image1.`; the stored template is unchanged; an unused image still redirects to `?done=asset-removed`.
  - Preview with a template whose image element names a removed id returns a 1080x1920 JPEG.
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement:** `add_asset` processes `image` like the logo kinds and counts images before `put_asset`. `remove_asset` loads `get_template` (unreadable or missing means no users) and builds the message. Image card hint `PNG or JPEG, max. 5 MB, at most 20 images.` with the extra name field (label `Name`, hint `Shown in the editor. Empty uses the file name.`). Route: `if result.ok and result.message == ASSET_REMOVED: redirect`, else `page(request, result, 200 if result.ok else 400)`.
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/web -q`, ruff, pyright. All pass.
- [ ] **Step 5:** Commit `Upload and manage poster images`.

### Task 5: Editor: image elements, title source, placeholder

**Files:**
- Modify: `bot/web/static/poster-editor.js`, `bot/web/poster_page.py` (button `#pe-add-image`, placeholder CSS in `_EDITOR_CSS`), `tests/web/test_poster_routes.py`

**Interfaces:**
- Consumes: `poster-images` block, Task 2 keys.
- Produces: button `#pe-add-image`; JS `addImage()`, `imageFields(element)`, `titleSourceFields(element)`, `imageName(id)` (name or `null` when the id is not in the list); constants `MAX_IMAGES`, `TITLE_SOURCES`, `IMAGE_TYPE`; `LABELS.image = "Image"`; `effectDefaults()` also returns `asset: 0, source: "text"`, so every element the editor creates carries every `Element` key.

- [ ] **Step 1: Tests:** the page contains `id="pe-add-image"`; the served script contains `addImage`, `imageFields`, `titleSourceFields`, `poster-images`; the no-dangerous-calls test still passes; preview POST with a title in image mode and two image elements (one empty) returns a JPEG; preview with `source="image"` on `date` returns 400. `test_largest_template_fits_the_body_limit`: build the template of Review Focus 5 as `json.dumps(asdict(t))`, `urllib.parse.urlencode({"template": raw, "csrf": "x" * 64})` is shorter than `MAX_TEMPLATE`, and a save POST of it reaches the confirmation page (not 413).
- [ ] **Step 2:** Run; they fail.
- [ ] **Step 3: Implement:**
  - `addImage()`: `id image1...`, `x 340, y 760, w 400, h 400`, `asset 0`. Images are removable like own texts, and the button disables at 10.
  - `imageFields`: a select with `No image` (value 0), then the images by name. When the id is not in the list, there is an extra selected option `Removed image`, and the line `The chosen image was removed. The poster draws nothing here.` appears.
  - `titleSourceFields` (title only, before the text fields): source select `Text` / `Image`. With `Image`, show the same image select and the line `Without an image the title text is shown.`
  - Canvas placeholder: an image element without an existing image gets class `ph` (dashed outline, label `Image: none`); with one, the label is `Image: <name>`. A title in image mode is labelled `Title (image)`. The placeholder exists only in the editor.
  - Every change calls `changed()`.
- [ ] **Step 4:** Run `.venv/bin/python -m pytest tests/web -q`, ruff. Then smoke-test in a browser (skill `run` or Playwright): upload an image, add an image element, pick the image, switch the title to image mode, and check that the preview updates. Remove the image on the page: the success message names the parts, the editor shows `Removed image`, and there are no console errors.
- [ ] **Step 5:** Commit `Add image elements and the image title to the poster editor`.

### Task 6: Docs and whole-branch check

**Files:**
- Modify: `CHANGELOG.md`, `docs/user-guide.md` (section 7.12, the "Template editor" bullets "Elements" and "Uploads")

- [ ] **Step 1:** Add one entry under `## [Unreleased]` / `### Added`: poster images: up to 20 named images per server on the Poster page; up to 10 image elements per template; the title can show an image and falls back to its text; removing a used image names the template parts that used it; existing templates and posters unchanged. In the user guide: the Images upload card (limits, names), image elements and the title source in "Elements", and what happens when a used image is removed. No em dashes.
- [ ] **Step 2:** Run the full suite `.venv/bin/python -m pytest -q`, `.venv/bin/ruff check .`, `.venv/bin/pyright bot`. All green, including `tests/test_no_em_dash.py`.
- [ ] **Step 3:** Confirm no event gets a new review from the upgrade: the pinned `to_json(default_template())` literal, the pinned render hash and the pinned digest (Task 3) pass in the full run.
- [ ] **Step 4:** Commit `Document poster images`. Whole-branch review follows the superpowers flow; merge, push and release decisions are the owner's.
