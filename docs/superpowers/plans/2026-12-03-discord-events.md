# Discord Scheduled Events Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When an admin turns on "Discord events", the bot creates and keeps current one Discord scheduled event per fully booked event, with the announcement text, the poster-approved banner, and an admin-page template editor and permission display.

**Architecture:** A new `DiscordEventService` is ticked by the existing announcement loop (no new loop). It keeps one row per bot event in a new Postgres table, builds the event fields with the announcement template code (new kind `discord_event`), and attaches a banner rendered from the poster's background only while the poster is approved. Setting, `/setup` step and web page follow the existing poster/announcement patterns.

**Tech Stack:** Python 3.13+, disnake 2.12.2, asyncpg, Alembic, Pillow, aiohttp (web admin), pytest.

**Spec:** `docs/superpowers/specs/2026-12-03-discord-events-design.md`

## Global Constraints

- Run tests with `.venv/bin/python -m pytest <path> -v`; Postgres-backed tests (`tests/pg`) need the project's test database as before (podman instead of docker).
- No em dashes anywhere in files (`tests/test_no_em_dash.py`). All texts in English.
- Discord limits: event name 100 characters, location 100, description 1000 (spec). Cover ratio 2.5:1.
- Config keys: `discord_events_enabled` (default off), `discord_event_template` (empty or absent means default).
- Event type is External (`entity_metadata.location`), start must be in the future at creation, end is the end of the last slot (`event_end`).
- The bot only edits or deletes Discord events it created (`creator_id == bot.user.id`).
- A Discord failure never breaks another flow: log once per cause through the admin log (`log_attention`), skip, go on.
- Commits: author `M4XXX <44500247+M4XXX@users.noreply.github.com>`, no co-author or AI attribution lines, check the staged diff for secrets before each commit, SSH remote.
- Prerequisite: `bot/web/app.py`, `bot/web/pages.py`, `tests/web/test_app.py`, `tests/test_security_guard.py` and `bot/web/static/icon.png` hold an unrelated uncommitted favicon change. It must be committed or stashed (the owner decides) before Task 9 touches those files; never include it in a Discord events commit.
- Branch: `discord-events` (spec already committed there).

## Review Focus

1. Event whose start has passed (or is running): never created; edits while running omit the start time (Discord refuses changing it). Test in Task 7 and 8.
2. Rendered description over 1000 characters, including one single very long line or a long DJ name: result is never over 1000 and never cut inside a line (except the one-line case, cut with "…"). Test in Task 2.
3. Discord event deleted by hand, or created by someone else: row becomes `gone`, not recreated, no exception, no second event. Test in Task 8.
4. Restart or error between claiming the row and the Discord call: a `claimed` row left from an earlier tick is stale and retried, never two events for one bot event within one process. Test in Task 7.
5. Feature off, bot lacking the permission, or maintenance: nothing is created or edited, one admin log entry per cause, no retry storm. Test in Task 7.

---

### Task 1: Table, repository, backup

**Files:**
- Create: `migrations/versions/0025_discord_events.py`, `bot/db/discord_events.py`, `tests/test_migration_0025.py`, `tests/db/test_discord_events.py`
- Modify: `bot/sync/botdata.py` (add `discord_events` to `BOTDATA_TABLES` and `_PRIMARY_KEYS` as `("event_id",)`), `tests/test_migration_chain.py` (head `0025`), the existing tests that list `BOTDATA_TABLES`

**Interfaces:**
- Produces (`bot/db/discord_events.py`):
  - `CLAIMED = "claimed"`, `CREATED = "created"`, `GONE = "gone"`
  - `@dataclass(frozen=True) class DiscordEventRow: event_id: str; discord_event_id: int | None; state: str; digest: str; poster_id: int | None`
  - `async def list_rows(pool) -> list[DiscordEventRow]`
  - `async def claim(pool, event_id: str) -> bool` (insert state `claimed`, `ON CONFLICT DO NOTHING`, True when inserted)
  - `async def set_created(pool, event_id: str, discord_event_id: int, digest: str, poster_id: int | None) -> None` (state `created`)
  - `async def set_edited(pool, event_id: str, digest: str, poster_id: int | None) -> None`
  - `async def set_state(pool, event_id: str, state: str) -> None`
  - `async def delete_row(pool, event_id: str) -> None`

- [ ] **Step 1: Write failing tests** in the style of `tests/db/test_fully_booked.py` and `tests/test_migration_0024.py`: `test_chain` asserts `("0025", "0024")`; `test_0025_upgrade` asserts the executed SQL creates `discord_events` with columns `event_id TEXT PRIMARY KEY, discord_event_id BIGINT, state TEXT NOT NULL DEFAULT 'claimed', digest TEXT NOT NULL DEFAULT '', poster_id INTEGER, created_at TIMESTAMPTZ NOT NULL DEFAULT now()`; `test_0025_downgrade` drops it; one test per repository function checking the SQL and arguments; `claim` returns True for `"INSERT 0 1"` and False for `"INSERT 0 0"`. In `tests/pg/test_botdata.py` add a round trip row for `discord_events`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_migration_0025.py tests/db/test_discord_events.py tests/test_migration_chain.py -v`. Expected: FAIL (missing module).
- [ ] **Step 3: Implement** the migration (revision `0025`, down `0024`), the repository and the `botdata` entries.
- [ ] **Step 4: Run** the same tests plus `tests/pg/test_botdata.py tests/pg/test_backup.py`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Add discord_events table and repository"`.

### Task 2: Template kind and description fitting

**Files:**
- Modify: `bot/services/announcement_template.py`
- Test: `tests/services/test_announcement_template.py`

**Interfaces:**
- Produces: `DISCORD_EVENT = "discord_event"`; `DISCORD_EVENT_LIMIT = 1000`; `PLACEHOLDERS[DISCORD_EVENT] == _COMMON` (no live placeholders); `DEFAULT_TEMPLATES[DISCORD_EVENT] == DEFAULT_TEMPLATES[GENERAL]`; `def fit_description(text: str, limit: int = DISCORD_EVENT_LIMIT) -> str`.
- `check_template(template, DISCORD_EVENT, event)` returns the existing problems (2000 raw limit unchanged) plus a warning when the filled preview is longer than `DISCORD_EVENT_LIMIT` ("will be shortened").

- [ ] **Step 1: Write failing tests:** `fit_description` returns short text unchanged; 40 lineup lines of 60 characters come back at most 1000 characters, cut at a line boundary, last line `…`, earlier lines intact; one single line of 3000 characters comes back exactly 1000 characters ending in `…`; text of exactly 1000 is unchanged. `check_template` on a long lineup for `DISCORD_EVENT` has the warning and `ok` is True; `render(DEFAULT_TEMPLATES[DISCORD_EVENT], event, DISCORD_EVENT, now)` equals the general rendering and shows the open-slot line for a free slot; `{now_playing}` stays as typed for this kind.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/services/test_announcement_template.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** Then grep every user of `DEFAULT_TEMPLATES` and `PLACEHOLDERS` (`bot/services/announcement_settings.py`, `bot/web/*`, cog) and make sure none starts to offer the new kind (they iterate explicit `[GENERAL, START]` lists; add a test asserting `ANN_KINDS` and the cog `KINDS` do not contain it).
- [ ] **Step 4: Run** that test file plus `tests/services/test_announcement_settings.py tests/web -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Add the discord_event template kind"`.

### Task 3: Settings service and permission check

**Files:**
- Create: `bot/services/discord_event_settings.py`, `tests/services/test_discord_event_settings.py`

**Interfaces:**
- Consumes: Task 2 names; `bot.db.config.get_value/set_value/delete_value`.
- Produces:
  - `ENABLED_KEY = "discord_events_enabled"`, `TEMPLATE_KEY = "discord_event_template"`
  - `@dataclass(frozen=True) class DiscordEventSettings: enabled: bool; template: str`
  - `async def load(db, guild_id: int) -> DiscordEventSettings` (absent flag false; empty template gives the default)
  - `async def set_enabled(db, guild_id: int, on: bool) -> None`
  - `async def save_template(db, guild_id: int, text: str, event: EventInfo | None = None) -> TemplateCheck` (mirror `announcement_settings.save_template`: invalid not stored; empty text deletes the key)
  - `def can_manage_events(guild) -> bool` (True when `guild.me.guild_permissions.manage_events or .create_events`; False when `guild` or `me` is None)

- [ ] **Step 1: Write failing tests** with a fake db (pattern of `tests/services/test_announcement_settings.py`): defaults, round trip, invalid template (unknown placeholder or over 2000 characters) not stored, empty text resets, `can_manage_events` for create only, manage only, neither, and no guild.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/services/test_discord_event_settings.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same file. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Add Discord event settings and permission check"`.

### Task 4: Cover renderer

**Files:**
- Create: `bot/poster/cover.py`, `tests/poster/test_cover.py`

**Interfaces:**
- Consumes: `bot.poster.render` helpers `_background`-style fill, `_Text`; `bot.poster.fonts.FontLibrary`, `DEFAULT_FONT`.
- Produces: `COVER_SIZE = (1600, 640)`; `def render_cover(background: bytes | None, title: str, genre: str, location: str, fonts: FontLibrary) -> bytes` (JPEG bytes).

- [ ] **Step 1: Write failing tests:** output opens as JPEG of exactly `COVER_SIZE`; works with `background=None` (fallback colour as in the poster renderer); empty genre and location draw only the title; a 300-character title and a CJK title do not raise and still return `COVER_SIZE`; a portrait 1080x1920 background (the stored poster copy format) is filled and centre-cropped, not stretched (sample a pixel colour from a two-colour test image).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/poster/test_cover.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** with text on a darkened background: title large and bold, one second line `genre · location` smaller (drop empty parts like `fill_placeholders` does), text shrunk to fit with the existing fitting code; reuse, do not copy, the poster renderer helpers (make a helper public if needed).
- [ ] **Step 4: Run** the new tests and `tests/poster -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Add the Discord event cover renderer"`.

### Task 5: Cover from a poster version

**Files:**
- Modify: `bot/services/posters.py`
- Test: `tests/services/test_posters_cover.py` (use the fixtures of the existing PosterService tests)

**Interfaces:**
- Consumes: `render_cover`, `db_posters.get_background_copy(pool, poster_id) -> bytes | None`, `PosterService._inputs`.
- Produces: `async def cover_for(self, poster_id: int, event: EventInfo) -> bytes | None` (None when the background copy is gone; renders in `asyncio.to_thread`; title is `event.event_id`, genre and location from the event, empty strings when absent).

- [ ] **Step 1: Write failing tests:** returns JPEG bytes of `COVER_SIZE` for a poster with a stored background copy; None when the copy is missing; event without genre/location does not raise.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/services/test_posters_cover.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** that file and `tests/services -k poster -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Render the Discord event cover from the poster background"`.

### Task 6: Event fields (pure)

**Files:**
- Create: `bot/services/discord_events.py` (first part), `tests/services/test_discord_events_fields.py`

**Interfaces:**
- Consumes: Task 2 `fit_description`, `render`, `event_end`.
- Produces:
  - `NAME_LIMIT = 100`, `LOCATION_LIMIT = 100`, `NO_LOCATION = "To be announced"`
  - `@dataclass(frozen=True) class EventFields: name: str; start: datetime.datetime; end: datetime.datetime; location: str; description: str`
  - `def build_fields(event: EventInfo, template: str, now: datetime.datetime) -> EventFields`
  - `def fields_digest(fields: EventFields, poster_id: int | None) -> str` (reuse `bot.services.announcements.digest`)

- [ ] **Step 1: Write failing tests:** name is `event.event_id`, a 150-character name becomes 99 characters plus `…`; empty or None location gives `NO_LOCATION`; 150-character location is cut to 100 with `…`; `start == event.slot_start(0)`, `end == event_end(event)`; description equals `fit_description(render(...))`; digest changes when any field or `poster_id` changes and is stable otherwise.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/services/test_discord_events_fields.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same file. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Add Discord event field building"`.

### Task 7: Service: gating and creation

**Files:**
- Modify: `bot/services/discord_events.py`
- Test: `tests/services/test_discord_events.py` (fake bot, guild, pool in the style of `tests/services/test_announcements.py`)

**Interfaces:**
- Consumes: Tasks 1, 3, 6; `activation.is_active`, `home_guild_id`, `db_events.list_events`, `is_fully_booked`.
- Produces: `class DiscordEventService` with `__init__(self, bot, db, log_service, posters=None, ctx=None)` and `async def tick(self, now: datetime.datetime | None = None) -> None` (never raises; serialised by an `asyncio.Lock`).
- Creation call: `guild.create_scheduled_event(name=..., scheduled_start_time=..., scheduled_end_time=..., entity_type=GuildScheduledEventEntityType.external, entity_metadata=GuildScheduledEventMetadata(location=...), privacy_level=GuildScheduledEventPrivacyLevel.guild_only, description=...)`.

- [ ] **Step 1: Write failing tests:**
  - setting off: no row read, no API call, no log entry;
  - active guild, setting on, lacking `can_manage_events`: no API call, exactly one `log_attention` across two ticks;
  - upcoming fully booked event without row: one create call with the fields of Task 6, then the row is `created` with the returned id and digest; a second tick creates nothing;
  - not fully booked: nothing created;
  - start in the past: nothing created (Review Focus 1);
  - `ctx.maintenance` true: nothing happens;
  - leftover `claimed` row from an earlier tick: row deleted and creation retried once (Review Focus 4);
  - create raises `disnake.Forbidden` or `HTTPException`: row removed so a later tick retries, one log entry per cause.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/services/test_discord_events.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `tick`: read settings; return when off, inactive or guild missing; check permission; list rows and events; handle stale claims; for each fully booked upcoming event with no row call `claim` then create then `set_created`. The cover is added in Task 8.
- [ ] **Step 4: Run** the same file. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Create Discord events for fully booked events"`.

### Task 8: Service: update, delete, cover

**Files:**
- Modify: `bot/services/discord_events.py`
- Test: `tests/services/test_discord_events.py`

**Interfaces:**
- Consumes: Task 5 `PosterService.cover_for`, `PosterService.state_for`; `bot.poster.rules.picture_for_new`, `picture_for_edit`.
- Produces (private): `_cover_choice(event, row) -> tuple[int | None, bytes | None]` returning the poster version wanted now and its image.

- [ ] **Step 1: Write failing tests:**
  - lineup change (slot opens): one `edit` with the open-slot line in the description, row digest updated; unchanged digest means no API call;
  - event running: edit sent without `scheduled_start_time`; event ended: no call at all;
  - canceled or deleted bot event: Discord event deleted, row removed; delete of an already missing event does not raise;
  - `NotFound` on edit, or `creator_id != bot.user.id`: row set to `gone`, never recreated on later ticks, no delete of a foreign event (Review Focus 3);
  - cover: not attached while the poster is unapproved or stale; attached at creation and on edit once approved (`image=` bytes, `poster_id` stored); a new unapproved version removes it (`image=None`); poster feature off keeps an approved cover and removes an unapproved one but never adds; `cover_for` returning None leaves the event without a cover and does not fail the edit;
  - setting turned off after creation: no edits or deletes (spec: switch gates everything).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/services/test_discord_events.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the follow-up pass over rows in `tick`, and use `_cover_choice` in creation as well. Cover rules mirror `AnnouncementService._picture_for_post` and `_checked_file` (re-check state right before attaching).
- [ ] **Step 4: Run** the same file. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Update, cover and delete Discord events"`.

### Task 9: Wiring into the announcement loop

**Files:**
- Modify: `bot/context.py` (field `discord_event_service: "Any | None" = None`), `bot/main.py` (create it next to `AnnouncementService` with `posters=ctx.poster_service`), `bot/cogs/announcements_cog.py` (`_announce_cycle` also awaits `self.ctx.discord_event_service.tick()` when set)
- Test: `tests/cogs` announcements cog test, `tests/test_main.py`

- [ ] **Step 1: Write failing tests:** the cycle ticks both services; with maintenance neither is ticked; a failing Discord events tick does not stop the announcement tick (the service never raises, assert order and independence); `main` builds `ctx.discord_event_service`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/cogs tests/test_main.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same tests plus `tests/test_context.py`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Tick the Discord event service from the announcement loop"`.

### Task 10: `/setup` step

**Files:**
- Modify: `bot/ui/setup_wizard.py`, `bot/ui/texts.py`
- Test: `tests/ui` setup wizard tests (existing files for the posters step show the pattern)

**Interfaces:**
- Produces: step key `"discord_events"` inserted after `"booking_rules"` and before `"summary"`; draft key `DISCORD_EVENTS_KEY = discord_event_settings.ENABLED_KEY` (bool); button id `ID_DEVENTS_TOGGLE = "setup:devents_toggle"`; `STEPS_V8_MARKER = "steps_v8"`; texts `setup_discord_events_step(step, total, enabled, permission_ok) -> str` and a summary line.

- [ ] **Step 1: Write failing tests:** `STEPS[-2] == "discord_events"`; a draft saved at the old summary index (20) without `STEPS_V8_MARKER` moves to the new summary index and gets the marker, a draft earlier in the wizard is unchanged; old drafts start with the stored switch; the step view has toggle, back and next, shows the permission state and a hint how to grant it when missing; toggling flips the draft value; the summary lists the setting; `_write_all` stores `"true"`/`"false"`; a re-run starts from the stored value.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/ui -k "setup" -v`. Expected: FAIL.
- [ ] **Step 3: Implement** by mirroring every place `POSTER_ON_KEY` is used in `setup_wizard.py` (state loading in `load_draft` and the stored-draft loader, `_render_*` step function and its dispatch in `render_step`, button table and handler, step button lists, summary lines, `_write_all`), without a channel. The permission state comes from `can_manage_events(guild)`.
- [ ] **Step 4: Run** `tests/ui` and `tests/cogs -k setup`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Add the Discord events step to /setup"`.

### Task 11: Web admin page, permission line, tile

**Files:**
- Create: `bot/web/discord_events_page.py`, `tests/web/test_discord_events_page.py`
- Modify: `bot/web/service.py`, `bot/web/app.py` (routes, `TEMPLATE_PATHS`, `_DONE` texts), `bot/web/overview.py`, `bot/web/pages.py` (make `_ann_check_panel` take `limit: int = MAX_LENGTH`; show "will be shortened" wording for the Discord events limit), `docs/user-guide.md`, `CHANGELOG.md`

**Interfaces:**
- Produces:
  - routes `GET /discord-events`, `POST /discord-events/settings` (field `enabled`), `POST /discord-events/template/check`, `POST /discord-events/template/save` (the two template paths added to `TEMPLATE_PATHS` for the large body limit; all POSTs behind the existing session and CSRF checks and the maintenance refusal)
  - `WebService.discord_events() -> DiscordEventsPageData | None` with `settings`, `permission_ok: bool`, `event: EventInfo | None`; `save_discord_events_enabled(raw: dict[str, str]) -> ActionResult`; `check_discord_event_template(text) -> TemplateCheck`; `save_discord_event_template(text) -> ActionResult`
  - `render_discord_events(data, csrf, message=None, draft=None, checked=None) -> str` in the new module, a switch card (state, permission line, hint), then a template card like `_ann_template_card` (editor, placeholder list, check and preview with "x / 1000", save, reset)
  - overview: a permission line `Permission("Create Events", "Discord events", ok, ())` always listed, and a tile `Tile("Discord events", "/discord-events", "On"/"Off", dot)`

- [ ] **Step 1: Write failing tests:** page renders for an authenticated admin with state, permission mark (granted and missing) and the template editor; check shows a preview and the over-1000 warning; save stores a valid template, refuses an invalid one without storing, empty text resets to default; enabling and disabling persist; POSTs without CSRF or in maintenance are refused; a large template (6000 characters) is accepted by the body limit; overview lists the permission line and the tile; `tests/test_security_guard.py` still passes with the new routes.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/web tests/test_security_guard.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement,** mirroring the announcement page and service methods (`check_template`, `save_template`, `_ann_template_card`), and document the feature in `docs/user-guide.md` and `CHANGELOG.md` (Unreleased).
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` for the whole suite plus `.venv/bin/ruff check .` and `.venv/bin/pyright`. Expected: all pass, no lint or type errors.
- [ ] **Step 5: Commit** `git commit -m "Add the Discord events admin page"`.

## Self-review notes

- Spec coverage: setting and `/setup` step (Tasks 3, 10, 11), creation at fully booked and no earlier (7), fields and limits (2, 6), description template and editor (2, 3, 11), cover from approved poster (4, 5, 8), open-slot marking and updates (8), delete and gone handling (8), permission display (3, 10, 11), backup (1), no new loop (9).
- Names used across tasks: `DISCORD_EVENT`, `fit_description`, `can_manage_events`, `build_fields`, `fields_digest`, `cover_for`, `render_cover`, `DiscordEventRow`, `discord_event_service` are defined once in the task that produces them.
