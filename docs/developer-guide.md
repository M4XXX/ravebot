# RaveBot - Developer Guide

Local development setup, testing, linting, Docker builds, and release workflow.

---

## Table of Contents

1. [Prerequisites](#1-prerequisites)
2. [Local Development Setup](#2-local-development-setup)
3. [Tests, Linting, Type Checking](#3-tests-linting-type-checking)
4. [Project Structure](#4-project-structure)
5. [Manual Docker Build & Release](#5-manual-docker-build--release)
6. [Database Migrations](#6-database-migrations)
7. [Automated Releases](#7-automated-releases)

---

## 1. Prerequisites

- **Python 3.13+** (the container image and CI use 3.15)
- **[uv](https://docs.astral.sh/uv/)** - fast Python package manager (`pip install uv` or see uv docs)
- **Docker** - for the local PostgreSQL container
- **Git**

---

## 2. Local Development Setup

```bash
# Clone and enter the project
git clone <repo-url>
cd output/ravebot

# Install all dependencies including dev extras (creates .venv automatically)
uv sync

# Start PostgreSQL only - the bot runs natively, NOT via compose
docker compose up -d
# Verify: docker compose ps  →  postgres should show as healthy

# Copy and fill in env vars
cp .env.example .env
# Edit .env: set DISCORD_BOT_TOKEN, ADMIN_USER_IDS (NOTION_API_KEY and NOTION_PARENT_PAGE_ID only for the optional Notion mirror)
# POSTGRES_URL default (postgresql://ravebot:ravebot@localhost:5432/ravebot) matches the compose config

# Run the bot
uv run python -m bot.main
```

> The `docker-compose.yml` in this repo is **postgres-only** - it starts a local PostgreSQL instance for development. The bot itself is run natively with `uv`. Do not `docker compose up` the bot service in production from this file; see the [User Guide](user-guide.md#5-deployment-docker-compose) for a full production compose setup.

---

## 3. Tests, Linting, Type Checking

```bash
# Run the full test suite
uv run pytest

# Verbose output with per-test names
uv run pytest -v

# Run a specific test module or directory
uv run pytest tests/cogs/
uv run pytest tests/services/

# Coverage (line and branch) of the bot package; add the real-SQL tests for the full picture
uv run pytest --cov=bot --cov-branch --cov-report=term-missing:skip-covered

# Real-SQL tests (tests/pg): need a throwaway PostgreSQL database whose name ends in
# _test, the suite drops and recreates the schema. Without the variable they are skipped.
podman run -d --name ravebot-pg-test -e POSTGRES_USER=ravebot \
  -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=ravebot_test -p 55432:5432 postgres:16-alpine
RAVEBOT_TEST_POSTGRES_URL=postgresql://ravebot@localhost:55432/ravebot_test uv run pytest -m pg tests/pg

# Container smoke test: builds the image and starts it like in production (PostgreSQL
# container, root-owned folder mapped to /data/backups, the image's entrypoint). It checks
# uid 1000, the writable backup folder, module imports, migrations, a safety export and the
# start-up up to the Discord login (a fake token is refused, which proves the start got that
# far; set SMOKE_DISCORD_TOKEN to check a real login). Uses podman, else docker.
scripts/smoke-container.sh
# scripts/release.sh runs it before tagging; CI runs it on every push, and the release
# workflow publishes no image unless it (and the real-SQL tests) passed.

# Linting (ruff: 100-char line limit, E/F/I/UP rule sets)
uv run ruff check .

# Auto-fix safe linting issues
uv run ruff check . --fix

# Type checking (pyright, basic mode, Python 3.15); bot/ has no errors, keep it that way
uv run pyright bot/
```

`scripts/check.sh` runs ruff, pyright and the tests as CI does. The pre-push hook `.githooks/pre-push` runs it on every push to `main` and refuses the push on a failure. Enable it once per clone:

```bash
git config core.hooksPath .githooks
```

The hook does not run the real-SQL tests or the container smoke test.

All checks should pass before opening a PR or building a release image. CI runs ruff and pyright (job "Lint and type check"), the tests with a coverage summary, the real-SQL tests and the container smoke test.

---

## 4. Project Structure

```
output/ravebot/
├── bot/
│   ├── cogs/               # Slash command handlers
│   │   ├── admin.py        # /config show, /create event, /post lineup update, /book dj slot, /cancel dj slot, /cancel event, /invite dj, /dj add|edit|remove, /list all djs, /automatic dj booking
│   │   ├── booking.py      # DJ self-service booking (thin shell - logic in views.py)
│   │   ├── events.py       # Lineup post auto-update, event auto-creation
│   │   ├── onboarding.py   # DJ role detection, welcome DM, DM routing
│   │   ├── outreach_cog.py # Proactive outreach background loop
│   │   └── setup.py        # /setup (wizard entry point)
│   ├── poster/             # Poster engine: template.py, data.py, fonts.py (+ fonts/ with OFL texts), render.py, rules.py (pure)
│   ├── backup/             # export.py (database to one gzip JSON file), restore.py (file back into Postgres)
│   ├── db/                 # asyncpg repository layer (events, bookings, djs, mirror, outbox, issues, ...)
│   ├── maintenance.py      # try_claim(): one data-replacing operation at a time
│   ├── results.py          # ActionResult (shared by the admin page and the sync code)
│   ├── sync/               # Notion mirror and sync (see "Postgres as source of truth, Notion as mirror")
│   │   ├── worker.py       # MirrorWorker, changed(): outbox to Notion
│   │   ├── cycle.py        # SyncCycle: the Notion poll (conflicts, warnings, 24 h expiry, resync)
│   │   ├── plan.py         # three-way planner (Postgres vs Notion vs last synced state)
│   │   ├── intake.py       # checks and applies hand edits from Notion
│   │   ├── payloads.py     # compared payloads of events, slots and DJs
│   │   ├── botdata.py      # the read-only "Bot data" mirror
│   │   ├── notion_import.py # upgrade import from Notion
│   │   ├── rebuild.py      # rebuild from Notion, startup recovery cases
│   │   └── mirror_start.py # starts the worker and the cycle
│   ├── web/                # Admin page (aiohttp): app.py routes and middlewares, auth.py, overview.py (landing page, /admins, /data, /sync), pages.py, dj_add.py, service.py, static/ scripts
│   ├── notion/             # Notion integration (API version 2026-03-11)
│   │   ├── api.py          # NotionApi: httpx wrapper, retry/backoff, pagination
│   │   ├── models.py       # Property names, typed EventInfo/SlotInfo/DjInfo, parsers
│   │   ├── schema.py       # ensure_schema(): creates/verifies Events, Slots, DJs, Bot data
│   │   ├── views.py        # ensure_views(): Overview, Lineup, All DJs
│   │   └── client.py       # NotionClient: mirror_* writes, read_all(), trash_page()
│   ├── services/           # Business logic
│   │   ├── activation.py   # is_active(), set_active(), bot_is_active()
│   │   ├── admin_booking.py
│   │   ├── fully_booked.py # check_fully_booked(): once-per-fill announcements
│   │   ├── dj_sync.py      # sync_dj(), queue_unsynced_logos(): queue DJ changes for the mirror
│   │   ├── event_cancel.py # EventCancelService: /cancel event (status, bookings, notices)
│   │   ├── event_defaults.py # default start, slot length, slots per event (config)
│   │   ├── event_replenish.py # replenish_events(): keeps future open events ready
│   │   ├── lineup.py       # LineupService: posts, snapshot dedupe, upcoming_event
│   │   ├── poster_backgrounds.py # BackgroundService: image channel scan, prepare_background
│   │   ├── poster_settings.py # poster config keys, requirements()
│   │   ├── posters.py      # PosterService: reconcile, votes, review messages, purge
│   │   ├── onboarding.py
│   │   ├── outreach.py
│   │   ├── reminders.py
│   │   └── roles.py        # get_dj_role(), get_invites_role()
│   ├── timezone.py         # local time: get_timezone(), local_now(), local_today()
│   ├── ui/
│   │   ├── embeds.py       # Embed classes, LogEntryEmbed, LineupUpdateEmbed, lineup_text()
│   │   ├── gates.py        # GatedView and the idle texts
│   │   ├── log_reply.py    # LogReplyView and ReplyModal (log channel Reply button)
│   │   ├── setup_wizard.py # /setup wizard: steps, persistent view, activation effects
│   │   ├── texts.py        # Every user-facing string and date/slot formatters
│   │   └── views.py        # All Discord UI: buttons, modals, views
│   └── main.py             # Bot entry point: migrations, Notion setup, services, cogs (_add_cog)
├── migrations/
│   └── versions/           # Alembic migration files
├── tests/                  # Tests mirroring bot/ structure
│   └── notion/
│       ├── fake_notion.py  # In-memory fake of the Notion API (httpx transport)
│       └── fixtures/       # Real API responses; NOTES.md records the API facts
├── Dockerfile              # Multi-stage build
├── docker-compose.yml      # Postgres-only (local dev)
├── pyproject.toml          # Dependencies and tool config
└── .env.example            # Canonical env var reference
```

**Architecture notes:**
- Cogs are thin command handlers that delegate to `services/` and `db/` repositories.
- All Discord UI interaction (buttons, modals, select menus) lives in `bot/ui/views.py`.
- Runtime configuration is stored in the PostgreSQL `config(guild_id, key, value)` table, read via `db_config.get_value()`.
- PostgreSQL is the source of truth for everything the bot holds, including slot assignments (see the next section). Notion is an optional mirror. The `slot_locks` table is the slots table: one row per slot, `SELECT ... FOR UPDATE` on it keeps two DJs from taking one slot.

### Postgres as source of truth, Notion as mirror

Story 10.4 once kept Notion as the source of truth; that decision is reversed. The bot reads and writes only Postgres. Notion is a live backup that organizers may also edit by hand.

- **No Notion call in a user-facing path.** No Discord handler awaits a Notion call, and the Notion poll and the outbox worker never hold a lock or connection a Discord handler needs. A slow or unreachable Notion delays nothing.
- **Notion is optional.** Without `NOTION_API_KEY` and `NOTION_PARENT_PAGE_ID` there is no outbox, no poll and no Notion call; `ctx.notion_client` and `ctx.mirror` are `None`. The admin page has no Notion sync tile; `/sync` still renders (with the retry import when needed). Export and import still work. Tests of a Postgres-only bot exist next to the mirror tests.
- **Outbox and `MirrorWorker`** (`bot/sync/worker.py`). A write path commits to Postgres and then calls `changed(ctx, entity, key)`. That queues the entity in `notion_outbox` from a background task and wakes the worker. The worker writes each due entity from its current Postgres state (events and DJs before slots, because a slot page needs both page ids), at most 3 Notion requests per second, with backoff, and records the written payload in `notion_mirror`. A queued write that is lost is repaired by the poll. The worker skips an entity with an open conflict. Each write (the Notion request plus the mirror record) holds `MirrorWorker.gate`; the sync cycle holds the same gate for its whole run, so the worker never records a newer state while the cycle compares an older Notion snapshot with the mirror (a stale page would otherwise read as a hand edit). Only the worker waits; Discord handlers never take the gate. A slot whose holder has no `djs` row (a deleted DJ keeps past bookings) is written and recorded without a DJ, as Notion shows it. An outbox key `stray:<page id>` is a Notion page without a bot record, queued only to be trashed. The logo is not part of the compared payload: the worker uploads it from the `djs` row while `logo_synced` is false and marks it with `mark_logo_synced_if_unchanged`. The "Discord name" cell is written from the bot cache, also outside the payload.
- **`SyncCycle` poll** (`bot/sync/cycle.py`, run by `EventsCog._poll_notion` every 5 minutes, only while the bot is active and not in maintenance). Order: close conflicts older than 24 h, `read_all()` (a failed or empty read changes nothing), then events, DJs and slots. Per entity the planner (`bot/sync/plan.py`) decides `push`, `apply`, `new_in_notion`, `conflict`, `deleted_in_notion`, `key_changed`, `mass_change` or `agree`. Applied hand edits (a changed value, an added booking, a new DJ or event) go through `Intake` (`bot/sync/intake.py`), which runs the same checks as the command path and logs the edit to the log channel. A rejected edit becomes a warning. Slots of past events are never changed from Notion. A hand-made slot page that names another DJ than the bot's booking is overwritten (Postgres wins) and reported as a warning.
- **Bot data mirror** (`bot/sync/botdata.py`). A fourth database, "Bot data", holds one row per record of `config`, `dj_conversations`, `outreach_sequences`, `outreach_contacts`, `reminders_sent`, `fully_booked_events`, `manual_events` and `setup_drafts` as JSON. It is read-only: the poll never applies it and overwrites hand edits. `web_admins`, `log_replies`, the `config` rows of guild 0 (Notion database ids, sync state) and binary logos are not mirrored. Admin accounts and secrets never go to Notion.
- **Maintenance and the single-operation lock** (`bot/maintenance.py`). The upgrade import, the rebuild from Notion and the backup import each replace data. `try_claim(name)` never waits: it returns `None` while another of them runs (the caller refuses with `texts.OPERATION_BUSY`), else a context manager that holds the claim. While one runs, `ctx.maintenance` is set and bookings, edits, DJ changes, the admin page DJ routes and the Notion poll answer with a short message or skip.
- **Notion databases missing at startup.** `ensure_schema` raises `NotionDatabasesMissing` (for example a lost share); the bot keeps running without Notion and the admin page offers to create new databases. If the one-time upgrade import has not run yet, `pause_if_import_pending` (`bot/sync/notion_import.py`) also pauses the bot (`ctx.maintenance`, `ctx.sync_problem`) so it never works on an empty database. **Retry the import from Notion** first calls `ctx.notion_connect` (read the stored databases again), then imports; creating new databases also runs the import. Either ends the pause once the import succeeds.
- **Booking a slot that no longer exists.** `acquire_slot_lock` locks the existing `slot_locks` row joined to its event and limited to the slot count (`SELECT ... FOR UPDATE OF s`); it never inserts a row. The confirm step refuses with `texts.SLOT_NO_LONGER_EXISTS` when the event was deleted or the slot removed.
- **Event keys.** `events.uid` is TEXT. Imported events keep their Notion page id as `uid`, new events get `str(uuid.uuid4())`; the uid is written to the Notion property `Bot ID`. `EventInfo.page_id` keeps its name and means "bot event key". A slot is `f"{uid}:{number}"`. Notion page ids live only in `notion_mirror.notion_page_id`.

#### Tables

| Table | Migration | Purpose |
|---|---|---|
| `events` | `0017`, `0019` | The bot's events: `uid` (key), `event_id` (unique title), date, start, slot minutes, slot count, status, genre, notes. `0019` adds `location` and the hand markers `genre_by_hand` and `location_by_hand` (existing genres count as set by hand). |
| `djs.discord_name` | `0028` | The unique Discord account name (lowercase `@name`) of a guest DJ whose member is not on the server yet; NULL otherwise. Unique ignoring case (`ux_djs_discord_name`). `DjAdminService.link_guest(member)` (member join, `OnboardingCog`) and `link_all_guests(guild)` (event poll, `_link_guests` in `bot/cogs/events.py`) convert the guest through `convert_guest` in `bot/db/djs.py` (guest id becomes the real id, slots follow, name cleared) and sync both ids to Notion. When the real id is already a DJ nothing is merged and one admin log note is posted per pair. Lookup helpers: `bot/services/discord_lookup.py`. |
| `schedule_rules` | `0019` | Rules per guild: `id`, `guild_id`, `field` (`genre` or `location`), `value`, `every` (1 to 52), `anchor` (date of the first event the rule hits), `created_at`. Defaults live in `config` (`default_genre`, `default_location`). Access in `bot/db/schedule_rules.py`. |
| `dj_applications` | `0030` | One row per DJ application: `id`, `guild_id`, `user_id`, `status` (`open`, `approved`, `declined` or `closed`, a CHECK), `review_channel_id`, `review_message_id`, `decided_by`, `created_at`, `updated_at`, `answers` (`0036`, JSONB: question key to text). A partial unique index `dj_applications_active` allows one `open` or `declined` row per guild and member; `approved` and `closed` rows stay as history. Access in `bot/db/dj_applications.py` (`open_application`, `get`, `by_message`, `active_for`, `set_review_message`, `decide`, `close`, `list_declined`, `list_open`, `count_open`). |
| `notion_mirror` | `0017` | Per entity (`event`, `slot`, `dj`, `botdata`) and key: `notion_page_id`, `synced_hash`, `synced_payload`, `synced_at`. The last state both sides agreed on; it is what tells a hand edit from a bot change. |
| `notion_outbox` | `0017` | Pending Notion writes, one row per entity and key (latest state wins): `op` (`upsert` or `delete`), attempts, `next_attempt_at`, `last_error`. |
| `sync_issues` | `0017` | Open and resolved conflicts and warnings: `kind`, entity, key, summary, both payloads, `created_at`, `resolved_at`, `resolution` (`postgres`, `notion`, `resynced` or `expired`). At most one open conflict per entity (partial unique index). |
| `djs.notion_dj_page_id`, `event_shapes` | removed by `0018` | The DJ page id moved into `notion_mirror` (`0017` copied it). `event_shapes` guarded Notion edits of Start, Slot length and Slots; Postgres is the truth now. The downgrade re-creates both empty and copies the page ids back from `notion_mirror`. `djs.logo_synced` stays: the worker needs it. |

`TABLES` in `tests/pg/conftest.py` lists the tables the real-Postgres tests truncate; add every new table there.

#### Sync: conflicts, warnings, expiry, resync

- **Applied** automatically (and logged): Notion changed, Postgres has no unsynced change to that entity.
- **Conflict**: Notion changed an entity that also has an unsynced Postgres change. The log channel and the admin page show what changed on each side; the admin chooses **Keep Postgres** (written to Notion again) or **Keep Notion** (applied after the command-path checks; if they fail the conflict stays open). Only open conflicts stall an entity, and only that entity; warnings never stall. After 24 h without a decision (`CONFLICT_TTL`) Postgres wins, the entity is queued for Notion and the log channel says so (resolution `expired`). While the bot is idle conflicts do not expire.
- **Warning**: a deleted page, a changed key (event title, DJ Discord ID, slot number), a duplicate page, a hand edit that failed the checks, a mass change, or a failed or empty Notion read. Nothing is applied; the admin page offers **Resync Postgres to Notion**. A never-synced entity (nothing in `notion_mirror` for it) is pushed instead of guarded. A status change to Canceled or Done in Notion is applied as a plain field change (no cancel flow); `/cancel event` is the full flow.
- **Resync all** (admin page) queues every event, DJ and slot for Notion; hand edits not yet taken over are overwritten.
- **Notion databases found again.** `ensure_schema` stores the data source ids in `config` under guild 0. When none are stored (for example after losing Postgres), it adopts the databases titled Events, Slots, DJs and Bot data that already sit under `NOTION_PARENT_PAGE_ID` instead of creating new ones. A stored set of 3 databases gets the missing "Bot data" database created. A fresh set of databases clears `notion_mirror`.

#### Backup export and import

`bot/backup/export.py` writes the whole database (every base table of schema public except `alembic_version`, plus the sequences, with the Alembic revision) as one gzip-compressed JSON file, format `ravebot-backup` version 1, including logos and admin accounts. The admin page downloads it as `ravebot-<UTC time>.ravebot.json.gz`. `bot/backup/restore.py` unpacks a file in chunks (refused above `MAX_UNPACKED`, 1 GiB, so a gzip bomb cannot fill the memory), validates it, refuses one from a newer revision (the revision must equal head), writes a safety export, then replaces every table in one transaction. Safety exports go to `BACKUP_DIR` (default `/data/backups`, else `./backups` when that is not writable; the last 10 are kept). The image creates `/data/backups` for the container user (uid 1000) and declares it a volume. Its entrypoint (`docker/entrypoint.sh`) starts as root only to `chown` that folder (or `BACKUP_DIR`) to the container user, because a host folder mapped by Unraid or `docker run -v` is created as root, then drops to uid 1000 with `setpriv`; started with `--user` it runs the bot directly. Map the folder (`-v ravebot-backups:/data/backups`, or the Unraid template's Backup folder path) so the files survive a container recreate. A successful import counts as a full recovery: it clears maintenance and `sync_problem`, starts the mirror if it was not running and queues everything for Notion. A restore into a bot with Notion also marks the upgrade import done and sets `sync_post_restore` (config guild 0, survives a restart): the next sync cycle that reads Notion moves every event, DJ and slot page the restored `notion_mirror` does not know (made after the backup) to the Notion trash and records a warning for each, instead of taking them in; an event page with a known Bot ID is still adopted. The flag is cleared when that cycle finishes, and also by a rebuild from Notion (in the same transaction that writes the rebuilt data), since Notion then matches Postgres. The export runs its JSON and gzip work in a thread so it does not block Discord handling.

#### Rebuild from Notion and startup recovery

`rebuild_from_notion` (`bot/sync/rebuild.py`, admin page button) replaces events, slots, DJs and the Bot data tables with what Notion holds, in one transaction after a safety export, then downloads the DJ logos from Notion (the one exception to "logos go Postgres to Notion only") and marks them synced. `web_admins` is untouched; the owners from `ADMIN_USER_IDS` keep working and other admins return only from a backup file. The outbox and open conflicts are dropped. Unreadable Notion pages are skipped and listed as notes (a slot whose DJ page cannot be read: in the upgrade import the booking already in `slot_locks` is kept, and without one the import rolls back; in a rebuild it is imported as free with a note); the import rolls back on integrity problems (duplicate event titles or DJ names, duplicate Discord IDs, a slot holding an unknown DJ or a number outside 1..slot count).

Startup cases (all need Notion; `main()` runs them after the upgrade import):

| Postgres | Notion | Action |
|---|---|---|
| no events table yet (the upgrade) | filled | Safety export, then one automatic import from Notion. Maintenance stays on and the mirror off until it works; the result goes to the log channel, a failed import can be retried from the admin page. |
| empty (no DJs, no events) | has events | Rebuild from Notion instead of the upgrade import; a successful rebuild marks the upgrade done. |
| filled | empty or new databases | Clear `notion_mirror`, queue everything for Notion. |
| filled, unsynced writes | any | The outbox pushes them. |

A failed startup rebuild pauses the bot (maintenance) like a failed import.

### Lineup posts, outreach switch and texts

- `LineupService.refresh()` (called by the Notion poll and by booking changes, debounced) computes `event_snapshot()` of the next open event (`open_event()`: earliest event with `date >= local_today()`, status not Done or Canceled, and not fully booked). If it differs from the stored snapshot it posts a new `Lineup Update` embed (`LineupUpdateEmbed`) with a `Book a slot` button (`LineupPostView`). Before posting, `_update_posts` edits the latest post of every other upcoming event whose recorded snapshot differs from `event_snapshot()` (also when nothing is posted); a failed edit is retried on the next refresh. If `dj_channel` is unset the snapshot is stored without posting.
- Booking without DMs: when the DM from `LineupPostView.book_slot` raises `Forbidden` for an onboarded DJ, `_offer_in_channel` sends the same `FlowView` as an ephemeral followup and sets `FlowLock.in_channel` (reset by every `acquire`). While it is set, releasing the lock schedules no DM menu, the views use the `*_CHANNEL` texts, `BookedEmbed` says to contact staff for cancelling, and the log entry says `via lineup channel`. Onboarding still needs DMs.
- DJ channel tidy-up: table `dj_channel_lineup_posts` (migrations `0021`, `0034`), one row per lineup post that still exists: `message_id` (primary key), `channel_id`, `event_id` (the event key, `event.page_id`), `snapshot` (what the message shows, empty = unknown), `updated_at`. Repository `bot/db/dj_channel_posts.py` (`LineupPost`, `list_posts` newest first, `add_post`, `set_snapshot`, `forget_posts`). Rule in `LineupService._send`: read the newest record; right before sending, decide `replace_old` = record exists and its `event_id` equals the event and `channel.last_message_id` equals the record's `message_id` (read before the send, because the send moves `last_message_id`); send; store the new record with `add_post`; then delete the old message with `channel.get_partial_message(old_id).delete()`, best effort (errors are logged, never raised). A failed send keeps the old post and record. A failed record read or write is logged and tolerated; if storing fails nothing is deleted. It applies to the automatic path and to `/post lineup update`, since both go through `_send`. No extra permission: the bot deletes its own message, and `get_partial_message` needs no Read Message History.
- Clean old messages: config `lineup_clean_old` (`clean_old_enabled`, `set_clean_old`), switched with `POST /schedule/lineup` (JSON for the script, a page for a plain form). The switch saves itself: `form[data-autosave]` in `admin-forms.js`, which asks first when the switch has `data-confirm-text`. When on, `_send` calls `schedule_clean()` instead of the tidy-up: a background task deletes every lineup post but the newest, outside the service lock, and stops when the switch goes off. Posts without a record are found in the channel history (`is_lineup_post`: own message with the `lineup:book_slot` button); `lineup_clean_searched` holds the channel whose history is done. The history is searched again after switching on, for another channel, after a failed delete during a search, and when at most one post is recorded (rebuilt database).
- DM menu after flows: table `dm_menus` (migration `0022`), one row per user: `user_id` (primary key), `channel_id`, `message_id` (last menu of the bot), `updated_at`. Repository `bot/db/dm_menus.py` (`LastMenu`, `get_menu`, `set_menu` upsert). `MenuService` (`bot/services/menu.py`, `ctx.menu_service`): `schedule(user_id)` is debounced per user and sends after `MENU_DELAY_SECONDS` (2.0); it skips when the user's FlowLock is held, a DJ conversation is open, the bot is idle, or the id is not positive (guest DJ). `post_now(channel, user_id)` cancels a pending menu, reads the old record, sends `texts.MENU` with `FallbackMenuView`, stores the new id, then deletes the old message best effort (NotFound is ignored); a failed send keeps the old record, a failed store skips the delete. The free-text menu in `OnboardingCog.on_message` uses `post_now`. Triggers: `FlowLock.on_release` (set by `BotContext.get_user_lock`) fires when a held lock is freed by `release()` or `release_if()`, which covers booking, cancel and invite flows; `release_if(token, notify=False)` is used when a flow expired untouched, so no unprompted menu. `Reply.ends_conversation` (kind `done` or `cancelled`, or `menu_after`, set for `Not now`) makes `send_reply` schedule the menu. `MenuService` sends one menu per user at a time (an asyncio lock) and a scheduled menu re-checks the skip rules right before sending. The admin DJ deletion frees its lock with `notify=False`. Show lineup takes no lock, so it never triggers one.
- Importing a backup of an older revision (`bot/backup/restore.py`, `_load_old_revision`): when the file's `alembic_revision` is one of ours and older than the running one, the import writes the safety export, runs `alembic downgrade <file revision>` (one transaction), checks the schema and writes the rows, then `alembic upgrade head` (one transaction), which migrates the rows. A failure before the data is in goes up again and writes the safety export back (`IMPORT_MIGRATE_FAILED`); if even that fails the bot stays paused (`IMPORT_MIGRATE_STUCK`) and a restart runs the migrations. Newer or unknown revisions are still refused. Alembic runs through `bot.db.pool.run_alembic`. Every migration must therefore keep a working `downgrade`. `tests/pg/test_old_backups_and_migrations.py` covers this for every revision (the list comes from the migration files, so a new migration is included automatically): data added at an old revision survives the upgrade to head, every old backup imports and migrates, each migration steps down and up on its own, and the failure paths leave a usable database. It needs the real-SQL database and takes about 10 minutes.
- Accepted limits of the tidy-up: `last_message_id` is cache-only, so it can lag only for messages written while the bot was disconnected, until it reconnected (then the old post is deleted although someone wrote); a person writing in the few milliseconds between the check and the send is not noticed. Rows of a DJ channel that is no longer configured stay (orphaned, harmless). The DJ Management channel is not affected (its lineup message is edited, see below).
- The last posted snapshot is stored in the config key `lineup_post_snapshot`. The keys `lineup_snapshot`, `lineup_last_post_date` and `lineup_post_message_id` are obsolete and unused.
- `/post lineup update [event]` calls `LineupService.post_event()`; the `event` option autocompletes `future_events()`.
- Post format (`lineup_title()`, `lineup_text()`): the embed title is `🎶 {event name} · {Weekday} {DD.MM.YYYY}` (the event ID without its leading date, cut to fit 256 characters). The description (`lineup_text()`) holds the genre and location line, a summary (`4 of 6 slots booked · 2 open`, or `All 6 slots booked`), a "not shown" note when needed, and the notes; it is capped at 4096 characters. The slots (`lineup_rows()`) are full-width fields with blank names, one line per slot: `**Slot {n}** · {time} · {DJ name}` or `**Slot {n}** · {time} · 🟢 *open slot*`. Never use inline fields for them: Discord mobile stacks inline fields, which separates slots from DJs. DJ names go through `_safe_dj_name` (24 characters). The footer is the event ID.
- `Show lineup` in a DM (`FallbackMenuView.show_lineup`) answers with the upcoming event and, when there are several upcoming events, `LineupEventPickView`: one button per event (at most 5, labelled with the date), the shown one highlighted. A button edits the message it sits on, so the buttons stay. Custom ids are positions (`lineup_pick:0` to `lineup_pick:4`), registered once in `bot/main.py` with `all_buttons=True`; a press reloads the events and takes the one at that position, so the buttons also work after a restart.
- The setup wizard (Automatic invites step) stores `outreach_enabled` (`true`/`false`, default on). Only the outreach loop reads it (`parse_outreach_enabled`); nothing else changes when it is off.
- Texts: all user-facing strings live in `bot/ui/texts.py`, with the formatters `fmt_date`, `fmt_time` and `slot_phrase`. To add one, define a constant (or a small function for parameterized text) there, import `texts` where it is used, and cover it in `tests/test_texts.py`. Do not inline new user-facing strings in cogs, services or views.
- No em dash (U+2014) in user-facing strings. `tests/test_no_em_dash.py` parses `bot/**/*.py` and fails on any string constant with one, except docstrings and arguments of `debug`/`info`/`warning`/`error`/`exception`/`critical` calls. Docstrings and comments may keep it.

### Commands

Registered by `AdminCog` (`bot/cogs/admin.py`) and `SetupCog` (`bot/cogs/setup.py`); all are admin only (`ADMIN_USER_IDS` plus added admins) and each is also gated by its own admin right (see the admin rights notes). `AdminsCog` (`bot/cogs/admins_cog.py`) adds `/admins add user`, `/admins remove user` and `/admins list`, owners only (`ADMIN_USER_IDS`).

```
/setup
/config show
/create event date:<YYYY-MM-DD> [slots] [start] [slot_minutes] [genre] [location] [note]
/edit event event [genre] [location] [note] [clear]
/schedule show
/schedule default field [value]
/schedule apply
/schedule rule add field value every start
/schedule rule edit rule [value] [every] [start]
/schedule rule remove rule
/post lineup update [event]
/poster show
/poster enable
/poster disable
/poster channel [channel]
/announcements poster kind state
/book dj slot event slot [dj | guest]
/cancel dj slot event slot [dj | guest]
/invite dj event dj
/cancel event event
/dj add name link [backup_link] [vrchat_name] [logo] [discord_user]
/dj edit dj [name] [link] [backup_link] [vrchat_name] [logo]
/dj remove dj
/list all djs
/automatic dj booking dj enabled
```

Removed: `/status`, `/intervene` (start, send, end), `/admin ...`, `/config set ...`, `/add-event`, `/lineup post`, `/list-djs`. There is no command to change a single setting; `/setup` is the only way, and `/config show` is read only. The config keys `outreach_max_contacts` and `event_recurrence_cron` were never read and are gone from the code and from `/config show`; stored values stay in the table and are ignored.

### Cog wiring (`_add_cog`)

disnake 2.12 does not set `cog.bot`. `main.py` adds every cog through `_add_cog(bot, cog)`, which sets `cog.bot = bot` before `bot.add_cog(cog)`, because the cog loops start in `cog_load` and read `self.bot`. Register new cogs the same way, never with a bare `bot.add_cog`. `tests/test_cog_bot.py` covers it.

### Activation gate

- `bot_active` (config key, per guild) is `"true"` once `/setup` was activated. `bot/services/activation.py`: `is_active(db, guild_id)` returns the flag when stored; with no flag it returns true when both `dj_channel` and `log_channel` are stored (servers set up before the wizard keep working). `set_active()` writes the flag. `bot_is_active(bot, db)` checks the bot's server (`home_guild_id`) and is for code that runs in DMs.
- Idle behaviour: the poll loop, reminder loop, outreach loop and `LineupService.refresh()` return early. `OnboardingCog` sends no onboarding DM and answers a DM with `IDLE_REPLY`, without logging it. DJ-facing views subclass `GatedView` (`bot/ui/gates.py`), whose `interaction_check` answers with `IDLE_REPLY` privately while idle. `AdminCog.cog_slash_command_check` answers `ADMIN_IDLE_REPLY` for every command except those in `IDLE_EXEMPT_COMMANDS` (`setup`, `config show`); autocompletes return nothing while idle. `SetupCog` has no gate.
- On the first `on_ready` of a process, `notify_admins_if_idle()` in `main.py` DMs every admin (`STARTUP_ADMIN_DM`) when the bot is idle. Failures are logged as warnings.

### The bot's server (`GUILD_ID`)

RaveBot works on one Discord server. `bot/guild.py` decides which: `home_guild(bot)` / `home_guild_id(bot)` return the `GUILD_ID` server (from `Config.guild_id`, set by `configure()` in `main()`), else the only server in `bot.guilds`; on several servers without `GUILD_ID` they return None and log one warning. Never use `bot.guilds[0]`: Discord does not promise an order. `is_home(bot, guild_id)` filters commands and events: the admin and setup command checks answer `NOT_HOME_TEXT` for another server, `on_member_update` (onboarding) and the poster image channel listeners ignore other servers. Direct messages always pass; before the server list is known nothing is refused. Tests reset the setting with the autouse fixture `_no_guild_id` (`tests/conftest.py`).

### Time zone

`bot/timezone.py` holds one process-wide zone (default `Europe/Berlin`, config key `timezone`). `get_timezone()`, `set_timezone(name)` (raises `ValueError` for unknown names), `local_now()`, `local_today()`, `is_valid_timezone()`, `load_stored_timezone(db, guild_id)` (called in `on_ready`, once guilds are known; an invalid stored value keeps the default). The wizard calls `set_timezone` when it saves.

An event's `Start` is a local wall-clock `HH:MM`; `EventInfo` in `bot/notion/models.py` builds timezone-aware datetimes from it with `get_timezone()`, so 21:00 stays 21:00 across the daylight saving change. Use `local_today()` for "today" (lineup `upcoming_event`, replenishing, event read filters, `/create event` validation) and never `datetime.utcnow()` or a bare `date.today()`. The bot sends no Discord timestamps (`<t:...>`); times are plain text.

### Replenishing events

`replenish_events(db, notion_client, guild_id, events)` in `bot/services/event_replenish.py` creates scheduled events until the number of active scheduled events equals `event_lookahead_count` (default 6). It returns 0 when `event_schedule_enabled` is `"false"` (missing means on). Manual events (table `manual_events`, written by `/create event`; helpers in `bot/db/manual_events.py`) are removed from the list first: they neither count nor move the base date. Everything else, including events added directly in Notion, counts as scheduled. Active means `date >= local_today()` and status not `Done` or `Canceled`. With a valid `first_event_date` (`YYYY-MM-DD`, today or later) and no scheduled event dated today or later, the first new event gets that date and the next ones follow at `+ event_interval_days` (default 7); otherwise new dates are `max(latest scheduled date, today) + interval * i`. The key is cleared once used or found unusable. Events are named `YYYY-MM-DD Rave Night`, with the shape from `default_event_shape()`. A date held by a known manual event is skipped and the next date is used (at most `missing + 52` dates are tried); any other existing event ID uses up its date without a creation, which keeps a stale event list from over-creating. A module lock serializes the poll loop (`EventsCog`) and the wizard. Because Done and Canceled events do not count, marking an event Done or Canceled in Notion makes the next poll create a replacement.

### Schedule rules, hand markers and local times

- **Event names** (`bot/services/event_names.py`): the event ID is `dated_id(date, name)`; `texts.event_name` gives the name for people, admin texts show the ID. Config `default_event_name` (empty: `Rave Night`). `events.name_by_hand` (migration `0035`) marks an own name; without it an event with another name than the default is a pending change (field `name`, manual events too). Renames go through `ScheduleService.set_event_values` or `apply`, which change `event_id` (the key stays `uid`). `event_replenish` checks the date (`db_events.date_taken`), not the ID. `discord_events.cover_title` holds the title drawn on a cover, so a cover with an old title is drawn again.
- **Pure logic** (`bot/services/schedule_rules.py`): `Rule`, `rule_hits`, `resolve` (a rule value for a date, else the default), `conflicts` (two rules for the same field that can hit the same schedule date; off-grid anchors never collide), `reanchor`. Rules count schedule dates, so `anchor` and `every` are in units of `event_interval_days`; changing the interval or the first date in `/setup` re-anchors the rules (`bot/ui/setup_wizard.py`, `_reanchored_rules`, which also refuses a save when two moved rules would collide).
- **Schedule settings** (`bot/services/schedule_settings.py`): the save logic shared by `/setup` and the admin page: `load_grid`, `validate_grid`, `reanchor_rules`, `store_schedule` (rules, defaults and config keys in one transaction), and for the admin page `plan_schedule_change` (dry run, nothing stored) and `apply_schedule_change` (recomputes; refuses when the plan differs from the `plan_digest` the admin confirmed). Conflicts are resolved by removing one rule per conflict, chosen on the confirmation step (`bot/web/schedule_page.py`, `POST /schedule/settings` then `/schedule/settings/confirm`).
- **`ScheduleService`** (`bot/services/schedule.py`, `ctx.schedule_service`): `upcoming_dates` (existing scheduled events plus projected dates), `add_rule` / `edit_rule` / `remove_rule` (validation, `RuleConflict`, under `replenish_guard`), `set_default`, `resolved`, `pending_changes`, `apply(guild_id, picks)` (recomputes at press time and locks each event row; `picks=None` means all), `set_event_values` (the one write path for genre, location and note; `UNSET` leaves a field alone). Value limits are in `_LIMITS`. `load_resolver` is used by `replenish_events`; code without a bot (Notion intake, import, rebuild) uses `schedule_guild_id` and `resolver_without_bot`.
- **Hand markers.** `events.genre_by_hand` and `location_by_hand` mean "a rule or default never overwrites this". They are set by `set_event_values`, `/create event` and a Notion edit; clearing a value removes the marker and gives a scheduled event the resolved value. A Notion value that equals what the bot mirrored is not a hand edit (no marker). After a backup import or rebuild `recompute_hand_markers` sets the markers from the stored values. Rules and defaults never touch events in `manual_events`.
- **Changes** go through `changed(ctx, "event", uid)`; rule writes are mirrored by the Bot-data poll. Notion has a new `Location` property on the Events database (added by `ensure_schema`). Admin page: `bot/web/schedule_page.py` (`SchedulePageService`, `ctx.schedule_service` plus the bot's server) and the `/schedule*` routes in `bot/web/app.py`.
- **Timestamps.** `texts.ts(moment, style)` builds Discord timestamps (`<t:epoch:style>`); `texts.slot_time`, `slot_phrase` and the lineup use it so each reader sees their own time zone. They are built only in `bot/ui/texts.py`; `tests/test_timezone.py::test_discord_timestamps_are_built_only_in_texts` fails when other modules build one. Places Discord does not render (embed titles, the admin page, Notion, logs) use `texts.plain_time` (local `HH:MM`) or the plain date. Button labels contain only numbers (`texts.slot_button`, `event_button`, booking number), never a time or date.
- Migration `0019` adds `events.location`, the hand markers and `schedule_rules`.

### Setup wizard

- `/setup` (`SetupCog`) posts one message with `SetupWizardView`. Steps (`STEPS` in `bot/ui/setup_wizard.py`): `welcome`, `dj_channel`, `log_channel`, `roles`, `slots`, `start_time`, `slot_length`, `schedule`, `interval`, `first_date`, `lookahead`, `default_genre`, `default_location`, `rules`, `timezone`, `invites`, `management_channel`, `announcement_channel`, `posters`, `booking_rules`, `discord_events`, `dj_applications`, `summary`. `VALUE_STEPS` maps each value step to its config key (`booking_rules` is not a value step: it has its own toggle buttons and popup); all of them share one dropdown (`setup:value`) and one "Other" button (`setup:other`) with the options and parsing in `bot/ui/setup_options.py` (`dropdown_options`, `parse_choice`). While `event_schedule_enabled` is false, `scheduled_step_keys()` (`interval`, `first_date`, `lookahead`) are skipped by `next_step` and not counted. To add a step, insert its key before `summary`, add a branch in `render_step` and its controls to the view.
- The message carries no state. The view is persistent (registered in `main.py` through `registered_views()`), and every press reads the draft row found by the message id.
- Table `setup_drafts` (migration `0011`): `guild_id` (primary key, so one wizard per guild), `message_id`, `channel_id`, `step`, `data` (JSONB with the chosen values), `updated_at`. Access in `bot/db/setup_drafts.py` (`get_draft`, `save_draft`, `delete_draft`). Nothing reaches the `config` table until the last step.
- Activate (`activate_from_draft`): under a per-guild lock it requires both channels and both roles, writes all settings (`dj_channel`, `log_channel`, `dj_role_id`, `invites_role_id`, `slots_per_event`, `default_start_time`, `slot_duration_minutes`, `event_interval_days`, `event_lookahead_count`, `event_schedule_enabled`, `first_event_date`, `timezone`, `outreach_enabled`, `outreach_days_before`, `outreach_cooldown_hours`, `slot_limit_enabled`, `slot_limit_max`, `cancel_cutoff_enabled`, `cancel_cutoff_minutes`), sets `bot_active`, runs `replenish_events` and `LineupService.refresh()` exactly once, then deletes the draft. Save (`save_from_draft`, used on a re-run, `data["rerun"]`) only writes the settings.
- Re-run: with an active bot `/setup` shows a `Change settings` button; the draft is prefilled from the stored values (`prefilled_data`). If the wizard message was deleted, `/setup` posts it again at the saved step.
- Roles: `bot/services/roles.py` `get_dj_role()` and `get_invites_role()` read `dj_role_id` and `invites_role_id`. Only when a key is missing they fall back to the role names `DJ` and `Active Booking`; a stored id whose role is gone returns `None`.

### Booking rules

`bot/policy.py` holds both rules (slot limit per DJ and event, cancellation cutoff). They live in the `config` table under four keys per guild: `slot_limit_enabled` (default on), `slot_limit_max` (default 2, range 1 to `MAX_SLOTS`), `cancel_cutoff_enabled` (default on), `cancel_cutoff_minutes` (default 60, range 0 to 10080). A missing, unreadable or out-of-range value falls back to the default of that field, so an existing install enforces both rules after the update.

- `BookingRules` (frozen dataclass), `load_rules(db, guild_id)` (never raises), `current_rules(db, bot)` (the bot's server, defaults without one), `save_rules`, `parse_rules_form` (admin page validation).
- Pure checks: `slots_held`, `at_slot_limit(event, user_id, rules)`, `cancellation_closed(event, now, rules)` (measured from `event.slot_start(0)`), plus the texts `slot_limit_text`, `no_event_below_limit_text`, `cancellation_closed_text` and `rules_summary` (used by the wizard summary and `/config show`).
- `utc_now()` is the clock hook: tests monkeypatch `bot.policy.utc_now`; code calls `policy.utc_now()` through the module.

Enforcement (rules are read again at each action, nothing is cached):
- `acquire_slot_lock(pool, event_id, slot_index, user_id, max_per_dj=None)` in `bot/db/bookings.py` is the authoritative slot check. After the slot row lock it takes a transaction-scoped advisory lock on (event, DJ) (`pg_advisory_xact_lock`), counts the DJ's other slots of that event and raises `DjSlotLimitReached` at or above `max_per_dj`, before anything is written. The advisory lock serializes two parallel claims of different slots by the same DJ. `None` runs no count.
- `BookingConfirmView._handle_confirm` passes `max_per_dj` (only when the rule is on) and answers `DjSlotLimitReached` with `slot_limit_text`. `prepare_booking` drops events at the limit from the picker and returns `no_event_below_limit_text` when none are left. The outreach accept path (`bot/ui/views.py`) and the invite candidate filter in `bot/services/outreach.py` use `at_slot_limit`.
- `CancellationView` and `CancelConfirmView` check `cancellation_closed` on choose and again on confirm.

Admin paths pass no limit on purpose: `AdminBookingService.book_slot_override` (uses `force_slot_holder`), the Notion intake call `acquire_slot_lock(...)` in `bot/sync/intake.py` (no `max_per_dj`), and `cancel_slot_override` (no cutoff check). Admins and hand edits must be able to correct a lineup.

Wizard step: `booking_rules` (before `summary`). Ids `setup:slot_limit_toggle`, `setup:cutoff_toggle`, `setup:rules_change` (popup `setup_rules:<message id>`, parser `parse_rules_fields`). The four rule keys are kept in the draft data; `draft_rules` fills missing keys from the stored values. `STEPS_V5_MARKER` (`steps_v5`) in the draft data moves a draft that was open at the old summary step to the new summary once. `_write_all` stores the rules on Activate and Save.

Admin page: `GET/POST /booking-rules` in `bot/web/app.py`, `render_booking_rules` in `bot/web/pages.py`, `AdminPageService.booking_rules()` and `set_booking_rules(raw)` in `bot/web/service.py`. Checkboxes count as on when their key is present in the form; invalid input answers 400 with the typed values.

Real-SQL test: `tests/pg/test_slot_limit.py` covers the limit with concurrent claims. Run it with `RAVEBOT_TEST_POSTGRES_URL=postgresql://ravebot@localhost:55432/ravebot_test uv run pytest -m pg tests/pg/test_slot_limit.py` (database setup as in section 3).

### DJ management lineup message

- Service: `ManagementLineupService` in `bot/services/management_lineup.py`, held in `ctx.management_lineup_service`. Rendering (pure functions) and the button view are in `bot/ui/management_lineup.py`; the repository is `bot/db/management_lineup.py`. Config key `management_channel` (`MANAGEMENT_CHANNEL_KEY`), optional; unset means no new posts.
- Table `management_lineup_messages` (migration `0020`): `event_id` (primary key, the Events row id), `channel_id`, `message_ids BIGINT[]`, `content_hash`, `updated_at`. One row per event; the channel is stored with the row, so a changed `management_channel` affects only events without a row.
- Hook: `notify_management(ctx)` (module function, never raises) calls `notify_changed()`. It is called next to the existing lineup rechecks: booking, cancel and admin booking paths, DJ conversation and profile edits (`dj_admin`, `dj_conversation`, `/dj` paths in `admin.py`), event cancel, schedule changes, and the Notion intake (`bot/sync/intake.py`). `notify_changed()` merges calls and runs `refresh()` after `MANAGEMENT_DEBOUNCE_SECONDS` (10 s). No-op while the bot is idle.
- `refresh(events=None)` runs under a lock and never raises. Per event: no record posts when the channel is set, the event is not finished, its date is today or later and it is fully booked. A record with ids is re-rendered (DJ data read at render time) and edited only when `content_hash` differs; Done events are left alone, Canceled ones are edited to the canceled text. The view is on the first message only.
- Suppressed record: a row with empty `message_ids` and hash `""` means "fully booked when the admin chose Only new". Nothing is posted for it. The row is deleted when the event is not finished and not fully booked, so the next time it fills, it posts. `eligible_backfill_events()` excludes events with any row.
- Message count changes: more chunks are posted into the stored channel; fewer chunks edit the surplus messages to `MGMT_LINEUP_SURPLUS` and keep their ids (reused on growth). Edits go through `channel.get_partial_message(id).edit(...)`, so the bot needs no Read Message History permission. Any missing lineup message (`NotFound`, first or continuation) re-posts the whole lineup in the configured channel and replaces all ids; ids sent earlier in the same pass are kept, and every surviving old message is edited (best effort) to `MGMT_LINEUP_MOVED` with `view=None`, so only one lineup stays live. Old messages are never deleted. Without a configured channel nothing is re-posted and the ids are kept. A hand delete is noticed at once: `on_raw_message_delete` and `on_raw_bulk_message_delete` (registered with `bot.add_listener` in `bot/main.py`) look the ids up with `get_record_by_message`, set the record's hash to `""` (ids and channel kept) and call `notify_changed()`, so the next refresh re-posts even when the content did not change; untracked ids are ignored and the listeners never raise. A channel counts as deleted only when it is missing from the cache, the bot is ready and `fetch_channel` answers `NotFound` (`_resolve_channel`); before the bot is ready, or on any other lookup error, the state is unknown and nothing is edited, re-posted or reported until a later refresh. If the stored channel is deleted and a different channel is configured, the lineup is re-posted there (the lost channel is still reported once); with no other channel configured it is only reported. After a partial failure the ids sent so far are stored with hash `""`, so the next refresh completes by editing and never posts a second lineup. An unusable channel (missing, `Forbidden`) is reported once per channel and reason per process through `log_attention`.
- Button: `ManagementInfoView` has a static custom id `mgmt:info`, registered once in `bot/main.py`. The event is resolved from the clicked message id with `get_record_by_message` (`$1 = ANY(message_ids)`), so it works after a restart. Order: maintenance gate, `ctx.is_admin` (a non-admin gets an ephemeral refusal and no data is loaded), record lookup, DMs via `inter.author.send` (header, then one per DJ, logo attached; guests are included, their Discord name is skipped).
- Backfill: `backfill(mode, channel_id=None)` with `"all"` (posts eligible events in date order) or `"new"` (writes suppressed records). Ordering rule in the setup wizard: `"new"` runs before `management_channel` is stored (and, on activation, while `bot_active` is false) so no refresh can post those events first; `"all"` runs after the channel is stored (on activation after `set_active`, on save after the settings are written). Backfill errors are logged and never fail activation or save. The answer is a draft key (`management_backfill`) and is never stored in config.

### Event announcements

- Tables (migration `0023`): `announcement_rules` (`id`, `guild_id`, `days_before` with CHECK 0 to 365, `post_time`, `created_at`) and `announcement_posts` (`id`, `event_id`, `kind` `general|start`, `rule_id` nullable, `channel_id`, `message_id`, `state`, `digest`, `created_at`). The unique index `announcement_posts_unique` is on `(event_id, kind, COALESCE(rule_id, 0))`, so the start post (no rule) is unique per event. There is no foreign key to the rules: deleting a rule keeps its posts. States: `claimed`, `posted`, `gone` (skipped or deleted by hand, never retried), `ended` (start post finished; a general post once its event has started), `canceled` (edited to the canceled text). A rule's `created_at` is reset to `now()` when the rule is edited, so an edit never posts retroactively. Repository: `bot/db/announcements.py` (`claim_post` is an `INSERT ... ON CONFLICT DO NOTHING RETURNING`, so only one caller gets the post; `get_post` matches a NULL rule with `COALESCE`; `release_claim` deletes a `claimed` row).
- Config keys (`bot/services/announcement_settings.py`): `announcement_channel`, `announcement_general_enabled`, `announcement_start_enabled`, `announcement_general_template`, `announcement_start_template` (empty or missing means the default template), `announcement_general_since` (moment the general kind was switched on; `set_enabled` writes it only on a change). `is_rule_due` decides a rule per event: post time after the later of rule creation and `since`, and the event not started.
- Admin page: `GET /announcements` (`render_announcements`: settings card and two tiles), `GET /announcements/general` (`render_announcements_general`: rules card and general template) and `GET /announcements/start` (`render_announcements_start`: start template) in `bot/web/pages.py`/`app.py`. The POST routes keep their addresses: `POST /announcements/settings`, `/announcements/rules/add`, `/announcements/rules/{id}/edit|remove` and `POST /announcements/templates/{kind}/check|save` (kinds from `ANN_KINDS`; Reset to default posts an empty text to `save`). `announcements_page(..., view=)` re-renders the sub page an action belongs to (rules and general template: general; start template: start; settings: index), and `ann_after` redirects to `/announcements[/kind]?done=`. Service methods in `bot/web/service.py` (`announcements`, `save_announcement_settings`, `add_rule`, `edit_rule`, `remove_rule`, `check_template`, `save_template`). The four template routes (check, save per kind) get a body limit of `MAX_TEMPLATE` (64 KiB) in `bot/web/app.py`: a BMP character of 3 UTF-8 bytes url-encodes to 9 bytes, and the textarea `maxlength` (`TEMPLATE_MAXLENGTH`, 6000) keeps the worst case below the limit. The settings save skips the permission check when the posted channel equals the stored one.
- Templates: `bot/services/announcement_template.py` (pure): `PLACEHOLDERS`, `DEFAULT_TEMPLATES`, `render`, `check_template` (used by the admin page for Check and Save), `event_end`.
- Service: `AnnouncementService` in `bot/services/announcements.py` (`ctx.announcement_service`, built in `bot/main.py`). `tick()` never raises and is serialised by a lock. Cog `bot/cogs/announcements_cog.py` runs `tick()` in a one-minute `tasks.loop` (skipped in maintenance and while idle) and holds the `/announcements` commands.
- Tick order: (1) release leftover `claimed` rows (stale after a crash); (2) load settings, rules, events; (3) `posted` rows of events that no longer exist (not in `list_events(include_past=True)`) are canceled (edited to the canceled text); (4) past events that have not ended, or that still have a `posted` start post, are added so a start post can be created late and gets its ended rendering; (5) per event: a `posted` general post whose event has started is set to `ended` without an edit; canceled events cancel their remaining `posted` rows and stop; otherwise, unless finished, every plan without a post row (each due rule, plus the start kind) is claimed, rendered and sent, only when a channel is set; then every `posted` row is re-rendered and edited when its digest changed, and a start post is set to `ended` once the event has ended.
- Claiming: a post is claimed before sending (`claim_post`), then `mark_posted` stores message id and digest. A failed send calls `release_claim`, so the next tick retries. A claimed row prevents double posts from overlapping ticks and normal restarts. A crash between the send and the record, or a send that timed out although Discord created the message, can post one extra copy. A stale `claimed` row is released at the start of each tick, and the sent message is deleted best effort when only the record write fails. A skipped plan (lineup incomplete) is stored as `gone`. A message deleted by hand (`NotFound` on edit) becomes `gone`.
- Publishing (config `announcement_publish`): after a new post is recorded, `_start_publish` crossposts it in a background task if the channel type is `news`. `message.publish()` waits out Discord's rate limit (10 per hour per channel), so it is bounded by `PUBLISH_TIMEOUT_SECONDS`; failures are reported once and not retried.
- Previews: `bot/web/discord_markdown.py` renders the filled template as Discord shows it. Pure and server-side: all text is escaped, only http(s) links become links, texts over `MAX_FORMATTED` stay unformatted. `GuildNames` (`bot/web/service.py`) supplies role, channel and member names. The live preview on the Discord events page gets the same HTML as `description_html`.
- Poster hook: all sends go through `AnnouncementService._send(channel, text, file=None)`, which passes the poster as a `disnake.File` (see "Event posters"). Mentions use `ALLOWED_MENTIONS` (roles only, never `@everyone`).
- Wizard: step `announcement_channel` (between the DJ Management channel step and the booking rules step); `STEPS_V6_MARKER` (`steps_v6`) in the draft data moves a draft that was open at or after `booking_rules` one step on, once, like the earlier markers. The channel is stored on Activate and Save.
- Tests: `tests/services/test_announcement*.py`, `tests/services/test_announcements_start.py`, `tests/db/test_announcements.py`, `tests/test_migration_0023.py`, `tests/cogs/test_announcements_cog.py`, `tests/web/test_announcements_routes.py`; real SQL in `tests/pg/test_announcements_repo.py` (database setup as in section 3).

### Event posters

Part 1 (engine, review and announcement attachment) and part 2 (admin page with the template editor) are built.

- Pure engine (`bot/poster/`, no Discord or database access): `template.py` (`Template`, `Element`, `RATIOS` and `canvas_size(template)`, `CANVAS` 1080 x 1920 as the default and largest size, default layout, JSON and validation), `data.py` (`PosterData` filled from an event, content digest), `fonts.py` (`FontLibrary`: shipped OFL fonts in `bot/poster/fonts/` each with its licence text, per-character fallback Noto Sans, Noto Sans Symbols 2, Noto Sans JP), `render.py` (`render` returns JPEG bytes, `MAX_IMAGE_SIDE`), `rules.py` (`is_approved`, `picture_for_new`, `picture_for_edit`, `choose_background`). Ethnocentric must never be added to the repository (licence); only OFL fonts.
- Tables (migration `0024`): `poster_templates`, `poster_assets` (club logo, QR code, uploaded fonts), `poster_backgrounds` (position of an image: message and attachment id, state, `posted_at`, `last_used_at`), `posters` (one row per rendered version; the two image columns are emptied after the purge, the row stays), `poster_votes` (one vote per admin and version), and poster columns on `announcement_posts`. Repository: `bot/db/posters.py`.
- Config keys (`bot/services/poster_settings.py`): `poster_enabled` (default off), `poster_channel`, `announcement_general_poster` and `announcement_start_poster` (default on). `requirements(guild, settings, management_id, announce_id)` is the pure list of unmet requirements (management channel, image channel, Message Content Intent, permissions); `missing_requirements(db, guild, settings)` reads the stored channels. The wizard calls `requirements` with the draft channels.
- Message Content Intent: `message_content_enabled(token)` in `bot/main.py` asks the application endpoint before login; `ctx.poster_intent` holds the answer and `create_bot(message_content=...)` requests the intent only when it is on.
- `BackgroundService` (`bot/services/poster_backgrounds.py`): `scan` reads the channel history, stores positions only (Discord attachment URLs expire; the file is fetched again in `take`), skips the bot's own messages, and applies the limits 20 MB, 36 MP and 12000 px per side to PNG and JPEG (`prepare_background` crops to `CANVAS`). Message delete events remove the image from the list.
- `PosterService` (`bot/services/posters.py`, `ctx.poster_service`): `reconcile` compares the content digest of every upcoming fully booked event with its newest version (none: take a background and render version 1; digest changed: render a new version with the stored copy of the background, no votes) and gives every open version without a review message one in the management channel. `vote` and `new_background` come from `PosterReviewView` (`bot/ui/poster_review.py`, persistent, admins only, registered in `bot/main.py`); the poster is found by the review message id. `reconcile` and `new_background` share one lock; `vote` runs without it (it creates no version), so a block never waits behind a long pass, and a block is accepted while posters are off. Rendering runs in a thread, one at a time. A superseded version loses its buttons unless an announcement still shows it (posted, claimed or final `ended`) and the event is not over. `notify_changed()` debounces a reconcile by `POSTER_DEBOUNCE_SECONDS`; a changed digest is rendered only once it stayed the same for `POSTER_SETTLE_SECONDS`. Caches keyed by row ids are dropped when `ctx.maintenance_starts` changes (backup import). Images of events older than `PURGE_AFTER_DAYS` (7) are removed.
- Approval: `is_approved(votes, is_admin)` is true with at least one accept and no block, counting current admins only.
- Announcements: `AnnouncementService` takes `posters=ctx.poster_service`. A new post takes `picture_for_new` when its kind switch was on at claim time (stored on the claimed row as `with_poster`); a posted one follows `picture_for_edit`. The poster version is stored on the post before it becomes public, and each version is checked again right before it is attached. If Discord refuses the file the text goes out alone and the attempt is not repeated at once; a blocked version is never kept, also while posters are off. Final (`ended`) posts never get a picture added or replaced, but lose it (`attachments=[]`, text unchanged) on a block, a cancel or a deleted event. A new post attaches a version only if it is still the newest one right before the send. Unreadable poster settings never hold back a post: it is claimed without the poster. The digest gets `|poster:<id>` only while a poster is shown, so posts without posters keep their old digest.
- Cog: `PosterCog` (`bot/cogs/poster_cog.py`) runs the reconcile loop every minute, starts the channel scan in its own task (`_try_scan(force)`; one scan at a time, restarted after a channel change, after the channel became readable and after maintenance) and holds `/poster show|enable|disable|channel`. `/announcements poster kind state` is in `AnnouncementsCog`.
- Wizard: step `posters` (after `announcement_channel`), ids `setup:poster_toggle`, `setup:poster_channel` (text and news channels), `setup:poster_clear`. Draft keys `poster_enabled` (bool) and `poster_channel` (int, absent means not set), the same names as the config keys; `orig_poster_enabled` and `orig_poster_channel` remember the stored state. `STEPS_V7_MARKER` (`steps_v7`) moves a draft that was open at or after `booking_rules` one step on, once; `_load_draft` fills the poster keys from the stored values for a draft saved before the step. `_write_all` stores both keys on Activate and Save. When the switch or the channel changed, `_poster_settings_changed` calls the poster cog's `_try_scan(force=<channel changed>)` (found with `inter.bot.get_cog("PosterCog")`) and `poster_service.notify_changed()`, like `/poster channel`; it never raises. The summary and `/config show` list both settings (`texts.poster_summary_lines`).
- Admin page (part 2): `GET /poster` (`bot/web/poster_routes.py`, `register(app, service)`), HTML in `bot/web/poster_page.py` (`render_poster`, `render_template_confirm`), logic in `PosterPageService` (`bot/web/poster_service.py`, `PosterPageData`, `PreviewError`), editor script `bot/web/static/poster-editor.js` (served at `EDITOR_SCRIPT`; the page embeds two JSON blocks, `poster-template` and `poster-fonts`). POST routes: `/poster/preview` (test lineup of 1..100 DJs, chosen event or real preview), `/poster/template/save` (with a confirmation page that shows the number of affected upcoming events; its Cancel posts `back=1` with the layout and re-renders the editor; saving applies to all events and makes the digests change, so `notify_changed()` runs), `/poster/template/reset`, `/poster/settings`, `/poster/assets/add` and `/poster/assets/remove`. `GET /poster/assets/image?id=N` serves the stored PNG of the club logo or QR code for the upload cards (`db_posters.get_image_asset`, never a font; 404 otherwise; `Cache-Control: no-store`). All POSTs carry the CSRF token and are refused during maintenance. Uploads and removals redirect to `/poster?done=...`. Every `/poster` and `/poster/...` response gets `POSTER_CSP`, since refusals render the page with its editor.
- Uploads: club logo and QR code (PNG/JPEG, processed like DJ logos) and fonts (TTF/OTF, up to 5 MB, at most 10, validated by loading them) are rows of `poster_assets`. The uploader is responsible for the font licence; uploaded fonts are not part of the repository. A removed font that the template uses falls back to Michroma.
- Optional template keys: `Element.frost` (off), `frost_blur` (0..40, 16), `frost_tone` (-100..100, 30) and `LineupStyle.detail_above` (off). `to_json` omits optional keys at their default (`_OPTIONAL_KEYS` in `bot/poster/template.py`), so a poster whose template does not use them keeps its content digest and is not sent back to review. Any new optional key must be added to `_OPTIONAL_KEYS` with a default that leaves the output unchanged; stored templates without it load with the default. `render` draws the frost (`_frost`: blur and tone of the background under the box plus a 12 px margin, clipped to the canvas, corner radius 16) for enabled elements before any element is drawn. `sample_logo(n)` in `bot/poster/data.py` gives the test-preview DJs a generated logo (coloured circle, initials).
- Editor behaviour: drag and drop on a canvas in the chosen format (`changeRatio` scales y and height of every element; `RATIOS` mirrors `template.py`), arrow keys move by 1 px (Shift: 10), snapping guides while dragging or resizing (canvas centre lines and edges/centres of other enabled boxes within 8 screen pixels; each guide snaps once per drag, a new grab resets; arrow keys and number fields never snap), a live preview 500 ms after the last change (count and event too; one request in flight, the newest state wins; an invalid state keeps the last image and shows the message; there is no manual preview button), "Font for all elements" with **Apply to all**, a `beforeunload` prompt guards unsaved changes, a refused save or a Cancel keeps the edited layout and marks it unsaved (`data-edited`).
- Logo size and format: `LineupStyle.logo_scale` (50..200, 100), `LineupStyle.wide_logos` (off, "Balance logo sizes"), `LineupStyle.logo_max_width` (10..60, 35) and `Template.ratio` (`9:16`) are optional keys. `lineup_layout` scales the normal logo square and raises the row height for bigger logos while the lineup box has room (`LOGO_MIN_GAP` px stay free); text sizes come from the normal row height. With `wide_logos`, `_paste_logos` cuts transparent margins, gives every logo about the area of that square (at most `logo_max_width` percent of the row wide) and centres the logos of a lineup column on one line; a logo stays `LOGO_GAP` away from the drawn texts.
- Discord event covers (`bot/poster/cover.py`): `PosterService.cover_font(chosen)` returns the config value `discord_event_cover_font` while that font exists, else the template's title font. `discord_events.cover_font` (migration `0033`) stores the font a cover was drawn with (NULL: no cover, or one from before, drawn with Michroma); `DiscordEventService` draws a shown cover again when it differs and the version is still approved and fresh. Admin page: `POST /discord-events/font` (empty `font` resets).
- Tests: `tests/poster/`, `tests/services/test_poster_settings.py`, `tests/ui/test_setup_wizard.py` (poster step), `tests/cogs/test_poster_cog.py`, `tests/cogs/test_admin.py` (`/config show`), `tests/web/test_poster_routes.py` (admin page).

### DJ applications

- Settings (`bot/services/dj_apply_settings.py`, guild `config` keys): `dj_apply_enabled`, `dj_apply_channel`, `dj_apply_review` (absent means on), `dj_apply_text` (absent means off) and `dj_apply_message` (channel and message id of the Apply message). Constants `REVIEW_RIGHT` and `CLEAR_RIGHT` hold the two right keys.
- `DjApplicationService` (`bot/services/dj_applications.py`, `ctx.dj_application_service`, built in `bot/main.py`): `apply(member)` (a press of Apply as DJ), `decide(message_id, admin_id, accept)`, `clear(message_id, admin_id)`, `clear_by_id`, `clear_from_page(application_id)` (admin page, no right check, writes an admin log notice), `member_left(member)`, `reconcile()` (review messages), `sync_apply_message()` (Apply message) and the delete listeners. All return the private reply text and never raise. Applications are available only when the feature is on, the channel is set, the DJ role exists and, with review on, the DJ management channel is set (`_available`).
- Statuses: `open` (review pending), `approved`, `declined` (blocks a new application until cleared) and `closed` (cleared decline, member left, or already a DJ). `decide` and `close` are conditional updates, so the first decision wins; one lock serialises decisions. A member cannot decide or clear their own application. Review off: `apply` gives the role at once and writes an admin log notice, no row is stored.
- Views (`bot/ui/dj_apply.py`, persistent, registered in `main.py`): custom ids `djapply:apply` (`ApplyView`), `djapply:accept` and `djapply:decline` (`ApplicationReviewView`), `djapply:clear` (`ClearDeclineView`). The application is found from the clicked message id (`by_message`), so it works after a restart.
- Application text: `wants_text(member)` runs before the defer (a popup must be the first answer); when True, `ApplyView` opens `ApplyModal`, whose submit calls `apply(member, answers)`. `apply` checks everything again and refuses missing answers. Questions: `QUESTIONS` in `dj_apply_settings.py` (one with `choices` is a dropdown); `ANSWER_LABELS` also shows answers of fields no longer asked. Answers are cleaned, stored in `answers` and sent as an embed by `_post_review`; later edits change only content and view, so the embed stays.
- Onboarding: the service only gives the DJ role. `on_member_update` in `bot/cogs/onboarding.py` sees the new role and starts onboarding as for a hand-assigned role.
- Apply message lifecycle: `sync_apply_message` posts it when the bot is active and applications are available, and deletes it otherwise (idle, switch off, channel changed). It runs at startup, on activation and after a setup or admin page save; deleted messages are caught by `on_raw_message_delete` and `on_raw_bulk_message_delete`, and `reconcile` re-posts a missing review message. `on_member_remove` calls `member_left`, which closes an open application.
- Rights: `button:dj-application-review` (`ApplicationReviewView`) and `button:dj-application-clear` (`ClearDeclineView`), group DJs, in `BUTTON_RIGHTS`. With no stored default they start off for admins.
- Admin page: `bot/web/dj_applications_page.py` renders `GET /dj-applications`; `POST /dj-applications/settings` and `POST /dj-applications/clear` (field `id`) are in `bot/web/app.py`, backed by `AdminPageService.dj_applications`, `save_dj_applications` and the clear action in `bot/web/service.py`. Tile in `bot/web/overview.py`. Writing routes refuse in maintenance.
- Setup wizard: step `dj_applications` (before `summary`), draft keys `dj_apply_enabled`, `dj_apply_channel` and `dj_apply_review`. Drafts saved before the step carry no `steps_v9` marker; `migrate_legacy_draft` and `load_draft` set it, move a draft on the summary step, and fill the keys from the stored config (`_stored_dja_data`). Enabling with something missing saves as off.

### Notion setup

- The bot uses the Notion API version `2026-03-11` (databases and data sources are separate; views are created via `POST /v1/views`). The only Notion settings are `NOTION_API_KEY` and `NOTION_PARENT_PAGE_ID`; both or neither.
- At startup, before Discord connects, `main()` runs `ensure_schema(api, db, 0, parent_page_id)` and then `ensure_views(api, db, 0, ids)`. The data source and database ids are stored in the `config` table under `guild_id = 0` (global). `ensure_schema` creates the Events, DJs, Slots and Bot data databases under the parent page if none are stored (adopting existing ones first, see above), adds missing properties, raises `NotionDatabasesMissing` if a stored database is gone (unless an admin approved a new set: config key `notion_recreate_approved`, set by the admin page through `ctx.notion_recover`, used up once; `main()` keeps running without Notion until then and `BotContext.attach_notion` hands the new client to the services), and raises `NotionSchemaError` on a property with the wrong type. `ensure_views` creates only missing views and sets a marker once all three exist.
- If `ensure_schema`/`ensure_views` raise `NotionSchemaError` or `NotionWriteError`, the bot closes the pool and the Notion client and exits with a message that names the parent page sharing and both env vars.
- To find the Notion databases again after the stored ids are gone, open the parent page named by `NOTION_PARENT_PAGE_ID`: the databases Events, Slots, DJs and Bot data are its children, and `ensure_schema` re-adopts them by title.
- Tests use `tests/notion/fake_notion.py`, an in-memory Notion behind an httpx transport, so no test talks to the real API.

---

### Admin registry and admin page

- `bot/services/admin_registry.py`: `AdminRegistry` holds the owners (`ADMIN_USER_IDS`, fixed) and the added admins (table from migration `0014`, loaded at start). `main` creates it as `ctx.admins`.
- `BotContext.is_admin(user_id)` is the single check for every admin command and gate; `ctx.admin_ids()` lists owners plus added admins (startup DM).
- `bot/web/`: `start_admin_page(ctx, bot)` and `stop_admin_page(runner)` in `__init__.py`; `main` starts the page right before `bot.start(...)` and stops it first in the `finally` block. No `ADMIN_PAGE_PASSWORD` means no page; a bad port or a port in use logs an ERROR and returns `None`, the bot keeps running. It binds `0.0.0.0` (`web.TCPSite`), `Dockerfile` has `EXPOSE 8080`.
- Schedule page: `service.schedule` (`SchedulePageService`, `bot/web/schedule_page.py`) backs `GET /schedule`, `POST /schedule/defaults`, `/schedule/rules/add`, `/schedule/rules/{id}/edit|remove`, `/schedule/events/{uid}` and `/schedule/apply`. Every POST is refused in maintenance. "Apply to all" sends the pairs the page showed (hidden `shown` fields), so no change the admin did not see is written (the service recomputes and writes only those still pending).
- Event overview: `service.events` (`EventsOverviewService`, `bot/web/events_overview.py`) backs `GET /events` (`?past=1`, `?order=desc`, `?done=booked|cancelled`), `POST /events/book`, `POST /events/cancel` (fields `uid`, `slot`, `dj`) and `POST /events/cancel-event` (field `uid`; calls `EventCancelService.cancel_event` like `/cancel event` and renders the page with the service's result text, 200 or 400, instead of redirecting, so the DM summary is visible; routes in `bot/web/events_routes.py`, markup in `bot/web/events_page.py`, popups in `/static/events.js`). The view model splits events into two tables: scheduled events whose grid (the tuple of local `HH:MM` slot starts) equals the most common grid among them (tie: the earliest event's grid), and everything else (`manual_events` plus scheduled events with another grid), with a header row per grid change. Book and cancel call `AdminBookingService.book_slot_override`/`cancel_slot_override` with the actor `"The admin page"`; the service refuses past events (date before today or `Done`/`Canceled`), and cancel only runs when the posted `dj` still holds the slot, book only when the slot is still open, and both refuse when another event has the same id apart from case (the service finds events by id, case-insensitive). Both POSTs refuse in maintenance. The page reads past events only when they are shown; book and cancel read the upcoming events plus the clicked one. Finished events (also a canceled one dated later) sort with the past rows, so there is one "today" line. The DJ popup's Discord name comes from `AdminPageService.cached_name` (described users and the member cache, no Discord request); guests show `Guest (no Discord)`.
- `AdminPageService` (`bot/web/service.py`) parses the typed id and delegates `add_admin`/`remove_admin` to `AdminManagementService` with the actor `"the admin page"`.
- `AdminManagementService` (`bot/services/admin_management.py`) is the single code path for adding, removing and listing admins; the `/admins` cog and the admin page both use it. It applies the rules (owners cannot be removed, bot accounts cannot be added), saves, and writes `log_admin_added`/`log_admin_removed` with the `actor`. Results are `AdminChange` values.
- `AdminsCog` (`bot/cogs/admins_cog.py`, `/admins add|remove|list`): `cog_slash_command_check` runs the shared `AdminCog` gate (server only, admin, idle rule) and then `ctx.admins.is_owner`; a non-owner raises `NotOwner` (a `CheckFailure`). Its own `cog_slash_command_error` answers `NotOwner` with `OWNER_ONLY`, other check failures with the normal permission refusal, and anything else with a generic error; all replies are ephemeral. It fails closed when `ctx.admins` is missing.
- Pages and modules: `bot/web/overview.py` holds the landing page (`gather_facts`, `build_alerts`, `build_tiles`, `check_permissions`, `render_overview`) and the pages `render_admins`, `render_data` and `render_sync`; `bot/web/pages.py` holds the other pages and the field builders (`labeled_input`, `labeled_textarea`, `render_dj_form`); `bot/web/dj_add.py` registers the DJ add endpoints.
- Routes: `GET /` (landing; warning bars from `build_alerts`, tiles from `build_tiles`, the Notion tile only when `sync.enabled`), `GET /admins` with `POST /admins/add` and `/admins/remove`, `GET /admins/rights` (`?id=`), `POST /admins/rights`, `POST /admins/rights/reset` and `POST /admins/rights/defaults` (per-admin and default rights; the page password gives full control, rights included), `GET /data` with `/backup/export` and `/backup/import`, `GET /sync` with `/sync/rebuild`, `/sync/resync`, `/sync/retry-import` and `/sync/issues/{id}` (`/sync` renders without Notion). An action renders its result on its own page (`ActionResult`), or redirects there; none lands on `/`. `GET /djs` takes `?q=` (at most 80 characters, escaped; the search also runs without JS), `GET/POST /djs/add`, `POST /djs/check` (JSON: `state` is `member`, `not_member`, `unknown`, `guest` or `invalid`, plus `will_be`; a Discord error answers `unknown`, never 500) and `POST /djs/preview/poster` (JPEG; multipart, so it is in `UPLOAD_PATHS`). New routes are listed in `tests/test_security_guard.py`; all are behind the login and CSRF, and writing ones refuse in maintenance.
- Permission checklist: `check_permissions(guild, ChannelSettings)` returns one `Permission` per line. A line whose channels are not configured is left out; a missing channel counts as not allowed and is named in the line's `title`; Attach files only counts while posters are on; the last line is the Members intent. It never raises when the bot is on no server.
- Scripts: `/static/admin-forms.js` (live checks, clear buttons, counters, file checks, DJ filter; behind the login), `/static/dj-form.js` (Check and the two previews on the add and edit DJ pages; served by `dj_add.register`), `/static/events.js` (book and DJ popups, DJ search and the remembered filter/sort in `localStorage`; served by `events_routes.register`) and `/static/login.js` (password show/hide; the only public script, `_PUBLIC` in `app.py`), plus `poster-editor.js`. They read only `data-*` attributes (`data-check`, `data-clear`, `data-count`, `data-placeholders`, `data-file`, `data-filter`) and build DOM with `createElement`/`textContent`. No inline script and no `on*` attributes.
- CSP: one policy for every response (`SECURITY_HEADERS`): `default-src 'none'; script-src 'self'; connect-src 'self'; img-src 'self' blob: https://cdn.discordapp.com; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'`. The poster pages no longer set their own.
- Data-check rules (`data-check` on an input, mirrored in `admin-forms.js` from the server limits; the server always checks again): `required`, `maxlen`, `digits:MIN-MAX`, `int:MIN-MAX`, `hhmm` and `link`. Helper texts say "max. N characters". The `link` rule repeats the texts of `dj_validation.py`, so change both together.
- Stream link contract (`bot/services/dj_validation.py`): `check_link(raw, label)` and `check_optional_link(raw)` return `LinkCheck(value, error, warnings)`. Only an empty link and one over `MAX_LINK_LENGTH` (500) set `error` (`value` is `None`); a link without a scheme gets `https://` and is otherwise saved as typed, with a warning in `warnings` (`HOST_WARNING` for a host that is not Twitch, YouTube or VRCDN, `SHAPE_WARNING` for spaces or nothing after the scheme). `DjAdminService` (admin page and `/dj`; the reply lists the warnings) and the Notion intake (`bot/sync/intake.py`) use it. The DJ DM conversation keeps its own `Use it as it is` flow.
- Security measures: login throttle (`LoginThrottle`, also closes the parallel attempt bypass) plus a fixed delay on a wrong password; stateless signed session cookies (the signing key is random per process, so sessions end at restart; logout clears the cookie only); CSRF token on every POST; security headers on every response (CSP, `X-Frame-Options`, `nosniff`, no-store); all user-controlled text is HTML-escaped. HTTPS is optional (`ADMIN_PAGE_HTTPS`, `bot/web/tls.py`: self-signed, renewed by a daily task, HTTPS or HTTP, never both); either way the page is for the local network only. Each running page uses its own session cookie name, so two bots on one host do not log each other out.

### Admin rights

**Standing rule.** Every new command, every new button and every change to a command must check whether the admin rights list (`bot/services/admin_rights.py`) needs a change (new right, group, default, owner-only, rename) and whether every existing right still applies and works. `tests/test_admin_rights_coverage.py` and the guard tests in `tests/test_security_guard.py` must pass. The same change must also be handled in the admin history (see "Admin history" below): a registry entry in `bot/services/history_actions.py` and a recorded entry, or an exempt entry with a reason; `tests/test_history_coverage.py` must pass.

How a check works:
- `bot/services/admin_rights.py` holds `RIGHTS` (built from `GROUPS`), `OWNER_ONLY_COMMANDS`, `BUTTON_RIGHTS`, the pure `resolve(...)` and `rights_version()`. A right is a `Right(key, label, group, kind, sensitive, includes)`; a command right's key is the qualified command name (`schedule rule add`), a button right starts with `button:`.
- Storage (migration `0029`): `admin_right_defaults` (one on/off per right) and `admin_rights` (the full explicit set of one admin, foreign key to `web_admins` with cascade). No stored set means the admin follows the defaults live; a right with no stored value counts as off for admins. Owners are never restricted.
- `AdminRegistry.can(user_id, key)` and `BotContext.can(user_id, key)` answer the question. Rights have their own loaded flag; a failed load keeps the old cache and retries on the next admin check.
- Slash commands: the shared command check (`admin_command_check` in `bot/cogs/admin.py`) resolves the leaf command from the interaction (top-level name plus sub-command group and sub-command) and refuses before any callback runs. Order: server only, home server, admin membership, rights, idle rule. `OWNER_ONLY_COMMANDS` (`admins add|remove|list`) are not rights.
- Buttons, views and modals call `require_right(ctx, inter, key)` from `bot/ui/gates.py` (`key` may be a tuple that must all be on). It gives a blocked admin the `RIGHT_DENIED` text and logs the denial at INFO. Only the allowlisted places may call `is_admin(` directly (guard test).

Adding a command or button:
1. Add a `Right` to the matching group in `RIGHTS`/`GROUPS` with a plain label. Set `sensitive=True` when it changes things beyond its own area, and `includes="also ..."` to say what else it does. A new group needs a heading in `GROUPS`.
2. Map every admin-gated view or modal in `BUTTON_RIGHTS` (`"module.Class": "right key"`) and call `require_right` in it.
3. A command that only owners may run goes in `OWNER_ONLY_COMMANDS` instead.
4. An autocomplete runs no cog check: pass the leaf key explicitly (`key="edit event"`) and return nothing for a blocked admin.
5. No migration is needed. A right with no stored default counts as off for admins and shows as "new" on the admin page until the owner switches it on; the bot names such rights in one admin-log notice at start, once per right: posted keys are stored in `admin_right_announced` (migration `0032`).

Renaming a right: add a migration that updates `right_key` in both `admin_right_defaults` and `admin_rights`. Without it the old key is a stale row and the renamed right starts off.

The DJ applications buttons are button rights: `button:dj-application-review` and `button:dj-application-clear` (5 button rights in total: `button:poster-review`, `button:lineup-info`, `button:log-reply` and these two).

Restoring a backup made before migration `0029` resets the rights to all on; the bot then writes an attention entry to the admin log.

### Admin history

**Standing rule.** Every new command, every new button, every change to a command and every new or changed admin page change must also be added to `bot/services/history_actions.py` (`ACTIONS`) and record a history entry, or be exempt there with a reason (read-only, check, preview, sign in or out). `tests/test_history_coverage.py` must pass. This extends the admin rights rule above.

- Table `admin_history` (migration `0031`, `bot/db/history.py`): `at`, `actor_kind` (`admin` or `owner`), `actor_id`, `actor_name` (stored at the time), `area`, `action` (the registry key), `summary`, `old_value`, `new_value`, `count`. Entries are only added; the page has no edit or delete.
- Recorder (`HistoryService` in `bot/services/history.py`): `record(actor, action, summary, old=, new=, count=)` looks the area up in the registry, shortens long values (`VALUE_LIMIT`, 120) and the summary (`SUMMARY_LIMIT`, 300, also turned into text) and never raises (a failed write is logged, the action goes on). Callers record after the change succeeded, never for a refusal or a save that changed nothing. A value read only for the entry (an old value) uses `read_quietly` or its own `try`: a failed read leaves the value out and never changes the command's result. `ctx.record_history` forwards to it; Discord code calls `record_for_user(ctx, inter.author, key, summary, ...)`. The admin page records through `record_change` (`bot/web/app.py`): a route returns a `Change` on its `ActionResult`, and the key is the route (`history_key`: `web:<METHOD> <canonical route path>`), with the actor `Owner`.
- Registry (`bot/services/history_actions.py`): `ACTIONS` maps a key to an `Action(key, area, exempt)`. Discord keys are the right keys (`dj add`, `button:poster-review`) and the owner-only commands (`admins add`); admin page keys start with `web:`. `exempt` holds the reason an action is not recorded; `None` means it is recorded. The module imports nothing heavy.
- Page: `GET /history` and `GET /history/more` (`bot/web/history_routes.py`, `history_page.py`, `/static/history.js`). Keyset paging on the entry id, 25 per page, one page per query.
- Sweep: `HistoryService.sweep()` deletes entries older than `RETENTION_DAYS` (92); `start_history_sweep` in `bot/main.py` runs it at start and then hourly. Safe to run twice.
- Backup: the history is part of the backup and is kept by a restore (`tests/backup/test_history_restore.py`, `tests/pg/test_backup_history.py`). A restore of a file older than revision `0031` goes below the table: before the downgrade the rows are copied into `admin_history_hold` (alembic and the export leave it alone), and the final transaction writes them back into an empty history and drops it. If that transaction fails the rows stay in `admin_history_hold` and the safety export (both logged); the next import drops a leftover holding table first. A stuck migrating restore (`IMPORT_MIGRATE_STUCK`) also keeps `admin_history_hold` until the next import drops it; from then on the safety export (its path is logged) is the only copy of those rows.

How the coverage test works (`tests/test_history_coverage.py`):
- Every right in `RIGHTS` and every `OWNER_ONLY_COMMANDS` entry is an `ACTIONS` key, and every non-`web:` key is one of them.
- Every `web:` key matches a registered non-GET route of `create_app`, and every such route has a key. The route handlers are proved per route by `tests/web/test_history_recording.py` (`CASES`; `test_every_recorded_web_key_has_a_case` keeps the list complete).
- For Discord keys an AST scan of `bot/` reads the key of each `record_for_user` (third argument) and `record_history` (second argument) call. Supported shapes: a string literal, the f-string patterns in `DYNAMIC_KEYS` and `record[0]` with tuple literals at the callers. Any other shape fails the test; add the shape to the scan on purpose.
- A non-exempt key that no code records fails; an exempt key that some code records fails; every exempt key needs a reason.

How to add an action:
1. New command or button: first add its right (see Admin rights above). Add the same key to `ACTIONS` with an area from `AREAS`, or with `exempt` and a reason. A new admin page route: add `web:<METHOD> <path>` (the path as aiohttp's `resource.canonical` shows it, e.g. `/schedule/rules/{id}/edit`).
2. Call `record_for_user(ctx, inter.author, "<key>", "<one-line summary>", old=..., new=..., count=...)` after the change succeeded. For a route, return a `Change(summary, old, new, count)` (`bot/results.py`) on the `ActionResult`; the summary is plain English and never holds a secret or file content.
3. Add a test that the action writes one entry (and none on a refusal or no-op): for a route, a case in `tests/web/test_history_recording.py`.
4. Run `tests/test_history_coverage.py`. A missing key, a missing record call or a stale exempt entry fails it.

### DJ transfer

DJ export and import on the admin page (Data and backup card "Transfer DJs"). An import adds and overwrites DJ profiles; it is not a restore and never deletes a DJ or touches events or bookings. Spec: `docs/superpowers/specs/2026-12-06-dj-transfer-design.md`.

File format (`bot/services/dj_transfer_file.py`): a deflated ZIP with `djs.json` (UTF-8, a leading BOM is accepted) and `logos/<n>.png`. `djs.json` is `{"format": "ravebot-djs", "version": 1, "djs": [...]}`; each DJ is `{"name", "vrchat", "link", "alt_link", "discord_id", "discord_name", "logo"}`, where `discord_id` is a member's ID as a string (null for a guest), `discord_name` the stored user name of a guest (null for a member) and `logo` the entry path `logos/<n>.png` (n = position in the list from 1) or null. Internal guest IDs, bookings, onboarding state, the automatic booking switch and Notion data are never written.

Modules:
- `bot/services/dj_transfer_file.py`: `build_export(rows, logos)` and `parse_file(data)` (async). The parser never extracts to disk and reads only `djs.json` and the logos a DJ refers to. Limits: `MAX_DJ_FILE` (100 MiB upload), `MAX_DJS` (500), `MAX_UNPACKED` (256 MiB, checked on the declared sizes and again while reading), `MAX_DJ_JSON` (4 MiB, so `json.loads` never sees a huge document), `MAX_ENTRIES` and `MAX_TOTAL_LOGOS` (200 MiB of processed PNGs summed over the file, since they stay in memory with up to two held previews; above it the whole file is refused with `DJ_FILE_LOGOS_TOO_LARGE`). A file that is not a ZIP, a database backup (gzip), another format or a newer version raises `FileRefusal` for the whole file. Each DJ passes the hand-add checks (`dj_validation`, `parse_discord_id`, `normalize_discord_name`, `process_logo_async`); a failing DJ or a duplicate inside the file (same name ignoring case, Discord ID or user name) becomes a `Rejected(label, reason)`, the others still parse into `FileDj` values (`ref` = position as a string).
- `bot/services/dj_transfer.py`: `DjTransferService` (`ctx.dj_transfer_service`, built in `bot/main.py` after `dj_admin_service`) with `export(ids)`, `prepare(data)` and `apply(token, choices, admin_name=)`, plus `PreviewStore`.
- `bot/web/dj_transfer_routes.py` and `bot/web/dj_transfer_page.py` (registered from `create_app`; `AdminPageService.transfer`): `GET/POST /djs/export`, `GET/POST /djs/import`, `POST /djs/import/apply`, `GET /djs/import/logo/{token}/{ref}` (a file logo from the held preview, `peek` does not consume it) and `GET /djs/logo/{dj_id}`. `/djs/import` is in `UPLOAD_PATHS` with the body limit `MAX_DJ_UPLOAD` (`MAX_DJ_FILE` plus 64 KiB); the export and apply forms use `MAX_DJ_FORM` (64 KiB). The export and the logo routes only read and answer during maintenance; upload and apply are refused then. Only `choice_<ref>=use` reaches the service; anything else keeps the old DJ.
- `bot/backup/restore.py` refuses a file starting with the ZIP magic (`DJ_FILE_MAGIC`) with `texts.IMPORT_IS_DJ_FILE` before claiming maintenance.

Identity and collisions:
- A file DJ collides with every existing DJ that shares the Discord ID, the stored Discord user name (case ignored) or the DJ name (`clean_text` and case ignored, as `dj_name_exists`). A file guest's Discord user name also matches a member DJ when it is that server member's account name (`add_dj` would add the guest as that member and refuse the duplicate). The lookup runs only when the bot has a member DJ, at preview and again at apply for new DJs, through one `DjAdminService.member_resolver()` each: the home server's member cache is read once (persons only, case ignored), and only on a server whose member list is not fully cached are names missing from it asked from Discord, at most `MAX_MEMBER_QUERIES` (50) times; the rest count as no member. A matched DJ deleted before the locked write is listed as changed since the preview. One match is a collision with Keep old (default) or Use new; two matches can only be kept (`can_overwrite=False`), since overwriting either would leave a duplicate. One match with no differing profile field is `Identical` and needs no decision, so a repeated import of the same file changes nothing.
- An overwrite never changes identity: a member keeps their Discord ID and a guest their guest ID. The Discord identity row of the comparison is informational (`FieldDiff.info`), except when a guest is overwritten by a file guest, where the stored Discord user name is overwritten like the other fields. Empty file values clear the stored value; a missing file logo clears the stored logo.
- A file Discord ID is used to match and to add new DJs; it is not checked against the server (same as the add path).

Apply:
- Order: no database, maintenance (its text), `maintenance.try_claim("dj import")` (`OPERATION_BUSY`), then `store.pop(token)` inside the claim, so a busy refusal keeps the preview and a double submit cannot apply it twice. Nothing to apply (no new DJ, no Use new) returns `DJ_IMPORT_NOTHING` without a safety export.
- Then `write_safety_export(db, "before-dj-import")` (a failure stops the import with `DJ_IMPORT_SAFETY_FAILED`), and every new DJ and chosen collision in file order, each on its own. One failing DJ is reported and the loop goes on.
- Stale preview: each collision stores a fingerprint (sha256 over the matched rows' profile and logo md5). At apply the row is reloaded with `get_dj_match_row` right before its edit; a different fingerprint reports the DJ as changed since the preview. The edit itself passes `expected_fingerprint` to `DjAdminService.edit_dj`, which writes through `update_dj_fields_if` (`bot/db/djs.py`): in one transaction the row is locked `FOR UPDATE`, its fingerprint (`dj_fingerprint`, `bot/services/dj_fingerprint.py`) is compared and the update runs only when it still matches; otherwise `DJ_CHANGED_TEXT` comes back and the DJ is listed as changed since the preview. So a manual edit landing between the check and the write is never overwritten. New DJs are matched again against the rows read after the safety export.
- Why through `DjAdminService`: adds and overwrites call `add_dj` and `edit_dj`, so validation, the duplicate checks under the service lock, Notion sync and guest linking are the same as a hand add or edit and cannot drift apart. `notify=False` skips their per-call admin log note, so the import writes one summary note (`LOG_DJ_IMPORT_TITLE`) instead of one per DJ. `clear_logo=True` removes a stored logo (and resets its Notion sync state) for a file DJ without a logo; "no new logo" and "clear the logo" are different, and every caller can use it. `DjResult.linked` is set when an edit linked a guest to a server member; the import lists those DJs (`ImportResult.linked`) and the result page explains the link only then.
- `ImportResult`: `added`, `overwritten`, `skipped` with `skip_reasons` ((name, reason) pairs: identical, kept old, nothing to change), `failed` (name, reason), `changed`, `notes` (link messages and DJ service warnings), `linked` and `change`.

Preview store (`PreviewStore`): in memory only, keyed by a random `secrets.token_urlsafe(16)` token, kept `PREVIEW_TTL_SECONDS` (30 minutes), at most `MAX_PREVIEWS` (2, the oldest evicted), single use (`pop`). A restart drops it; the owner uploads again.

History and rights:
- History keys (`bot/services/history_actions.py`, area DJs): `web:POST /djs/export` (exempt, read only), `web:POST /djs/import` (exempt, preview only) and `web:POST /djs/import/apply` (recorded). The apply records one entry "imported DJs from a file: A added, O overwritten, S skipped" with count A + O, and none when nothing was added or overwritten. The GET routes are not in the registry.
- No admin right: the feature exists only on the admin page, which is owner only (one page password with full control, see Admin rights). There is no slash command and no button, so `RIGHTS` and `BUTTON_RIGHTS` stay unchanged and `tests/test_admin_rights_coverage.py` passes as before. A future Discord command or button for it needs a right like any other.

Extending the file: add the field to `build_export` and `parse_file` and bump `VERSION`. `parse_file` accepts only `version == VERSION` today (anything else is refused with `DJ_FILE_BAD_VERSION`, so an older bot refuses a newer file instead of dropping data); with the bump, change that check to keep reading every older version, where a missing new field keeps its old meaning, and add a test with a version 1 file. Keep the limits and the "only the expected entries" rule.

Tests: `tests/services/test_dj_transfer_file.py`, `tests/services/test_dj_transfer.py`, `tests/web/test_dj_transfer_routes.py`, `tests/pg/test_dj_transfer.py` and `tests/pg/test_dj_logo_clear.py`.

## 5. Manual Docker Build & Release

Releases are built by GitHub Actions (see [section 7](#7-automated-releases)). Build by hand only for a fork or a quick test.

The Dockerfile uses a two-stage build:
- **`builder` stage** - installs `uv` and resolves all runtime dependencies into `.venv`
- **`runtime` stage** - `python:3.15.2-slim` with `.venv` copied in, running as non-root user `ravebot`. The base images and the uv image are pinned to exact versions so a release build is repeatable; Dependabot proposes updates
- **CMD**: `python -m bot.main`

```bash
# Build the image
cd output/ravebot
docker build -t ravebot:latest .

# Tag for a specific release
docker tag ravebot:latest ravebot:v1.0.0

# --- Option A: save/load (no registry needed) ---
docker save ravebot:v1.0.0 | gzip > ravebot-v1.0.0.tar.gz
# On the target host:
docker load < ravebot-v1.0.0.tar.gz

# --- Option B: push to a registry ---
docker tag ravebot:v1.0.0 ghcr.io/YOUR_USER/ravebot:v1.0.0
docker tag ravebot:v1.0.0 ghcr.io/YOUR_USER/ravebot:latest
docker push ghcr.io/YOUR_USER/ravebot:v1.0.0
docker push ghcr.io/YOUR_USER/ravebot:latest

# On Unraid: Docker → Add Container → Repository: ghcr.io/YOUR_USER/ravebot:v1.0.0
```

### DJ onboarding conversation

`DjConversationService` (`bot/services/dj_conversation.py`) runs the onboarding and the profile edits as DM conversations. State lives in `dj_conversations` (one row per user: `kind`, `step`, `data`, `logo_image`, `message_id`; migration `0013`). Handlers return a `Reply` (text, kind, optional logo bytes); `bot/ui/dj_profile.py` turns it into a message with `send_reply` and the shared persistent views registered in `main.py`.

- Routing: `OnboardingCog.on_message` checks `get_conversation` first. With an open conversation it calls `handle_message`, sends the `Reply` and returns: no log entry, no menu. Without one, behaviour is unchanged (log entry, menu). A service exception is logged and answered with `GENERIC_ERROR` (a failing send is only logged). A failing `get_conversation` and `handle_message` returning `None` are logged and fall back to the menu and log entry. `Not now` on the welcome DM calls `decline`, which deletes an open onboarding conversation (edit conversations stay).
- Stale-button rule: every conversation button is checked against `message_id`, the id of the last question message. A button of an older message gets `STALE_BUTTON` and changes nothing. `record_message_id` stores the id after the message is sent.
- Logo: `bot/services/logo.py` accepts one attachment from `cdn.discordapp.com` or `media.discordapp.net`, PNG, JPEG or MPO (first frame), up to 5 MB, 4096 px per side, scales it to at most 1024 px on the longest side (LANCZOS, aspect ratio kept) and re-encodes it with Pillow (a new dependency) to a metadata-free PNG. A result above 4 MB is refused (`LOGO_BAD`). A module-level semaphore lets only one logo be decoded at a time. The bytes are stored in `djs.logo_image` (and `dj_conversations.logo_image` while the conversation is open). Discord attachment URLs expire, so the stored bytes are the source.
- Notion: the DJ write only queues the DJ (`sync_dj` calls `changed(ctx, "dj", key)` and never touches Notion). The `MirrorWorker` writes the DJ row with `NotionClient.mirror_dj` and uploads `logo_image` through `NotionApi.upload_file` (`POST /file_uploads`, then `/file_uploads/{id}/send`) into the `Logo` files property while `logo_synced` is false, and marks it with `mark_logo_synced_if_unchanged` (a logo changed in the meantime stays unsynced). A new row always gets the logo. If the upload fails (or the row write rejects the file), the row is written without `Logo` and `DjLogoUploadError(page_id)` is raised; the worker records the page id and leaves `logo_synced` false, and `queue_unsynced_logos` queues those DJs again at the next start. `send_reply` sends a message once more without the logo file when Discord rejects it, and still records its id. Stream links are written as URL properties.
- Per-user work runs under the user lock, so two messages from one DJ are handled one after the other.

### Admin log channel

`bot/log.py` holds `AdminLogService`. Every `log_*` method builds a `LogEntryEmbed` (title, plain text, footer `RaveBot`, optional `What to do` field), escapes user, DJ and Notion text, sends with `AllowedMentions.none()` and never raises. With no log channel configured or reachable the entry goes to the Python logger (warning).

API:

- `log_admin_added(name, user_id, actor=None)`, `log_admin_removed(name, user_id, actor=None)`: admin list changes. `actor` is the owner's display name for `/admins`, or `the admin page`; both are escaped.
- `log_admin_rights_saved(name, user_id, on, total, actor=None)`, `log_admin_rights_reset(name, user_id, actor=None)`, `log_default_rights_saved(on, total, actor=None)`: rights changes made by an owner on the admin page.
- `log_booked(dj_name, event, slot_index, via)`, `log_cancelled(...)`, `log_changed_by_organizer(...)`, `log_changed_in_notion(...)`: booking changes. Organizer commands emit only `log_changed_by_organizer`.
- `log_fully_booked(event)`, `log_new_dj(dj_name, vrchat_name)`.
- `log_user_message(user, text, attachment_names, dj_name, view)`: returns the posted message so the caller can store its id.
- `log_attention(title, what, todo=None)`: a red critical entry.
- `post_error(error_code, trigger, action_taken, manual_action)`: maps the codes in `_ERROR_TITLES` to `log_attention`. `ERR_SLOT_CONFLICT` and `ERR_BUTTON_TIMEOUT` only reach the logger.

| Entry | Title | Colour |
|---|---|---|
| Booked | `Booked` | `SUCCESS_GREEN` |
| Cancelled | `Cancelled` | `MISSION_GOLD` |
| Changed by an organizer | `Changed by an organizer` | `MISSION_GOLD` |
| Changed in Notion | `Changed in Notion` | `MISSION_GOLD` |
| Event fully booked | `Event fully booked` | `SUCCESS_GREEN` |
| New DJ | `New DJ` | `SUCCESS_GREEN` |
| User message | `Message from <name>` (plus the DJ name if it differs) | `DEEP_SPACE_BLUE` |
| Critical | the title passed to `log_attention` | `IMPERIAL_RED` |

Adding an entry:

1. Add the title constant and the text function to `bot/ui/texts.py` and cover them in `tests/test_texts.py`.
2. Add a `log_*` method to `AdminLogService` that builds a `LogEntryEmbed` inside `_post_built(lambda: ...)`, with names passed through `_safe_dj_name` and free text through `texts.escape_text`.
3. Call it from the code path. Do not call it for button taps, bot replies or routine sync.
4. Test the exact wording and that mentions and markdown stay literal.

Fully booked: `bot/services/fully_booked.py` (`check_fully_booked`, `recheck_fully_booked`) runs in the poll cycle and after every booking or cancellation. `mark_announced` is an atomic insert, so two paths filling at once announce once; `clear_announced` runs when a slot opens.

Reply button: `LogReplyView` and `ReplyModal` in `bot/ui/log_reply.py`. The view is persistent (`bot.add_view` in `main.py`), checks that the clicker is an admin, looks up the user in `log_replies` and sends the DM. A missing row gives a private "cannot find the user" note.

Tables (created by Alembic migrations):

| Table | Migration | Columns | Purpose |
|---|---|---|---|
| `fully_booked_events` | `0009` | `event_id` (bot event key, primary key), `announced_at` | Events already announced as fully booked. Restart safe. |
| `log_replies` | `0010` | `message_id` (primary key), `user_id`, `created_at` | Maps a `Message from` entry to the user the Reply button answers. |
| `setup_drafts` | `0011` | `guild_id` (primary key), `message_id`, `channel_id`, `step`, `data` (JSONB), `updated_at` | The open `/setup` wizard of a guild. Deleted on Activate or Save. |
| `manual_events` | `0015` | `page_id` (bot event key, primary key), `created_at` | Events created with `/create event`. The event scheduler ignores them. |

Migration `0012` drops the `interventions` table. The intervention flow (`/intervene`, `bot/services/intervention.py`) no longer exists: an organizer who wants to talk to a DJ uses the `Reply` button on a `Message from` entry or writes to the DJ directly.

---

## 6. Database Migrations

Migrations are managed with **Alembic** and run automatically at container startup (`alembic upgrade head` is called before the bot connects).

```bash
# Apply all pending migrations (runs automatically at startup - manual use for dev)
uv run alembic upgrade head

# Check current migration state
uv run alembic current

# Create a new auto-generated migration after changing SQLAlchemy models
uv run alembic revision --autogenerate -m "add_some_table"

# Review the generated file in migrations/versions/ before applying
uv run alembic upgrade head
```

Migration files live in `migrations/versions/`.

---

## 7. Automated Releases

Two GitHub Actions workflows live in `.github/workflows/`:

| Workflow | Trigger | What it does |
|---|---|---|
| `ci.yml` | push to `main`, pull requests | `uv sync --frozen` and `uv run pytest -q`; a second job runs `tests/pg` against a PostgreSQL service |
| `release.yml` | push of a tag `vMAJOR.MINOR.PATCH` (or with a `-suffix`, a pre-release) | tests, builds the Docker image, pushes it to `ghcr.io/<owner>/ravebot`, creates the GitHub release |

All third-party actions are pinned to full commit SHAs (the version is in a comment), because the release job can write packages. `.github/dependabot.yml` opens weekly pull requests for new releases of the pinned actions, the Python packages in `uv.lock` (minor and patch updates grouped in one pull request; security fixes at once when Dependabot alerts and security updates are on in the repository settings) and the pinned images in the `Dockerfile`; review them like any dependency update. The release workflow refuses a tag that is not on `main`. The image gets the tags `X.Y.Z`, `X.Y` and `latest` (and `X` from major version 1 on); a pre-release tag (`v1.2.0-rc1`) only gets its own tag and no `latest`. The image is built for `linux/amd64`. The GitHub release text is the matching `## [X.Y.Z]` section of `CHANGELOG.md` plus the image name; without such a section it falls back to a pointer to the changelog.

### Making a release

1. Write the changes under `## [Unreleased]` in `CHANGELOG.md` while you work.
2. From a clean `main`: `scripts/release.sh 1.2.0`. It runs the tests, renames `Unreleased` to `[1.2.0] - <date>` (and adds a new empty `Unreleased`), sets the version in `pyproject.toml`, commits `Release v1.2.0` and creates the tag `v1.2.0`. Nothing is pushed. `--no-tests` skips the test run.
3. Push the commit and the tag: `git push origin main v1.2.0`. The workflow takes over.
4. Check the *Actions* tab. After it is green the release and the image exist. Unraid users update from the Docker tab.

### First time

- The first push creates the package `ravebot` as **private**. Make it public once: *GitHub → profile → Packages → ravebot → Package settings → Change visibility*. Without that, Unraid cannot pull the image without a login.
- The workflow needs no secrets: it uses the automatic `GITHUB_TOKEN` (permissions `packages: write` and `contents: write` are set in the workflow file).
- The first release of the rebuilt bot is `v1.1.0`: it continues the version line of the old repository `ravebot-legacy` (last release `v1.0.0`). Later versions: patch for fixes, minor for new features, major for changes that need action from the admin.

### README images

The images in `docs/assets` are rendered from `docs/assets/src` (and the admin page from the real page code) with `docs/assets/render.sh`. Set `CHROME` to a headless Chromium binary and run it from the repository root. Run it again after you change wording or the look of a screen.

### Unraid template

`unraid/ravebot.xml` is the Unraid template: repository `ghcr.io/m4xxx/ravebot:latest`, all variables, the admin page port and the icon. Keep it in line with the variables in `bot/config.py`.


## Guest DJs and the DJ list

`bot/services/dj_admin.py` (`DjAdminService`) adds, edits and deletes DJs for the admin page (`/djs` routes in `bot/web/app.py`) and the `/dj` commands. A guest has no Discord account, so the `djs` table (keyed by Discord user ID) stores them under a negative ID from `next_guest_id`; Discord IDs are positive. The Notion `Discord ID` text (the mirror) holds the same negative number. Every place that contacts DJs skips negative IDs: `dm_user` returns True without sending, the reminders skip them, and the outreach pool (`get_active_booking_djs`) only returns IDs above 0. Deleting a DJ cancels their bookings in upcoming events through `AdminBookingService.cancel_slot_override`, deletes the row and queues the Notion page for removal (the worker trashes it).
