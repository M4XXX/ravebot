# Admin history Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A **History** page on the admin page lists what admins (in Discord) and the owner (on the admin page) changed, newest first, 25 per page with scroll loading, old and new values, kept for 3 months.

**Architecture:** One table `admin_history`, one `HistoryService.record(...)` choke point called after each successful change (never raising), one registry `bot/services/history_actions.py` that names every action (area, recorded or exempt with a reason), and coverage tests that tie the registry to the admin rights list, the owner-only commands and the registered admin page routes. The page pages by `id` (keyset), with a scroll script and a Load more link.

**Tech Stack:** Python, disnake, aiohttp (string-built HTML, CSP `script-src 'self'`), asyncpg, alembic, pytest (pg tests for SQL).

**Spec:** `docs/superpowers/specs/2026-12-05-admin-history-design.md` (the authority, including "Calls made by the author"). Built after `docs/superpowers/plans/2026-12-05-dj-application.md` is merged: this plan assumes migration `0030`, the rights `button:dj-application-review` and `button:dj-application-clear`, the service `ctx.dj_application_service` and the routes `/dj-applications*` exist.

## Global Constraints

- English only in code, texts, docs; no em dash anywhere (`tests/test_no_em_dash.py`).
- Commits authored `M4XXX <44500247+M4XXX@users.noreply.github.com>`, no AI attribution or co-author lines. One commit per task, tests with the code.
- Before every commit: `uv run ruff check .`, `uv run pyright bot`, the task's tests; in the last task also the full `uv run pytest -q`, the full pg suite (`RAVEBOT_TEST_POSTGRES_URL=postgresql://postgres:test@127.0.0.1:54329/ravebot_test uv run pytest -m pg -q` against a podman Postgres whose database name ends in `_test`, about 5 to 25 minutes) and `bash scripts/smoke-container.sh`.
- Recording never blocks or fails an action: `record` catches everything and logs to the process log; it is called after the change succeeded; refused actions, validation errors and saves that change nothing record nothing.
- Never store secrets or file contents (the admin page password, uploads, backup contents): only that something changed. Long values are shortened to 120 characters ending in three dots "..." for storage and display.
- Actors: a Discord action records `Actor("admin", discord_id, display_name at that time)` (owners acting in Discord too); an admin page change records `OWNER = Actor("owner", None, "Owner")`.
- A bulk action (apply schedule changes to events, restore a backup, cancel event with N bookings, delete DJ with N bookings) is one entry with `count`.
- Admin rights standing rule (project `CLAUDE.md`): this feature adds no command or button; existing rights tests must keep passing.
- Keys of the registry: Discord actions use the right key (`"dj add"`, `"button:poster-review"`, `"admins add"`); admin page actions use `"web:<METHOD> <canonical route path>"` exactly as aiohttp reports `resource.canonical` (for example `web:POST /poster/settings`, `web:POST /schedule/rules/{id}/edit`).

## Review Focus

- Paging while entries arrive or are swept: no duplicate or skipped row between pages (keyset on `id`, `before` = the smallest id already shown), an empty database, exactly 25 entries, 26 entries, a tampered or huge `before`.
- A recorder failure (database error, unknown action key) leaves the action successful and the page working.
- Secrets and files never reach the table; values with HTML or very long text are escaped and shortened.
- Retention boundary: the sweep deletes by entry time (older than 92 days), runs at start and daily, is safe to run twice and never deletes newer rows.
- Restore: history is exported, a restore keeps the current rows and adds one entry; an empty database takes the backup's rows; an older backup without the table still restores.
- The coverage tests fail for a new right, owner-only command or admin page route that is neither recorded nor exempt, and fail for stale exemptions.

---

### Task 1: Storage and repository

**Files:**
- Create: `migrations/versions/0031_admin_history.py`, `bot/db/history.py`
- Modify: `tests/test_migration_chain.py` (head "0031"); backup lists (see Task 7, not here)
- Test: `tests/test_migration_0031.py`, `tests/db/test_history.py`, `tests/pg/test_history.py`

**Interfaces:**
- Produces `bot/db/history.py`:
  - `@dataclass(frozen=True) class Entry: id: int; at: datetime.datetime; actor_kind: str; actor_id: int | None; actor_name: str; area: str; action: str; summary: str; old_value: str | None; new_value: str | None; count: int | None`
  - `async def insert(db, *, guild_id, actor_kind, actor_id, actor_name, area, action, summary, old_value, new_value, count) -> int`
  - `async def list_page(db, guild_id: int, before_id: int | None, limit: int = 25) -> list[Entry]` (newest first, `id < before_id` when given, never more than `limit`, limit clamped to 1..100)
  - `async def delete_older_than(db, cutoff: datetime.datetime) -> int` (rows with `at < cutoff`, returns the count)
  - `async def count(db, guild_id: int) -> int`, `async def latest(db, guild_id) -> Entry | None`
- Table `admin_history`: `id BIGSERIAL PRIMARY KEY`, `at TIMESTAMPTZ NOT NULL DEFAULT now()`, `guild_id BIGINT NOT NULL`, `actor_kind TEXT NOT NULL CHECK (actor_kind IN ('admin','owner'))`, `actor_id BIGINT`, `actor_name TEXT NOT NULL`, `area TEXT NOT NULL`, `action TEXT NOT NULL`, `summary TEXT NOT NULL`, `old_value TEXT`, `new_value TEXT`, `count INTEGER`; index on `(at)`.

- [ ] **Step 1: Write failing tests.** Migration test: table and index exist, head "0031", the check constraint rejects another `actor_kind`. pg test: `list_page` returns newest first, `limit` respected, `before_id` excludes that id and newer, 26 rows give 25 then 1, a row inserted between two page calls does not appear in or duplicate the second page, `delete_older_than` removes only older rows and returns the count, `latest` and `count`. Unit test (`tests/db`) with the fake pool pattern used in `tests/db/test_admin_rights.py` for SQL shape if that file uses it.
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement** migration and repository (asyncpg, parameterized SQL).
- [ ] **Step 4: Run tests (pg too), ruff, pyright.**
- [ ] **Step 5: Commit** `feat: admin history storage`.

---

### Task 2: Recorder, registry, sweep

**Files:**
- Create: `bot/services/history.py`, `bot/services/history_actions.py`
- Modify: `bot/context.py` (`history_service: "Any | None" = None`; helper `async def record_history(self, actor, action, summary, **kw)` that does nothing when the service is None), `bot/main.py` (construct the service, run the sweep at start and daily with the pattern in `bot/cogs/loop_support.py`), `bot/ui/texts.py` only if texts are needed
- Test: `tests/services/test_history.py`

**Interfaces:**
- Produces `bot/services/history_actions.py`: `@dataclass(frozen=True) class Action: key: str; area: str; exempt: str | None = None` (exempt = the reason, None = recorded); `ACTIONS: dict[str, Action]`; `AREAS` tuple (Setup, Schedule, Events, DJs, Posters, Announcements, Admins, Booking rules, Discord events, DJ applications, Data and backup). The registry content, complete (area in brackets; "exempt: reason" means read-only or not a change):
  - Discord commands: `setup` [Setup], `config show` exempt "read-only", `schedule show` exempt, `schedule default`/`schedule apply`/`schedule rule add`/`schedule rule edit`/`schedule rule remove` [Schedule], `create event`/`edit event`/`cancel event`/`post lineup update` [Events], `book dj slot`/`cancel dj slot`/`automatic dj booking`/`dj add`/`dj edit`/`dj remove` [DJs], `list all djs` exempt, `poster show` exempt, `poster enable`/`poster disable`/`poster channel` [Posters], `announcements show` exempt, `announcements channel`/`general`/`start`/`publish`/`poster`/`rule add`/`rule edit`/`rule remove` [Announcements], `admins add`/`admins remove` [Admins], `admins list` exempt.
  - Buttons: `button:poster-review` [Posters], `button:log-reply` [Events], `button:lineup-info` (the implementer checks the view: exempt "read-only" if it only shows information, else recorded) , `button:dj-application-review`, `button:dj-application-clear` [DJ applications].
  - Admin page (state-changing routes, from `bot/web/app.py` and the `*_routes.py` modules; the implementer verifies each against the router in Task 6 and the coverage test): one entry per POST route; exempt (reason): `web:POST /login`, `web:POST /logout`, `web:POST /poster/preview`, `web:POST /discord-events/preview`, `web:POST /discord-events/template/check`, `web:POST /announcements/templates/{kind}/check`, every `.../check` route (reason "check only, nothing is saved"); everything else recorded, with areas per page (Schedule, Events, DJs, Posters, Announcements, Admins, Booking rules, Discord events, DJ applications, Data and backup; sync routes (`/sync/*`, `/notion/recreate`) area "Data and backup").
- Produces `bot/services/history.py`:
  - `@dataclass(frozen=True) class Actor: kind: Literal["admin","owner"]; user_id: int | None; name: str`; `OWNER = Actor("owner", None, "Owner")`; `def actor_from(user) -> Actor` (a disnake user or member: `Actor("admin", user.id, user.display_name)`).
  - `def shorten(value: object | None, limit: int = 120) -> str | None` (None stays None; strips; a value longer than `limit` is cut and ends with three dots "...", the result is never longer than `limit`; newlines become spaces).
  - `class HistoryService`: `__init__(self, db, guild_id: Callable[[], int | None])`; `async def record(self, actor: Actor, action: str, summary: str, *, old: object | None = None, new: object | None = None, count: int | None = None) -> None` (looks the action up in `ACTIONS`; unknown or exempt key: logs an error and stores nothing; value shortening; any exception caught and logged; no guild: stores nothing); `async def sweep(self, now: datetime.datetime | None = None) -> int` (deletes entries older than `RETENTION_DAYS = 92`, returns the count; never raises).
- Sweep wiring: in `bot/main.py` start a loop (hourly check is fine, daily effect) that calls `sweep`, plus one call at start; use the existing loop wrapper in `bot/cogs/loop_support.py`.

- [ ] **Step 1: Write failing tests**: `record` stores area from the registry and shortens old/new to 120; unknown key stores nothing and does not raise; exempt key stores nothing; a failing repository call does not raise; no guild id stores nothing; `shorten` cases (None, short, long, newlines); `sweep` deletes by `at` older than 92 days, keeps newer, is idempotent, never raises; `OWNER`/`actor_from`. A test that every `Action.area` is in `AREAS`.
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement** registry, service, context helper, main wiring.
- [ ] **Step 4: Run tests, ruff, pyright.**
- [ ] **Step 5: Commit** `feat: admin history recorder and registry`.

---

### Task 3: History page

**Files:**
- Create: `bot/web/history_page.py`, `bot/web/static/history.js`
- Modify: `bot/web/overview.py` (tile `Tile("History", "/history", status, dot)` with status "N entries" or "no entries yet"), `bot/web/service.py` (`async def history_page(before_id: int | None) -> HistoryPageData`), `bot/web/app.py` (routes, script path in the static script set like `/static/discord-events.js`), `tests/test_security_guard.py` (route list)
- Test: `tests/web/test_history_page.py`

**Interfaces:**
- Consumes: `bot.db.history.list_page`, `latest`, `count`; `bot.timezone.get_timezone`.
- Produces: `@dataclass class HistoryPageData: entries: list[Entry]; next_before: int | None` (the smallest id of the page when a further page exists: fetch 26 and cut, so "no more" is exact); `render_history(data, csrf) -> str` (full page via `_page`, `_sub_head`); `render_history_rows(data) -> str` (fragment: rows plus the sentinel/next link).
- Routes (GET only, behind login): `GET /history` (optional `?before=<digits>`; full page, with a **Load more** link `href="/history?before=N"` when `next_before` is set) and `GET /history/more?before=<digits>` returning an HTML fragment (`text/html`) of the next rows and a new sentinel element `<div data-next="N">`, or `<p class="muted">No more entries.</p>`; a non-numeric or out-of-range `before` (more than 18 digits, 0) is a 400 with a plain text.
- Entry row: time in the server zone (`YYYY-MM-DD HH:MM`), actor name (escaped, tag "Owner" for owner entries), area tag, summary, and when present `old -> new` (use the text "from X to Y"), `count` shown as "N items" when set. All text through `_e`.
- `history.js`: an IntersectionObserver on the sentinel; when it becomes visible fetch `/history/more?before=N` (same origin, credentials), append the returned fragment, replace the sentinel, stop at "No more entries"; guard against double requests while one is in flight; the Load more link stays for no-JS (the script hides it when active). Loaded by the page only (not by `_page()` globally), served like the other static scripts.

- [ ] **Step 1: Write failing tests**: first page renders 25 rows newest first and a Load more link when 26+ exist; exactly 25 rows has no link; empty database shows "No history yet."; `/history/more?before=` returns the next rows and the right sentinel; a tampered `before` gives 400; escaping of `<script>` in actor name, summary, old and new; owner tag; zone conversion; the landing page shows the tile; unauthenticated GET redirects to login (guard route list); the page script is the only script and is served with the same headers as the other static scripts.
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement** page, routes, tile, script.
- [ ] **Step 4: Run `uv run pytest tests/web tests/test_security_guard.py -q`, ruff, pyright.**
- [ ] **Step 5: Commit** `feat: admin history page`.

---

### Task 4: Discord actions, part 1: DJs, bookings, events

**Files:**
- Modify: the service layers behind `dj add`, `dj edit`, `dj remove`, `book dj slot`, `cancel dj slot`, `automatic dj booking`, `create event`, `edit event`, `cancel event`, `post lineup update` (find them from `bot/cogs/admin.py`: `bot/services/dj_admin.py`, `bot/services/admin_booking.py`, `bot/services/event_cancel.py`, event creation and edit in `bot/services/event_defaults.py` / the cog, the lineup post in the cog) and the buttons `button:log-reply` (`bot/ui/log_reply.py`) and `button:lineup-info` (`bot/ui/management_lineup.py`, exempt if read-only, per Task 2)
- Test: `tests/services/test_history_discord_djs_events.py` (or per service test files)

**Interfaces:**
- Each of these call sites already knows the admin's id and name (they pass `admin_name` to the admin log); after the successful change add `await ctx.record_history(actor_from(admin), "<right key>", "<summary>", old=..., new=..., count=...)` (the service gets `ctx` or a `history` callable through its constructor if it has no `ctx`; keep constructors backward compatible with defaults so existing tests keep passing).
- Summaries (English, one line, with the names involved): `dj add` "added DJ <name>"; `dj edit` per changed field "changed <field> of DJ <name>" with old and new (one entry per command run, listing changed fields in the summary and the first changed field's old/new, or one entry per field: the builder picks one rule and documents it in the test); `dj remove` "removed DJ <name>" with `count` of cancelled bookings; `book dj slot` "booked <dj> into slot <n> of <event>"; `cancel dj slot` "cancelled <dj> from slot <n> of <event>"; `automatic dj booking` "switched automatic booking on/off for <dj>" with old/new; `create event` "created event <name> on <date>"; `edit event` fields with old and new; `cancel event` "cancelled event <name>" with `count` of bookings; `post lineup update` "posted the lineup update for <event>"; `button:log-reply` "replied to <user> from the log" (no message text stored).

- [ ] **Step 1: Write failing tests** per action: a successful run calls the recorder once with the right action key, actor and values (use a fake `ctx.history_service`); a refused or no-change run records nothing; a recorder that raises does not change the result.
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement** the call sites.
- [ ] **Step 4: Run `uv run pytest tests/services tests/cogs tests/ui -q`, ruff, pyright.**
- [ ] **Step 5: Commit** `feat: record DJ, booking and event actions in the history`.

---

### Task 5: Discord actions, part 2: setup, schedule, posters, announcements, admins, review buttons

**Files:**
- Modify: setup wizard save/activate (`bot/ui/setup_wizard.py` `save_from_draft`, `activate_from_draft`: one `setup` entry with `count` of changed settings and a summary naming them, old/new omitted), schedule commands and services (`bot/cogs/schedule_cog.py`, `bot/services/schedule*.py`, apply views in `bot/ui/schedule_views.py`), poster commands (`bot/cogs/poster_cog.py`: enable, disable, channel with old/new), announcements commands (`bot/cogs/announcements_cog.py`: channel old/new, general and start switches old/new, publish, poster attach switch, rule add/edit/remove), `bot/services/admin_management.py` (`admins add`, `admins remove`), the poster review buttons (`bot/services/posters.py` `vote` and `new_background`: "accepted the poster of <event>", "blocked ...", "requested a new background for ..."), and the DJ application decisions (`bot/services/dj_applications.py` `decide` and `clear`: "accepted/declined the DJ application of <user>", "cleared the decline of <user>")
- Test: `tests/services/test_history_discord_other.py`

**Interfaces:**
- Same rule as Task 4: record after success with the registry key; owner-only `admins add/remove` use the key `admins add` / `admins remove`; `schedule apply` is one entry with `count` of events changed; `schedule rule *` summaries name the rule (what it sets, which nth event) with old/new for edit; `announcements channel` old/new channel as `#name` text.

- [ ] **Step 1: Write failing tests** as in Task 4 for each key, plus: `setup` records one entry with a count of changed settings and nothing when nothing changed; a poster vote that is refused (blocked right, maintenance, stale review) records nothing.
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement** the call sites.
- [ ] **Step 4: Run `uv run pytest tests -q -m "not pg"` for the touched areas (`tests/services tests/cogs tests/ui`), ruff, pyright.**
- [ ] **Step 5: Commit** `feat: record setup, schedule, poster, announcement and admin actions in the history`.

---

### Task 6: Admin page changes

**Files:**
- Modify: `bot/web/service.py` (the `AdminPageService` methods behind every state-changing route get the recorder: constructor receives `history=None` backward compatible; record with `OWNER` after success), `bot/web/poster_service.py` for poster settings/template/preset/asset routes, `bot/web/events_routes.py` / events page service for `/events/book`, `/events/cancel`, `/events/cancel-event`, and the DJ application page service from the DJ application plan
- Test: `tests/web/test_history_recording.py`

**Interfaces:**
- One recorded action per state-changing route key in the registry (`web:POST <path>`), summaries in English with old and new where a setting changed: schedule defaults/settings/rules/events/apply; booking rules (slot limit, cancel cutoff switches and values); announcements settings, rules, templates (old/new shortened, template text only the first 120 characters); Discord events switch and template; poster settings, template save/reset, presets save/update/delete, asset add/remove (only the asset name, never the file); DJs add/edit/delete; admins add/remove and the rights routes (`/admins/rights` "changed the rights of <admin>" with the number of switches changed as `count`, `/admins/rights/reset`, `/admins/rights/defaults`); DJ applications settings and clear; backup import (one entry `Restore a backup` with `count` of tables, written after the restore, see Task 7); sync routes (rebuild, resync, retry import, issue resolution, notion recreate) as one entry each.
- Routes that only check or preview are registered as exempt in Task 2's registry and record nothing.

- [ ] **Step 1: Write failing tests**: for each recorded route key, a successful POST (using the existing web test client helpers and a fake history service) records exactly one entry with `OWNER` and the key; an invalid or refused POST records nothing; a save without changes records nothing; secrets: the login password, the backup file and uploaded asset bytes never appear in recorded values (assert on the recorded arguments).
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement** the recorder calls in the web services.
- [ ] **Step 4: Run `uv run pytest tests/web -q`, ruff, pyright.**
- [ ] **Step 5: Commit** `feat: record admin page changes in the history`.

---

### Task 7: Backup export and restore

**Files:**
- Modify: `bot/backup/export.py`, `bot/backup/restore.py` (and the lists or tests that name every exported table: `grep -rn "admin_rights" bot/backup tests/backup`)
- Test: `tests/backup/test_history_backup.py`, `tests/pg/test_history_restore.py`

**Interfaces:**
- The export includes `admin_history` (the export already enumerates tables; make sure the table is in whatever list or order the export and restore use; no foreign keys).
- Restore (spec call 10): the restore does not roll the history back. In the transaction that replaces tables, leave `admin_history` untouched when it has rows; when it is empty, take the backup's rows (keep ids by setting the sequence after insert). An older backup without the table restores without it (the current history, empty or not, stays). After a successful restore the `web:POST /backup/import` entry (Task 6) is the "restore" entry; make sure it is written after the restore transaction so it survives.

- [ ] **Step 1: Write failing tests**: export contains the table rows; restore with existing history keeps those rows and does not insert the backup's; restore into an empty history takes the backup's rows and the id sequence continues after the highest id; an older backup file without the table restores and leaves the history alone; the restore entry exists after the restore.
- [ ] **Step 2: Run, see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `uv run pytest tests/backup -q`, the pg tests for backup, ruff, pyright.**
- [ ] **Step 5: Commit** `feat: admin history in backups`.

---

### Task 8: Coverage tests, docs, standing rule

**Files:**
- Create: `tests/test_history_coverage.py`
- Modify: `docs/user-guide.md`, `docs/developer-guide.md`, `CHANGELOG.md` (Unreleased, Added, short), `README.md` (admin page list), the workspace `CLAUDE.md` outside the repo (`/home/godfather/SoftwareProjects/DiscordRaveBot/CLAUDE.md`, extend the "Admin rights (RaveBot)" section; not committed)

**Interfaces:**
- `tests/test_history_coverage.py` (spec behaviour 8):
  - Every right key in `RIGHTS` and every key in `OWNER_ONLY_COMMANDS` is a key of `ACTIONS`; every `ACTIONS` key that is not a `web:` key is a right or owner-only key.
  - Every `web:` key matches a route registered by `bot.web.app.create_app` (or the equivalent factory used in `tests/web`), and every non-GET route of that router is a key of `ACTIONS` (compare `resource.canonical`); stale keys fail.
  - Every non-exempt key appears as a string literal in a `record(` or `record_history(` call in `bot/` source (AST scan like `tests/test_security_guard.py`), so a registered action that no code records fails; an `ACTIONS` key with `exempt` and a call that records it also fails.
  - Every exempt entry has a non-empty reason.
- Docs: user guide "History" section (what is recorded, owner label, 25 per page with scrolling, 3 months, old and new values, restore keeps it); developer guide: table `admin_history`, the recorder, registry and how to add an action (new right or route: add to `ACTIONS`, call `record_history`, tests), the sweep, the standing rule; CHANGELOG bullet; README line. Workspace `CLAUDE.md`: add one sentence to the Admin rights section: every new command, button and admin page change must also be added to `bot/services/history_actions.py` and record a history entry (or be exempt with a reason); `tests/test_history_coverage.py` must pass.

- [ ] **Step 1: Write the coverage tests**, run them and fix any gaps they find in Tasks 4 to 6 (each gap is a missing record call or registry key).
- [ ] **Step 2: Write the docs and the workspace `CLAUDE.md` sentence.**
- [ ] **Step 3: Full validation**: `uv run ruff check .`, `uv run pyright bot`, `uv run pytest -q`, the full pg suite, `bash scripts/smoke-container.sh`.
- [ ] **Step 4: Commit** `feat: history coverage tests and docs`.
