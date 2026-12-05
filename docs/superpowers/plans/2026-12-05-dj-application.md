# DJ application button Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Members apply for the DJ role with an **Apply as DJ** button; admins review in the DJ management channel (or review is switched off and the button grants the role at once); the role triggers the existing onboarding.

**Architecture:** One table `dj_applications` (one row per application, a partial unique index allows one open or declined row per member) plus three guild config keys. A `DjApplicationService` (`bot/services/dj_applications.py`) holds all rules and is called by three persistent views (`bot/ui/dj_apply.py`), the admin page and the setup wizard. Everything admin-gated goes through `require_right` and two new button rights.

**Tech Stack:** Python, disnake, aiohttp (string-built HTML), asyncpg, alembic, pytest (pg tests for SQL).

**Spec:** `docs/superpowers/specs/2026-12-05-dj-application-design.md` (the authority; "Decided by the owner" and "Calls made by the author" count).

## Global Constraints

- English only in code, texts, docs; no em dash anywhere (`tests/test_no_em_dash.py`).
- Commits authored `M4XXX <44500247+M4XXX@users.noreply.github.com>`, no AI attribution or co-author lines. One commit per task, tests with the code.
- Run before every commit: `uv run ruff check .`, `uv run pyright bot`, the task's tests; before the final task also the full `uv run pytest -q`. The pg tests need a podman Postgres whose database name ends in `_test` (`RAVEBOT_TEST_POSTGRES_URL=postgresql://postgres:test@127.0.0.1:54329/ravebot_test uv run pytest -m pg -q`).
- Admin rights standing rule (project `CLAUDE.md`): every new command, button and view is checked against `bot/services/admin_rights.py`; `tests/test_admin_rights_coverage.py` and `tests/test_security_guard.py` must pass. Every admin-gated view uses `require_right` from `bot/ui/gates.py` and is listed in `BUTTON_RIGHTS`; public views go in `USER_VIEWS` of `tests/test_security_guard.py`.
- Persistent views have fixed `custom_id`s and are registered in `bot/main.py` with `bot.add_view`. Respect maintenance mode (`refuse_in_maintenance`) and the idle bot (`activation.bot_is_active`) like the other cogs. The feature works on the home guild only (`bot/guild.py`, `is_home`), like onboarding.
- Config keys (config table, `bot/db/config.py`): `dj_apply_enabled` ("true"/"false", default false), `dj_apply_channel` (channel id), `dj_apply_review` ("true"/"false", default true), `dj_apply_message` ("channel_id:message_id" of the Apply message). The DJ role is `bot.services.roles.get_dj_role`; the review channel is the DJ management channel (`MANAGEMENT_CHANNEL_KEY` from `bot/services/management_lineup.py`).
- Rulings in this plan: the first Accept or Decline decides (an Accept with no Decline is the poster rule's "one accept and no block"; there is no vote table, no later Decline revokes a granted role). The applicant cannot decide their own application. Rights: `button:dj-application-review` (Accept, Decline) and `button:dj-application-clear` (Clear decline), group "DJs"; no new slash commands; setup is covered by the existing `setup` right.

## Review Focus

- A member presses Apply many times at once or after a restart: exactly one open row and one review message (the unique index decides, the loser of the race replies "still in review").
- The role cannot be given (missing permission, role above the bot, member left): review stays open with a visible reason, admin log entry, no crash, applicant row consistent.
- Review switched off, feature turned off, or the DJ role or management channel removed while applications are open or the Apply message exists.
- An admin presses a stale review button (already decided, applicant left, feature reconfigured) or a crafted custom id without the right.
- A restart or a deleted Apply message or review message: the Apply message is recreated, a review without its message does not crash and can be re-posted.

---

### Task 1: Storage, settings, rights registry

**Files:**
- Create: `migrations/versions/0030_dj_applications.py`, `bot/db/dj_applications.py`, `bot/services/dj_apply_settings.py`
- Modify: `bot/services/admin_rights.py`, `tests/test_migration_chain.py` (head "0030"), the backup export/restore table list (find it with `grep -rn "admin_rights" bot/backup tests/backup` and add `dj_applications` wherever `admin_rights` is listed, in foreign-key-safe order; the table has no foreign keys)
- Test: `tests/db/test_dj_applications.py`, `tests/pg/test_dj_applications.py`, `tests/services/test_dj_apply_settings.py`, `tests/test_migration_0030.py`, existing coverage tests

**Interfaces:**
- Produces `bot/db/dj_applications.py`:
  - `@dataclass(frozen=True) class Application: id: int; guild_id: int; user_id: int; status: str; review_channel_id: int | None; review_message_id: int | None; decided_by: int | None; created_at: datetime.datetime` with `status` one of `"open"`, `"approved"`, `"declined"`, `"closed"` (closed = cleared decline, left the server, already a DJ, or role handed out by hand).
  - `async def open_application(db, guild_id, user_id) -> tuple[Application, bool]` (bool = created now; on a unique violation returns the existing open or declined row and False).
  - `async def get(db, application_id) -> Application | None`, `async def by_message(db, message_id) -> Application | None`, `async def active_for(db, guild_id, user_id) -> Application | None` (the open or declined row).
  - `async def set_review_message(db, application_id, channel_id, message_id) -> None`.
  - `async def decide(db, application_id, status, admin_id) -> bool` (only from `open`; returns False when it was no longer open) and `async def close(db, application_id, from_status) -> bool` (conditional update from `open` or `declined`).
  - `async def list_declined(db, guild_id) -> list[Application]`, `async def count_open(db, guild_id) -> int`, `async def list_open(db, guild_id) -> list[Application]`.
- Produces `bot/services/dj_apply_settings.py`: `@dataclass(frozen=True) class DjApplySettings: enabled: bool; channel_id: int | None; review: bool; message: tuple[int, int] | None`; `async def load(db, guild_id) -> DjApplySettings`; `set_enabled(db, guild_id, on)`, `set_channel(db, guild_id, channel_id | None)`, `set_review(db, guild_id, on)`, `set_message(db, guild_id, channel_id, message_id)`, `clear_message(db, guild_id)`; constants `ENABLED_KEY`, `CHANNEL_KEY`, `REVIEW_KEY`, `MESSAGE_KEY`; `REVIEW_RIGHT = "button:dj-application-review"`, `CLEAR_RIGHT = "button:dj-application-clear"`.
- Registry: add two `_b(...)` rights to `bot/services/admin_rights.py` in group `_DJS`: `button:dj-application-review` ("Review DJ applications: accept, decline") and `button:dj-application-clear` ("Clear a declined DJ application"). `BUTTON_RIGHTS` gets `"bot.ui.dj_apply.ApplicationReviewView": REVIEW_RIGHT` and `"bot.ui.dj_apply.ClearDeclineView": CLEAR_RIGHT` in Task 3 (the coverage test `test_every_button_right_is_used` fails until then, so add both rights and both view entries together in Task 3; in this task add only the settings constants). No migration of right defaults: a missing value is off, shown as "new".

- [ ] **Step 1: Write failing tests.** `test_migration_0030`: after upgrade the table exists, head is "0030", the partial unique index rejects a second row with status `open` or `declined` for the same (guild_id, user_id) but allows a second `closed` and a new `open` after a `closed`. `tests/pg/test_dj_applications.py` (real SQL): `open_application` twice returns the same id and `created` False the second time; two concurrent `open_application` calls create one row; `decide` from `open` returns True once and False the second time; `close` from `declined` frees the member to apply again; `list_declined`/`count_open` match. `test_dj_apply_settings`: defaults (disabled, no channel, review True, no message), set/clear round trips, an unparsable channel value loads as None. Backup tests: the new table is exported and restored like the others (use the existing tests' pattern).
- [ ] **Step 2: Run them, see them fail.**
- [ ] **Step 3: Implement** the migration (`dj_applications`: `id BIGSERIAL PK`, `guild_id BIGINT NOT NULL`, `user_id BIGINT NOT NULL`, `status TEXT NOT NULL CHECK (status IN ('open','approved','declined','closed'))`, `review_channel_id BIGINT`, `review_message_id BIGINT`, `decided_by BIGINT`, `created_at`/`updated_at TIMESTAMPTZ DEFAULT now()`; unique index on `(guild_id, user_id) WHERE status IN ('open','declined')`; index on `review_message_id`), the repository (`INSERT ... ON CONFLICT DO NOTHING RETURNING`, falling back to a select, like `claim_post` in `bot/db/announcements.py`), the settings module (pattern: `bot/services/poster_settings.py`), and the backup list.
- [ ] **Step 4: Run the tests, ruff, pyright (the pg tests too).**
- [ ] **Step 5: Commit** `feat: DJ application storage and settings`.

---

### Task 2: DjApplicationService

**Files:**
- Create: `bot/services/dj_applications.py`
- Modify: `bot/ui/texts.py` (all new texts, English), `bot/log.py` (one method), `bot/context.py` (`dj_application_service: "Any | None" = None`)
- Test: `tests/services/test_dj_applications.py`

**Interfaces:**
- Consumes: Task 1 repository and settings; `roles.get_dj_role`; `ctx.can(user_id, key)`, `ctx.is_admin`; `texts.RIGHT_DENIED`, `texts.MAINTENANCE`; `ctx.log_service`.
- Produces `class DjApplicationService` with `__init__(self, ctx, bot, review_view, apply_view)` and these methods, all returning the private reply text (`str`), never raising:
  - `async def apply(self, member: disnake.Member) -> str` following spec behaviour 3 in the exact order: feature off or required setting missing, then already holds the DJ role (also closes a stale open row as `closed`), then declined, then open application, then review off (grant role, admin log entry through the new `ctx.log_service.log_notice("DJ application", "<mention> became a DJ through the Apply button")`; keep the title/text in texts), then review on (open row, reply "in review", post the review message into the management channel with `review_view`, store its ids with `set_review_message`; a failed post leaves the row open and `reconcile` retries it).
  - `async def decide(self, message_id: int, admin_id: int, accept: bool) -> str`: right `REVIEW_RIGHT` via `ctx.can`, refuse when `admin_id == application.user_id`, maintenance, application must be `open` (else a short "already decided" text); accept grants the role and sets `approved` only when the grant worked (on failure edit the review message with the reason, keep `open`, log with `log_attention`); decline sets `declined`. Edit the review message to show the result and who decided and swap the view (`ClearDeclineView` for a decline, no view for an approval).
  - `async def clear(self, message_id: int, admin_id: int) -> str` and `async def clear_by_id(self, application_id: int, admin_id: int) -> str`: right `CLEAR_RIGHT`, only from `declined`, sets `closed`, edits the review message to "decline cleared by X" without buttons.
  - `async def sync_apply_message(self) -> None`: makes the Apply message match the settings: when enabled and channel set and DJ role set (and management channel set when review is on) there is exactly one message with `apply_view` in the channel, recreated if gone, moved (old deleted best effort) when the channel changed; otherwise the old message is deleted best effort and the stored ids cleared. Never raises.
  - `async def reconcile(self) -> None`: posts review messages for open rows that have none (restart, failed post); closes open or declined rows whose member left (`guild.get_member` is None after the member cache is ready) as `closed`. Called from `on_ready` and after settings change.
  - `async def member_left(self, member) -> None`: closes the member's open row (not a declined row, spec call 9) and edits its review message to "applicant left".
- Texts to add (wording is the builder's): apply replies (in review, already DJ, not available, declined-cannot-apply, role given instantly), review message content and result lines, "you cannot decide your own application", "already decided", role-failure reason, apology on errors.

- [ ] **Step 1: Write failing tests** (fakes for db via the existing patterns in `tests/services/test_posters.py`, a stub guild/member with `add_roles`): `apply` order and replies for each of the five cases; a member with the role and a stale open row closes it; double `apply` posts one review message; review off grants the role and logs once; `decide`: accept grants role and approves, decline blocks and a later `apply` gets the declined reply, own application refused, blocked admin gets `RIGHT_DENIED`, a second decision gets "already decided", `Forbidden` on `add_roles` keeps `open` and logs attention; `clear` frees the member; `member_left` closes only open; `sync_apply_message` creates, recreates when gone, moves on channel change, removes when disabled or role missing; `reconcile` re-posts a missing review and is idempotent.
- [ ] **Step 2: Run them, see them fail.**
- [ ] **Step 3: Implement** the service. Review message: plain content with the applicant mention and name plus an embed-free layout like the other review text; pass `allowed_mentions=disnake.AllowedMentions.none()` so nobody is pinged. Role grant: `member.add_roles(role, reason="DJ application accepted by <admin>")`, catching `disnake.Forbidden`/`HTTPException`. Use `bot.services.activation.bot_is_active` (idle: `apply` answers with the existing idle text if one exists in `texts`, else a new one).
- [ ] **Step 4: Run tests, ruff, pyright.**
- [ ] **Step 5: Commit** `feat: DJ application service`.

---

### Task 3: Views, rights wiring and startup

**Files:**
- Create: `bot/ui/dj_apply.py`
- Modify: `bot/services/admin_rights.py` (two rights, see Task 1), `bot/main.py`, `tests/test_security_guard.py` (`USER_VIEWS` gets `"bot.ui.dj_apply": {"ApplyView"}`), `tests/test_admin_rights_coverage.py` only if a new classification table needs the new views
- Test: `tests/ui/test_dj_apply.py`, `tests/ui/test_button_rights.py` (add the two review views to its click tests), the existing coverage and guard tests

**Interfaces:**
- Produces in `bot/ui/dj_apply.py`:
  - `class ApplyView(GatedView)` with one button label "Apply as DJ", style success, `custom_id="djapply:apply"`; the callback checks maintenance (`refuse_in_maintenance`), defers ephemerally, calls `ctx.dj_application_service.apply(inter.author)` (a `Member`; if `inter.author` is not a member reply with the not-available text), sends the text.
  - `class ApplicationReviewView(GatedView)`: buttons "Accept" (success, `djapply:accept`) and "Decline" (danger, `djapply:decline`); each runs `require_right(self.ctx, inter, REVIEW_RIGHT, non_admin_text=...)`, then `service.decide(inter.message.id, inter.author.id, accept)`.
  - `class ClearDeclineView(GatedView)`: button "Clear decline" (secondary, `djapply:clear`); `require_right(..., CLEAR_RIGHT, ...)`, then `service.clear(inter.message.id, inter.author.id)`.
  - All three take `ctx` and use `timeout=None`; a missing service replies with the not-available text. Copy the structure of `bot/ui/poster_review.py::PosterReviewView._run`.
- `bot/main.py`: construct the three views, `bot.add_view` each, create `ctx.dj_application_service = DjApplicationService(ctx, bot, review_view, apply_view)` next to the poster wiring; in the existing `on_ready` path call `await service.sync_apply_message()` and `await service.reconcile()` (never raising), and register `on_member_remove` calling `service.member_left`. The service's three buttons on the clear view are registered once; the review message of a declined application is edited to carry `ClearDeclineView`.
- Rights: `Right` entries as in Task 1 and the two `BUTTON_RIGHTS` entries are added here, so the coverage test and the registry stay consistent in one commit.

- [ ] **Step 1: Write failing tests**: each review view refuses a non-admin with the existing non-admin text and an admin without the right with `RIGHT_DENIED` and calls the service only when allowed (follow `tests/ui/test_button_rights.py`); `ApplyView` works for a non-admin and defers; the `custom_id`s are the ones above and unique across the bot; the guard and coverage tests pass with the new classes and rights (`test_every_view_and_modal_is_classified`, `test_every_button_right_is_used`, the rights page lists both new rights as "new").
- [ ] **Step 2: Run them, see them fail.**
- [ ] **Step 3: Implement** the views, the registry entries, `main.py` wiring.
- [ ] **Step 4: Run `uv run pytest tests/ui tests/services tests/test_admin_rights_coverage.py tests/test_security_guard.py -q`, ruff, pyright.**
- [ ] **Step 5: Commit** `feat: DJ application buttons and wiring`.

---

### Task 4: Admin page tile and page

**Files:**
- Create: `bot/web/dj_applications_page.py`
- Modify: `bot/web/overview.py` (tile and status line, `OverviewFacts`/`build_tiles` like `Tile("Poster", "/poster", ...)`), `bot/web/service.py` (page data and actions), `bot/web/app.py` (routes and the CSRF/maintenance wiring as for `/discord-events`), `tests/test_security_guard.py` (the new routes in its route list)
- Test: `tests/web/test_dj_applications_page.py`, `tests/web/test_overview.py` additions

**Interfaces:**
- Consumes: Task 1 settings and repository, Task 2 service (`ctx.dj_application_service`).
- Produces `bot/web/dj_applications_page.py`: `render_dj_applications(data: DjApplicationsPageData, csrf: str, message: ActionResult | None = None) -> str` with one card: the on/off `toggle` for the feature, an application channel id input (validated like the announcement channel input in `bot/web/service.py`, find it with `grep -n "channel" bot/web/service.py`), the **Require admin review** `toggle`, the missing-setting lines (DJ role, management channel, bot permissions in the application channel: View Channel, Send Messages), a count of open applications, then a **Declined applicants** list (name from the guild member cache else the id, decided by, date) with one **Clear** button per row.
- `bot/web/service.py`: `DjApplicationsPageData` dataclass (settings, open count, declined list with display names, missing list), `AdminPageService.dj_applications()`, `save_dj_applications(raw) -> ActionResult` (turning on is refused with a message while a required setting is missing, spec behaviour 1; saving calls `service.sync_apply_message()` and `reconcile()`), `clear_dj_decline(application_id) -> ActionResult` (calls `clear_by_id` with a sentinel owner id; owners are not restricted: pass the page owner as an owner through `ctx.can` semantics by adding `async def clear_from_page(application_id)` in the service that skips the right check and logs with the admin log, since the page is owner-only).
- Routes (all behind login and CSRF like the others): `GET /dj-applications`, `POST /dj-applications/settings`, `POST /dj-applications/clear`. Maintenance refusals as in `post_discord_events_settings`.
- Landing tile: `Tile("DJ applications", "/dj-applications", status_text, dot)` with status "on, review required", "on, instant", or "off", and `N open` in the status when N > 0.

- [ ] **Step 1: Write failing tests**: page renders switch states, the missing-setting lines, open count and declined rows with Clear forms (each form has the csrf field and the id); posting settings turns the feature on only when required settings exist (refusal text otherwise) and calls the service sync; the review switch round trips; clear calls `clear_from_page` and shows the result; routes need login and CSRF (guard test list); maintenance gives 503; escaping of names (`<script>` in a display name); the landing page shows the tile.
- [ ] **Step 2: Run them, see them fail.**
- [ ] **Step 3: Implement** page, service methods, routes, tile; the declined list shows the member name via the guild cache with a fallback.
- [ ] **Step 4: Run `uv run pytest tests/web tests/test_security_guard.py -q`, ruff, pyright.**
- [ ] **Step 5: Commit** `feat: DJ applications on the admin page`.

---

### Task 5: Setup wizard step

**Files:**
- Modify: `bot/ui/setup_wizard.py` (step `dj_applications` between `discord_events` and `summary`; draft marker `STEPS_V9_MARKER` and migration of saved drafts exactly like `STEPS_V8_MARKER`), `bot/ui/texts.py`, `bot/ui/setup_options.py` if the layout table lives there
- Test: `tests/ui/test_setup_wizard*.py` (find the existing tests with `grep -rln discord_events tests/ui`)

**Interfaces:**
- Consumes: Task 1 settings keys.
- Produces: the step shows a toggle for the feature, a channel select (like the poster channel select, `ID_POSTER_CHANNEL`) and a **Require admin review** toggle; data keys `dj_apply_enabled`, `dj_apply_channel`, `dj_apply_review`; summary line; values stored by `_write_all`; `prefilled_data` and `_stored_poster_data`-style loader for the three keys; after saving or activating, the wizard calls `ctx.dj_application_service.sync_apply_message()` and `reconcile()` (best effort, in `_run_effects`).
- Follow every place `discord_events` / `DISCORD_EVENTS_KEY` / `ID_DEVENTS_TOGGLE` appears in `bot/ui/setup_wizard.py` (grep list: STEPS, `_layout`, `summary_lines`, `migrate_legacy_draft`, `load_draft`, `render_step`, the view's component registration, `prefilled_data`, `_write_all`) and the posters step for the channel select. Turning the feature on in the wizard follows the same "required setting missing" refusal as the admin page, shown as a warning line on the step instead of a hard block (the wizard sets values when saved; document the final check in the step text).

- [ ] **Step 1: Write failing tests**: step order and `total_steps`; a draft saved at the old summary step moves to the new summary step through the marker (like the V8 test); toggles flip draft data; the summary line; save writes the three keys and triggers the sync; the step layout contains the new component ids and `registered_views` still covers them (custom id uniqueness test if one exists).
- [ ] **Step 2: Run them, see them fail.**
- [ ] **Step 3: Implement** the step.
- [ ] **Step 4: Run `uv run pytest tests/ui -q`, ruff, pyright.**
- [ ] **Step 5: Commit** `feat: DJ applications step in the setup wizard`.

---

### Task 6: Docs, changelog, full validation

**Files:**
- Modify: `docs/user-guide.md`, `docs/developer-guide.md` (service, tables, views, rights, the new keys, the Apply message lifecycle), `CHANGELOG.md` (Unreleased, Added, short), `README.md` (feature table row, admin page tile list)

- [ ] **Step 1: Write the docs**: user guide section "DJ applications" (setup step, tile, Apply message, review, decline is silent and final until cleared, Clear decline on the message and the admin page, review off grants at once and logs it, nobody decides their own application, rights `button:dj-application-review` and `button:dj-application-clear` start off for admins until switched on, requires the DJ role and the DJ management channel). Developer guide: table `dj_applications` (migration 0030) and statuses, keys, service methods, custom ids, how it relates to onboarding (`on_member_update`), the rights.
- [ ] **Step 2: Full validation**: `uv run ruff check .`, `uv run pyright bot`, `uv run pytest -q`, the full pg suite against a podman Postgres, `bash scripts/smoke-container.sh`.
- [ ] **Step 3: Commit** `docs: DJ applications`.
