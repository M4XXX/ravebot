# Admin page: DJ lookup by Discord name, editable schedule, switches, event preview — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the six admin-page changes in the design: DJ add/edit by unique Discord name with automatic guest linking, an editable Schedule tile with a confirmation step, the shared on/off switch on three pages, the Defaults tile layout, and a live Discord event preview.

**Architecture:** Server-rendered HTML in `bot/web/pages.py` and sibling modules, one small script per feature under `bot/web/static/`, no inline script (CSP `script-src 'self'`). The schedule save logic moves from `bot/ui/setup_wizard.py` into a service that the wizard and the web page both call. The DJ name lives in a new `djs.discord_name` column.

**Tech Stack:** Python 3.13+, aiohttp, asyncpg, alembic, disnake, pytest (`uv run pytest`, `uv run ruff check bot tests`).

**Spec:** `docs/superpowers/specs/2026-12-04-admin-page-schedule-and-switches-design.md`

## Global Constraints

- English text everywhere; admin-page output stays escaped with `_e`; every mutation keeps session + CSRF and the maintenance refusal (`_maintenance(service)`).
- No inline script; scripts are files under `bot/web/static/` and all DOM is built with `createElement`/`textContent`.
- Schema change only through an alembic migration; backups use `information_schema`, so no export change is needed.
- `/setup` behaviour stays identical; `tests/ui/test_setup_wizard.py`, `tests/ui/test_setup_options.py`, `tests/test_setup.py` must pass unchanged at the end of Task 7.
- Discord names: unique account name, exact case-insensitive match, leading `@` ignored, no `#discriminator`, never the server nickname. ID and name are mutually exclusive (UI and server).
- Schedule field limits are `/setup`'s: interval 1–`_MAX` of the wizard's interval value step, lookahead from the wizard's lookahead value step, first date empty or an ISO date.
- Commits: author `M4XXX <44500247+M4XXX@users.noreply.github.com>`, no AI attribution, work on branch `admin-page-changes`, merge to main only after review.

## Review Focus

- Name field gets `@Luna_DJ`, `  luna  `, a 1-character name, a 33-character name, or Unicode: normalised or refused with a message, never a crash or a wrong match.
- A crafted POST with both ID and name, or an ID with a name for someone else: refused by the server (Task 5).
- A joining member whose name matches a guest but who is already a DJ: no conversion, an admin-log note, guest unchanged (Task 6).
- Schedule save with empty/past/invalid first date, interval 0, lookahead 0 or huge: message, nothing stored (Task 8).
- A replayed or stale confirmation POST, or Apply with an unresolved conflict: refused, nothing half-applied, no duplicate events (Task 8).
- Live preview with an unknown placeholder, unbalanced braces, empty text or a 6000-character text: JSON with problems, no 500, answers during maintenance (Task 4).

## File Structure

- `bot/web/pages.py` — shared `toggle()` + `TOGGLE_CSS`; booking-rules, announcements, schedule renderers.
- `bot/web/poster_page.py` — imports the shared toggle (loses its own copy).
- `bot/web/discord_events_page.py`, `bot/web/static/discord-events.js` — switch card, preview tile, script.
- `bot/services/discord_lookup.py` (new) — `find_member_by_username`.
- `bot/services/dj_admin.py`, `bot/db/djs.py`, `migrations/versions/0028_dj_discord_name.py` (new) — name storage, add/edit, guest conversion.
- `bot/web/dj_add.py`, `bot/web/static/dj-form.js`, `bot/web/app.py` — name field, check, mutual exclusion.
- `bot/cogs/onboarding.py` — `on_member_join` and startup scan calling the linker.
- `bot/services/schedule_settings.py` (new) — plan/apply shared by wizard and web; `bot/ui/setup_wizard.py` calls it.
- `bot/web/schedule_page.py`, `bot/web/app.py`, `bot/web/pages.py` — schedule tile form, confirmation page, routes.
- `CHANGELOG.md`, `docs/user-guide.md` — user-facing notes.

---

### Task 1: Shared on/off switch

**Files:** Modify `bot/web/pages.py`, `bot/web/poster_page.py`; Test `tests/web/test_pages.py`.

**Interfaces:**
- Produces: `toggle(name: str, label: str, checked: bool, *, attrs: str = "") -> str` in `bot/web/pages.py` (same markup as `poster_page._toggle`, `attrs` is appended inside the `<input>`); `TOGGLE_CSS: str` included in every page's `<style>` by `_page`.

- [ ] **Step 1: Write failing tests** in `tests/web/test_pages.py`: `test_toggle_renders_a_switch_checkbox` (output contains `role="switch"`, `name="x"`, `value="on"`, `checked` only when True, label escaped) and `test_every_page_carries_the_toggle_css` (`render_login()` or `render_booking_rules(...)` contains `.tgl-track`).
- [ ] **Step 2: Run** `uv run pytest tests/web/test_pages.py -k toggle -v` → FAIL (`toggle` missing).
- [ ] **Step 3: Implement** `toggle`/`TOGGLE_CSS` by moving the CSS string and `_toggle` out of `poster_page.py`; `poster_page.py` imports `toggle` and its tests keep passing; `_page` appends `TOGGLE_CSS`.
- [ ] **Step 4: Run** `uv run pytest tests/web -q` → PASS.
- [ ] **Step 5: Commit** `feat: share the on/off switch across admin pages`.

### Task 2: Switches on booking rules and announcements

**Files:** Modify `bot/web/pages.py` (`render_booking_rules` ~1129–1142, `render_announcements` ~1377), `tests/web/test_booking_rules_routes.py`, `tests/web/test_announcements_routes.py`.

**Interfaces:** Consumes `toggle()` (Task 1). Form field names and value `on` are unchanged, so routes need no change.

- [ ] **Step 1: Write failing tests**: booking rules page contains `role="switch"` for `slot_limit_enabled` and `cancel_cutoff_enabled` and no `type="checkbox"` without `role="switch"`; announcements page has switches for `general`, `start`, `publish`; the line `Current channel: #announcements (111)` appears inside the same `.fld`/row element as the `channel` input (assert it comes after the input and before the first switch, within one `<div class="chanrow">`).
- [ ] **Step 2: Run** the new tests → FAIL.
- [ ] **Step 3: Implement**: replace `_checkbox` uses with `toggle` wrapped in `<div class="row">` with the label text kept as `<span class="who">`; in `render_announcements` put the channel input and the `kv` text in `<div class="chanrow">` (flex, wrap on narrow screens); delete `_checkbox` once unused (Task 3 removes its last use).
- [ ] **Step 4: Run** `uv run pytest tests/web -q` → PASS (update older assertions that matched `type="checkbox"`).
- [ ] **Step 5: Commit** `feat: switches on booking rules and announcements`.

### Task 3: Discord events switch (instant apply)

**Files:** Modify `bot/web/discord_events_page.py`, `bot/web/app.py` (`post_discord_events_settings`), `bot/web/pages.py` (`_page` accepts the script); Create `bot/web/static/discord-events.js`; Test `tests/web/test_discord_events_page.py`.

**Interfaces:** Consumes `toggle()`. Produces: `POST /discord-events/settings` answers `{"ok": bool, "message": str}` (HTTP 200, or 503 during maintenance) when the request header `Accept` is `application/json`; unchanged redirect behaviour otherwise.

- [ ] **Step 1: Write failing tests**: the first card has the switch in its header row (`class="cardhead"` contains `role="switch"`), has no Save button inside the settings form, keeps the description paragraph; `POST /discord-events/settings` with `Accept: application/json` returns JSON ok, and with maintenance returns `ok: false` and the refusal text; the page includes `<script src="/static/discord-events.js" defer>`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** the header row and JSON branch; `discord-events.js` listens for `change` on the switch, POSTs the form data (csrf + `enabled` only when on) with `Accept: application/json`, on `ok:false` or network error reverts `checked` and writes the message into a `role="status"` element under the header. Wrap the hidden form fields so the form still posts without JS only through a `<noscript>` Save button (cheap, keeps no-JS users working).
- [ ] **Step 4: Run** `uv run pytest tests/web/test_discord_events_page.py -q` → PASS.
- [ ] **Step 5: Commit** `feat: Discord events switch applies instantly`.

### Task 4: Discord event preview (live)

**Files:** Modify `bot/web/service.py`, `bot/web/discord_events_page.py`, `bot/web/app.py` (route + body limit set), `bot/web/static/discord-events.js`; Test `tests/web/test_discord_events_page.py`, `tests/web/test_service.py`.

**Interfaces:**
- Produces: `@dataclass(frozen=True) DiscordEventPreview(ok: bool, problems: list[str], name: str, when: str, location: str, description: str)` and `AdminPageService.preview_discord_event(text: str) -> DiscordEventPreview` (renders `text`, or the default template when empty, for the next real event or `sample_event()`, using `build_fields`-style fitting: name 100, location 100, description `fit_description`). Route `POST /discord-events/preview` (form field `text`, csrf, read-only, no maintenance refusal, body limit like the template check) returning JSON with those fields.

- [ ] **Step 1: Write failing tests**: service test with text `"Hi {title} at {location}"` → `ok`, description contains the sample title and location; unknown placeholder → `ok False`, `problems` names it; empty text → default template, `ok True`; 6000-char text → `ok False` or fitted, never raises. Route test: JSON shape, 401/redirect without session, answers while `service.maintenance()` returns a refusal, CSRF required.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** the method (reuse `check_template`, `render`, `fit_description`, `fit_text` from `announcement_template`/`discord_events`), the route, a "Preview" card at the bottom of `render_discord_events` (mock: cover placeholder, date/time line, name, description with `white-space:pre-wrap`, "sample event" note) and the JS: on `input` of the textarea, debounce 300 ms, POST, fill the mock with `textContent`, show problems under it, ignore out-of-order answers (serial counter, as `dj-form.js` does).
- [ ] **Step 4: Run** `uv run pytest tests/web -q` → PASS.
- [ ] **Step 5: Commit** `feat: live Discord event preview`.

### Task 5: Discord name storage, lookup and the Add/Edit DJ form

**Files:** Create `migrations/versions/0028_dj_discord_name.py`, `bot/services/discord_lookup.py`; Modify `bot/db/djs.py`, `bot/services/dj_admin.py`, `bot/web/service.py`, `bot/web/dj_add.py`, `bot/web/app.py`, `bot/web/pages.py` (`render_dj_form`), `bot/web/static/dj-form.js`; Test `tests/db/test_djs.py`, `tests/services/test_dj_admin.py`, `tests/web/test_dj_add.py`, `tests/web/test_dj_routes.py`, `tests/pg/` migration test if the repo has one per migration (`tests/test_migration_0027.py` pattern).

**Interfaces:**
- Produces: column `djs.discord_name text NULL` + unique index on `lower(discord_name)`; `get_dj_row`/`get_all_dj_rows` include `discord_name`; `insert_dj(..., discord_name: str | None = None)`.
- `normalize_discord_name(raw: str | None) -> str | None` in `bot/services/dj_admin.py`: strip, drop one leading `@`, lowercase; returns `None` for empty; raises `ValueError` unless it matches `^[a-z0-9_.]{2,32}$`.
- `async find_member_by_username(guild, name: str) -> disnake.Member | None` in `bot/services/discord_lookup.py`: scan `guild.members` for `member.name.lower() == name`, else `await guild.query_members(query=name, limit=10)` filtered the same way; never matches nick/display name.
- `DjAdminService.add_dj(..., discord_name: str | None = None)`: refuses with `"Enter either a Discord user ID or a Discord user name, not both."` when both given; with a name: member found → `discord_id = member.id` (normal DJ, `active_booking=True`); not found → guest id, `discord_name` stored. `edit_dj` accepts key `discord_name` only for a guest (clear or change; same validation, same refusal when it resolves to an existing member: the guest is linked instead via Task 6's `link_guest`).
- `POST /djs/check` accepts `discord_name` (form) next to `discord_id`; both non-empty → `state: "invalid"`, text the refusal above. Name found → same JSON as an ID member check plus `"will_be": "Discord DJ"` and `"discord_id"`; not found → `state: "guest_pending"`, `will_be: "Guest"`, text `"No member with this name on this server. The DJ is saved as a guest and linked automatically when someone with this name joins."`.

- [ ] **Step 1: Write failing tests**: `normalize_discord_name` table (`@Luna_DJ`→`luna_dj`, `"  luna "`→`luna`, `""`→None, `"a"`, 33 chars, `"lu na"`, `"Łuna"` → ValueError); lookup with fake guest members (nick equal to the name must not match; cache miss falls back to `query_members`); `add_dj` cases (found / not found stored as guest / both given / duplicate name in `discord_name` index → `DjResult(False, …)`); `/djs/check` JSON for the three states; `render_dj_form` shows both inputs, the Check button in the same `.idrow` flex row with `align-items:flex-end`; migration up/down on a pg database.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** in this order: migration, db layer, `normalize_discord_name` + lookup module, service, web check route and add/edit routes (`_DJ_FIELDS` gains `discord_name`; server rejects both fields set), form markup (name input `name="discord_name"`, helper `Optional · the unique @name, not the server nickname`), JS mutual exclusion (typing in one input sets `disabled` on the other, clearing re-enables; `runCheck` sends both fields; a disabled input is not submitted, which also keeps the server rule consistent).
- [ ] **Step 4: Run** `uv run pytest tests/web tests/services tests/db -q` and the pg subset with `RAVEBOT_TEST_POSTGRES_URL` set (podman postgres) → PASS.
- [ ] **Step 5: Commit** `feat: add and edit DJs by Discord user name`.

### Task 6: Link guests automatically when the member joins

**Files:** Modify `bot/db/djs.py`, `bot/services/dj_admin.py`, `bot/cogs/onboarding.py`, `bot/main.py` if startup wiring is needed; Test `tests/db/test_djs.py`, `tests/services/test_dj_admin.py`, `tests/cogs/test_onboarding_join.py` (new).

**Interfaces:**
- Produces: `async find_guest_by_discord_name(pool, name: str) -> dict | None`; `async convert_guest(pool, guest_id: int, real_id: int) -> bool` (one transaction: `UPDATE djs SET discord_user_id=$real, discord_name=NULL, active_booking=true` and `UPDATE slot_locks SET discord_user_id=$real WHERE discord_user_id=$guest`; returns False when the real ID already has a DJ row or the guest is gone); `DjAdminService.link_guest(member) -> bool` (look up by `member.name`, convert, then `sync_dj` for the old and the new ID so the Notion mirror trashes and recreates the page, and log "linked guest X to @name" via `_log`); `DjAdminService.link_all_guests(guild) -> int` (loop over guests with a stored name, uses `find_member_by_username`).
- A real ID that is already a DJ: no conversion, log line to the admin log `"Guest X matches @name, who is already a DJ. Not linked."`, return False.

- [ ] **Step 1: Write failing tests**: `convert_guest` moves the DJ row and its slot locks and returns True; second call returns False; existing real DJ → False and nothing changed (pg test); `link_guest` for a matching member converts and syncs both IDs (fake ctx records `changed` calls), for a non-matching member does nothing; `on_member_join` in the home guild calls `link_guest`, in another guild it does not, an exception inside is logged and does not propagate; startup/periodic call of `link_all_guests` converts a guest whose member is already on the server.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement**; run `link_all_guests` once after the sync cycle starts and on the existing 5-minute poll loop in `bot/cogs/events.py` (skip while `ctx.maintenance`).
- [ ] **Step 4: Run** `uv run pytest -q` for touched dirs → PASS.
- [ ] **Step 5: Commit** `feat: link a guest DJ automatically when the member joins`.

### Task 7: Shared schedule settings service (refactor)

**Files:** Create `bot/services/schedule_settings.py`; Modify `bot/ui/setup_wizard.py`; Test `tests/services/test_schedule_settings.py` (new); existing wizard tests must pass unchanged.

**Interfaces:**
- Produces: `@dataclass(frozen=True) GridSettings(enabled: bool, interval_days: int, first_date: datetime.date | None, lookahead: int)`; `@dataclass(frozen=True) SchedulePlan(grid_changed: bool, moves: list[tuple[Rule, Rule]], conflicts: list[tuple[Rule, Rule]], new_events: int, refusal: str | None)`; `async load_grid(db, guild_id) -> GridSettings`; `async plan_schedule_change(ctx, guild_id, new: GridSettings) -> SchedulePlan` (stores nothing; `moves` are (old, re-anchored) per rule, `conflicts` are pairs from `setup_rules.conflict_pairs`; `refusal` when the grid origin is unknown, same texts as the wizard); `async apply_schedule_change(ctx, guild_id, new: GridSettings, drop_rule_ids: frozenset[int]) -> ActionResult` (removes the chosen rules, stores re-anchored rules with `db_rules.save_schedule`, writes the four config keys, then `replenish_events`; refuses with a message if conflicts remain).
- Consumes (move, do not copy): `_grid_origin`, `_reanchored_rules`, `_prepare_schedule`, `_store_schedule` logic from `bot/ui/setup_wizard.py`; the wizard keeps its draft handling and calls the service with values taken from the draft.

- [ ] **Step 1: Write failing tests** with the in-memory fakes the wizard tests use: unchanged grid → `grid_changed False`, no moves; interval 7→14 → rules re-anchored via `reanchor`; two rules landing on one event → one conflict pair; unknown origin → `refusal`; `apply_schedule_change` with `drop_rule_ids` removes that rule and stores the others re-anchored; with an unresolved conflict returns `ActionResult(False, …)` and stores nothing.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** by extracting; first run `uv run pytest tests/ui/test_setup_wizard.py tests/ui/test_setup_options.py tests/test_setup.py -q` to record the green baseline, then switch the wizard to the service functions.
- [ ] **Step 4: Run** the three wizard test files and the new tests → PASS, unchanged assertions.
- [ ] **Step 5: Commit** `refactor: move the schedule save logic into a shared service`.

### Task 8: Editable Schedule tile with confirmation step

**Files:** Modify `bot/web/schedule_page.py`, `bot/web/pages.py` (`render_schedule`, new `render_schedule_confirm`), `bot/web/app.py` (routes `POST /schedule/settings`, `POST /schedule/settings/confirm`), `bot/web/static/admin-forms.js` only if the date picker needs it; Test `tests/web/test_schedule_routes.py`, `tests/web/test_schedule_page_service.py`.

**Interfaces:**
- Produces: `SchedulePageService.parse_settings(raw: dict[str, str]) -> tuple[GridSettings | None, str | None]` (fields `enabled` (present = on), `interval`, `first_date`, `lookahead`; empty `first_date` → None; errors name the field and limits); `SchedulePageService.preview_change(new) -> SchedulePlan`; `SchedulePageService.confirm_change(new, drops: frozenset[int], digest: str) -> ActionResult` (recomputes the plan; refuses with `"The schedule changed in the meantime. Please review again."` when `digest` differs from the recomputed one, and when a conflict has no choice). `plan_digest(plan) -> str` is a stable hash of moves, conflicts and `new_events`.
- Routes: `POST /schedule/settings` → if `grid_changed` False: apply now and redirect `/schedule?done=settings`; else render the confirmation page (hidden fields: the four values, `digest`, csrf; radio group `keep_<pair index>` with values `a`/`b` per conflict; button "Resolve all: keep the earlier rule" is a `<button name="resolve_all" value="1">` handled server-side, plus Cancel link to `/schedule`). `POST /schedule/settings/confirm` → `confirm_change`; on success redirect to `/schedule/apply` when `has_pending()` (the existing review page for upcoming events) else `/schedule?done=settings`.

- [ ] **Step 1: Write failing tests**: tile contains a `role="switch"` toggle in the header row, number inputs `interval`, `lookahead`, `<input type="date" name="first_date">` with the stored value, Save in a right-aligned `.actions` row, and no "Change these with /setup" text; toggling only `enabled`/`lookahead` saves without confirmation; changing the interval shows the confirmation with the moved rules, new-event count and, for a conflicting fixture, both radio choices; confirm with a missing choice → refused; confirm with a stale `digest` → refused and nothing stored; `resolve_all` keeps the lower rule number; validation errors (interval 0, lookahead 0, huge lookahead, bad date) re-render the tile with the message and store nothing; CSRF and maintenance refusals; Defaults tile test (Task 9) separate.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** using Task 7's service (no copy of its logic); limits come from the wizard's value-step constants (import them, do not retype).
- [ ] **Step 4: Run** `uv run pytest tests/web -q` → PASS.
- [ ] **Step 5: Commit** `feat: edit the schedule on the admin page with a confirmation step`.

### Task 9: Defaults tile layout

**Files:** Modify `bot/web/pages.py` (`render_schedule` defaults card); Test `tests/web/test_schedule_routes.py`.

- [ ] **Step 1: Write failing test**: in the Defaults card the Save button is inside the same row element as the `location` input (`<div class="locrow">` containing the input and `Save defaults`), after the input.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** the flex row (button aligned with the input, not the helper text); the genre field stays above.
- [ ] **Step 4: Run** `uv run pytest tests/web -q` → PASS.
- [ ] **Step 5: Commit** `feat: Save defaults sits next to the location field`.

### Task 10: Docs, full verification, review

**Files:** Modify `CHANGELOG.md` (Unreleased → Added/Changed), `docs/user-guide.md`, `docs/developer-guide.md` if it lists the admin pages.

- [ ] **Step 1:** Add changelog and guide entries for all six changes.
- [ ] **Step 2:** Run `uv run ruff check bot tests` and `uv run pytest -q` (set `RAVEBOT_TEST_POSTGRES_URL` to run the pg tests with podman) → all pass.
- [ ] **Step 3:** Start `output/mock-admin/serve.py` (extend it to wire the new service methods if it fails) and check each changed page returns 200 and renders.
- [ ] **Step 4:** Dispatch a fresh reviewer on `git diff main..admin-page-changes`, fix findings, re-run Step 2.
- [ ] **Step 5: Commit** `docs: describe the admin page changes`; merge to main with `git merge --no-ff`.
