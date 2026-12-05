# Per-admin command rights Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The owner switches individual Discord commands and admin buttons on and off per added admin, with default rights that uncustomised admins follow live.

**Architecture:** One registry module (`bot/services/admin_rights.py`) lists every right (32 command rights plus button-only rights) and the owner-only commands, and resolves "may this person do this". Rights live in Postgres (defaults table, per-admin table), are cached in `AdminRegistry`, and are enforced at two choke points: the shared command check (leaf resolved from the interaction) and one helper `require_right` for every admin-gated button, modal and view. The owner edits them on the admin page (`/admins`).

**Tech Stack:** Python, disnake, aiohttp (string-built HTML), asyncpg, alembic, pytest.

**Spec:** `docs/superpowers/specs/2026-12-05-admin-permissions-design.md` (including "Rulings after the plan review"; the spec is the authority).

## Global Constraints

- Owners (`ADMIN_USER_IDS`) are never restricted; only the owner changes rights, on the admin page. `/admins add`, `/admins remove`, `/admins list` stay owner-only and are not rights.
- A right's key is the leaf command's qualified name (for example `schedule rule add`), or `button:<name>` for a button-only right. Rights are never keyed by position.
- A right with no stored value counts as off for admins (with and without custom settings). Owners are unaffected.
- An admin with no stored custom set follows the current defaults live. Saving an admin's rights page stores the full explicit set for that admin; "Use defaults" deletes it. Removing an admin deletes their rights (foreign key cascade).
- At rollout the defaults hold every right on. Refusal text for a blocked admin: "You don't have permission to use this command. Ask an owner to switch it on." (ephemeral, logged at INFO with user id and key, not in the admin log). The same text everywhere, including `/setup` and buttons.
- Check order for slash commands: server only, home server, admin membership (with a retry load), rights, then the idle rule. The rights check runs before the idle exemption.
- Stored poster votes keep counting by current admin membership. The poster right is checked only when a button is pressed.
- Saving rights, saving defaults and "Use defaults" write an admin log entry (existing admin log; while the bot is idle only the process log).
- Admin page: session and CSRF on every change, escaped output, per-path body limit, maintenance refusal. English text, no em dash, no inline script, scripts under `bot/web/static/`.
- Commits authored `M4XXX <44500247+M4XXX@users.noreply.github.com>`, no AI attribution; run `uv run ruff check .`, `uv run pyright bot` and the affected tests before each commit. The bot is deployed only after Task 6 (before it rights can only be changed in the database).

## Review Focus

- A right removed while an admin still holds an old button or open view: every check runs at click or submit time, including persistent views (`timeout=None`) that survive restarts.
- The rights cache is not loaded (database hiccup at start or a failed reload after a restore): admins fail closed, owners still work, the next admin command retries the load, a failed reload keeps the previous cache.
- Autocompletes run no cog check and leak DJ names and event ids; they see only the top-level command, so each wrapper passes its leaf key explicitly.
- An admin is removed and added again, or removed while an edit page is open: no old custom set comes back (foreign key cascade, save checks the admin exists).
- Switching a poster right off never removes a block or an approval of an existing poster.
- A stale rights form (the list changed after a deploy) is refused instead of saving values to the wrong rights.
- Restoring an older backup resets rights to all on: the owner is told in the admin log.

## File structure

- Create `bot/services/admin_rights.py`: `Right`, `RIGHTS`, `GROUPS`, `OWNER_ONLY_COMMANDS`, `BUTTON_RIGHTS`, `rights_version()`, pure `resolve`.
- Create `migrations/versions/0029_admin_rights.py`, `bot/db/admin_rights.py`.
- Modify `bot/services/admin_registry.py`, `bot/context.py`, `bot/ui/gates.py` (`require_right`), the cogs, `bot/ui/*.py`, `bot/services/posters.py`, `bot/main.py` (idle DM, startup notice), `bot/backup/restore.py` (reset notice).
- Create `bot/web/admin_rights_page.py`; modify `bot/web/app.py`, `bot/web/service.py`, `bot/web/pages.py` (`_admin_row`, `_page` script), `bot/web/overview.py` (`render_admins`), `bot/web/static/admin-forms.js` (group shortcuts, no second script).
- Tests: `tests/services/test_admin_rights.py`, `tests/db/test_admin_rights.py`, `tests/pg/test_admin_rights.py`, `tests/test_admin_rights_coverage.py`, `tests/web/test_admin_rights_routes.py`, `tests/test_migration_0029.py`, and the existing tests listed per task.

---

### Task 1: Rights registry and the coverage tests

**Files:**
- Create: `bot/services/admin_rights.py`, `tests/services/test_admin_rights.py`, `tests/test_admin_rights_coverage.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) class Right: key: str; label: str; group: str; kind: Literal["command","button"]; sensitive: bool = False; includes: str = ""`
- Produces: `RIGHTS: tuple[Right, ...]`, `GROUPS: tuple[tuple[str, tuple[Right, ...]], ...]` (display order Setup, Schedule, Events, DJs, Posters, Announcements), `RIGHT_KEYS: frozenset[str]`, `OWNER_ONLY_COMMANDS: frozenset[str]` (`admins add`, `admins remove`, `admins list`), `BUTTON_RIGHTS: dict[str, str]` (`"module.Class"` to right key; replaces `ADMIN_VIEWS` of the guard test), `def rights_version() -> str` (hash of the ordered keys).
- Produces: `def resolve(*, is_owner: bool, is_admin: bool, custom: Mapping[str, bool] | None, defaults: Mapping[str, bool], key: str) -> bool`: owner True; non-admin False; admin with `custom` not None uses `custom.get(key, False)`; otherwise `defaults.get(key, False)`; unknown keys False for admins.

- [ ] **Step 1: Write the failing tests**

`tests/services/test_admin_rights.py`: `test_resolve_owner_always_true`, `test_resolve_non_admin_false`, `test_custom_set_ignores_defaults`, `test_no_custom_follows_defaults`, `test_missing_value_is_off_even_with_custom_set`, `test_unknown_key_false_for_admin`, `test_every_right_has_label_and_known_group`, `test_keys_unique_and_no_owner_only_command_is_a_right`, `test_rights_version_changes_when_keys_change`.

`tests/test_admin_rights_coverage.py` (reuse `_cog_classes`, `_build`, `_ctx` from `tests/test_security_guard.py`): `test_every_slash_command_leaf_is_a_right_or_owner_only` (walk every cog's `get_slash_commands()` children to the leaves; each leaf is in exactly one of the command rights of `RIGHTS` or `OWNER_ONLY_COMMANDS`, and every command right and owner-only entry is a real leaf; the failure message names the key and tells the author to add the right, its default and its docs), `test_every_button_right_is_used`.

- [ ] **Step 2: Run them** (`uv run pytest tests/services/test_admin_rights.py tests/test_admin_rights_coverage.py -q`), expected FAIL (module missing).

- [ ] **Step 3: Implement `bot/services/admin_rights.py`.** Command rights (32): `config show, create event, edit event, post lineup update, book dj slot, cancel dj slot, cancel event, automatic dj booking, list all djs, dj add, dj edit, dj remove, announcements show/channel/general/start/publish/poster/rule add/rule edit/rule remove, poster show/enable/disable/channel, schedule show/default/apply/rule add/rule edit/rule remove, setup`. Button-only rights: `button:poster-review` (accept, block, new background), `button:lineup-info`, `button:log-reply`. Groups: Setup (`setup`, `config show`), Schedule, Events (`create event, edit event, cancel event, post lineup update`, `button:lineup-info`, `button:log-reply`), DJs (`book dj slot, cancel dj slot, dj *, list all djs, automatic dj booking`), Posters (`poster *`, `button:poster-review`), Announcements. Sensitive with an `includes` hint: `setup` ("also changes channels, schedule rules, posters, announcements and applies changes to events"), `schedule default`, `schedule apply`, `schedule rule add/edit/remove`, `announcements channel`, `announcements publish`, `poster channel`, `cancel event` ("also cancels its bookings"), `dj remove` ("also cancels the DJ's bookings"). Plain labels, for example "Change an event: genre, location, note".

- [ ] **Step 4: Run the tests**, expected PASS.
- [ ] **Step 5: Commit** `feat: admin rights registry and coverage tests`.

### Task 2: Storage and migration

**Files:**
- Create: `migrations/versions/0029_admin_rights.py`, `bot/db/admin_rights.py`, `tests/db/test_admin_rights.py`, `tests/pg/test_admin_rights.py`, `tests/test_migration_0029.py`
- Modify: `tests/test_migration_chain.py` (head `"0029"`), `tests/pg/conftest.py` (truncation list: `admin_rights` and `admin_right_defaults`; fixtures re-seed the defaults all on so pg tests keep admins with rights)

**Interfaces:**
- Produces tables `admin_right_defaults(right_key TEXT PRIMARY KEY, allowed BOOLEAN NOT NULL)` and `admin_rights(discord_user_id BIGINT NOT NULL REFERENCES web_admins(discord_user_id) ON DELETE CASCADE, right_key TEXT NOT NULL, allowed BOOLEAN NOT NULL, PRIMARY KEY (discord_user_id, right_key))`. The migration inserts every right key as allowed into the defaults; the keys are written as literals in the migration, not imported.
- Produces `async def load_defaults(db) -> dict[str, bool]`, `async def save_defaults(db, values: Mapping[str, bool]) -> None` (replace in one transaction), `async def load_custom(db) -> dict[int, dict[str, bool]]`, `async def save_custom(db, user_id: int, values: Mapping[str, bool]) -> bool` (replace in one transaction; False and nothing written when the admin is no longer in `web_admins`), `async def clear_custom(db, user_id: int) -> None`.

- [ ] **Step 1: Write the failing tests**: db fakes in the style of `tests/db/test_web_admins.py`; a pg test that saves defaults and a custom set, reloads, clears; that removing the admin deletes the custom set (cascade) and a re-added admin has none; that `save_custom` for a removed admin returns False and writes nothing; `tests/test_migration_0029.py` like `tests/test_migration_0028.py` against the literal key list (upgrade creates both tables with every key allowed; downgrade drops them).
- [ ] **Step 2: Run them**, expected FAIL.
- [ ] **Step 3: Implement** the migration (revision `0029`, down `0028`) and the repository. `remove_web_admin` stays unchanged.
- [ ] **Step 4: Run** the unit tests and, against the throwaway podman Postgres (`RAVEBOT_TEST_POSTGRES_URL`), `uv run pytest tests/pg/test_admin_rights.py tests/pg/test_postgres.py tests/pg/test_backup.py -q`, expected PASS.
- [ ] **Step 5: Commit** `feat: store admin rights and defaults`.

### Task 3: Registry cache, `ctx.can`, retry load

**Files:**
- Modify: `bot/services/admin_registry.py`, `bot/context.py`, `tests/services/test_admin_registry.py`, `tests/test_context.py`; add a shared test helper `allow_all(registry)` in `tests/conftest.py`

**Interfaces:**
- Consumes: Task 1 `resolve`; Task 2 repository.
- Produces on `AdminRegistry`: `def can(self, user_id: int, key: str) -> bool` (sync, from the cache; owners True; rights not loaded means admins False), `rights_loaded` property, `async def set_defaults(values)`, `async def set_custom(user_id, values) -> bool`, `async def clear_custom(user_id)`, `def defaults(self) -> dict[str, bool]`, `def custom(self, user_id: int) -> dict[str, bool] | None`; `load()` also loads defaults and customs; a separate rights-loaded flag; on any failed load the previous cache is kept and the flags stay False so `ensure_loaded()` retries (this also fixes the existing bug that a failed reload leaves `_loaded` True and the added admins empty); removing an admin drops the cached custom set.
- Produces `BotContext.can(self, user_id: int, key: str) -> bool`: with a registry `registry.can`; without one (tests, environment only) owners from `config.admin_user_ids` True, others False.

- [ ] **Step 1: Write the failing tests**: owner True before any load; admin False until the rights load; custom beats defaults; `set_defaults` is live for an admin without a custom set; `clear_custom` returns the admin to the defaults; remove and re-add has no old set; a failed load keeps the previous cache and the next `ensure_loaded` retries and succeeds; no registry falls back to env owners.
- [ ] **Step 2-4:** run (FAIL), implement under the registry's existing lock, run (PASS).
- [ ] **Step 5: Commit** `feat: cache admin rights in the registry`.

### Task 4: Enforce commands and autocompletes

**Files:**
- Modify: `bot/cogs/admin.py` (`admin_command_check`, `future_event_autocomplete`, `dj_name_autocomplete` and their wrappers including `post lineup update`), `bot/cogs/setup.py` (use the shared check), `bot/cogs/admins_cog.py` (owner-only list from `OWNER_ONLY_COMMANDS`), `bot/cogs/schedule_cog.py` (`_active_admin`, `rule_start_autocomplete` wrappers), `bot/ui/gates.py` (`require_right` is added here, used in Task 5), tests: `tests/cogs/test_admin.py`, `tests/cogs/test_setup.py`, `tests/cogs/test_admins_cog.py`, `tests/cogs/test_schedule_cog.py`, `tests/test_admin_rights_coverage.py`, `tests/test_security_guard.py`

**Interfaces:**
- Consumes: `ctx.can`, `RIGHT_KEYS`, `OWNER_ONLY_COMMANDS`.
- Produces: `admin_command_check(ctx, inter)` (same signature). Order: server only, home, admin membership (`ensure_loaded` when the author is an admin and the rights are not loaded), rights, idle. The leaf key is resolved once at the first check level from the interaction data (top-level name plus sub-command group and sub-command names), the denial happens before any callback, and levels below skip the work. Owner-only leaves are refused for non-owners by the same helper. The refusal is the single text of Global Constraints. `/setup` uses the helper.
- Produces: every autocomplete wrapper passes its leaf key explicitly: `future_event_autocomplete(inter, user_input, *, key)` and `dj_name_autocomplete(inter, user_input, *, key)`, `rule_start_autocomplete(..., key=...)`; a blocked admin gets an empty result before any data is read.

- [ ] **Step 1: Write the failing tests**: parametrised over every command right: an admin with it off is refused, with it on passes, an owner passes (through `InvokableSlashCommand.invoke` with a real command chain for at least one nested command, not only direct check calls); `config show` and `setup` with the right off are refused on an idle bot; a missing stored value blocks; an admin who loses the rights load gets a retry on the next command; the refusal text; owner-only leaves refuse an admin who has every right; the coverage test walks every leaf's autocompleters and calls each with a blocked admin (expects empty and no data-layer call) and an allowed admin (expects the data layer to be called); existing tests that put a real registry with an added admin in front of a command (`tests/cogs/test_admin.py:80-92`, `tests/cogs/test_setup.py:42-47`) use `allow_all`.
- [ ] **Step 2-4:** run (FAIL), implement, run `uv run pytest tests/cogs tests/test_security_guard.py tests/test_admin_rights_coverage.py -q` (PASS).
- [ ] **Step 5: Commit** `feat: enforce admin rights on commands and autocompletes`.

### Task 5: Enforce buttons, modals, poster actions

**Files:**
- Modify: `bot/ui/gates.py`, `bot/ui/poster_review.py`, `bot/ui/management_lineup.py`, `bot/ui/log_reply.py`, `bot/ui/schedule_views.py`, `bot/ui/setup_wizard.py` (three gates), `bot/ui/setup_rules.py` (`RuleModal`), `bot/cogs/admin.py` (`_ConfirmDelete`, `_ConfirmCancelEvent`), `bot/services/posters.py` (vote and new background), `bot/main.py` (idle DM only to owners and admins with `setup`), tests: `tests/ui/test_log_reply.py`, `tests/ui/test_setup_wizard.py`, poster tests, `tests/test_security_guard.py`

**Interfaces:**
- Produces: `async def require_right(ctx, inter, key: str | tuple[str, ...]) -> bool` in `bot/ui/gates.py`: owner passes; otherwise `ensure_loaded` retry, `ctx.can` for every given key, answers the single refusal text (ephemeral, INFO log with user id and key) and returns False. It runs at click or submit time.
- Mapping (`BUTTON_RIGHTS`, keyed `module.Class`): `PosterReviewView` -> `button:poster-review`; `ManagementInfoView` -> `button:lineup-info`; `ReplyModal`, `LogReplyView` -> `button:log-reply`; `SetupWizardView`, `ValuesModal`, `RuleModal` -> `setup`; `_ConfirmDelete` -> `dj remove`; `_ConfirmCancelEvent` -> `cancel event`; `ApplyChangesView` -> the key of the command that opened it plus `schedule apply` (the view stores the opening key; `setup` includes applying).
- `PosterService.vote` and `new_background` call the poster right check; `is_approved(votes, is_admin)`, `_review_text` and `state_for` keep counting stored votes by current admin membership.
- Static guard test: `is_admin(` may appear only in `bot/context.py`, `bot/services/admin_registry.py`, `bot/services/admin_management.py`, `admin_command_check` and the poster vote counting; a new gate must use `require_right`.

- [ ] **Step 1: Write the failing tests**: for each mapped class a blocked admin is refused at click time even though the view was created while allowed; an allowed admin and an owner work; `ApplyChangesView` needs both keys; a poster block by an admin whose poster right is switched off later still counts; a vote or new-background press is refused without the right; the idle DM goes only to owners and admins with `setup`; `test_every_view_and_modal_is_classified` and `test_admin_views_check_the_admin_list` in `tests/test_security_guard.py` use `BUTTON_RIGHTS` as the one list; the static `is_admin(` allowlist test; existing tests with real registries use `allow_all`.
- [ ] **Step 2-4:** run (FAIL), implement, run `uv run pytest tests/ui tests/cogs tests/poster tests/services tests/test_security_guard.py tests/test_main.py -q` (PASS).
- [ ] **Step 5: Commit** `feat: enforce admin rights on buttons and poster actions`.

### Task 6: Admin page, upgrade notices, restore notice

**Files:**
- Create: `bot/web/admin_rights_page.py`, `tests/web/test_admin_rights_routes.py`
- Modify: `bot/web/app.py` (routes), `bot/web/service.py`, `bot/web/pages.py` (`_admin_row` Edit link and "Custom" or "Uses defaults" tag), `bot/web/overview.py` (`render_admins`: defaults tile under the list, copy "commands switched on for them"), `bot/web/static/admin-forms.js` (group shortcuts), `bot/main.py` (startup attention entry), `bot/backup/restore.py` (reset notice), `tests/web/test_app.py` fakes, `tests/test_security_guard.py`, `tests/pg/test_backup.py`

**Interfaces:**
- Consumes: `registry.defaults()/custom()/set_defaults()/set_custom()/clear_custom()`, `GROUPS`, `rights_version()`.
- Produces routes: `GET /admins/rights?id=<id>` (the edit page for an added admin; owners and unknown ids get the existing message), `POST /admins/rights` (full set from the multi-valued field `right` carrying right keys, a hidden `version`; keys not in `RIGHT_KEYS` are ignored, unchecked means off; a version mismatch is refused with "The page is out of date, reload it"; `set_custom` returning False answers "That admin was removed"), `POST /admins/rights/reset` ("Use defaults"), `POST /admins/rights/defaults` (same field and version rules for the defaults tile). Each: login, CSRF, maintenance refusal, admin log entry, redirect with a message.
- Produces `render_admin_rights(...)` and `render_defaults_tile(...)`: grouped shared `toggle()` switches, sensitive rights marked with their `includes` hint, rights with no stored default tagged "new", edit page marks switches that differ from the defaults, "Use defaults", Save at the right, "all on" and "all off" per group as `hidden` buttons that the shared script reveals (the page still works without JavaScript).
- Startup: once at ready, if any right key has no stored default, one admin-log attention entry names them and says new commands are off for admins until switched on. After `_load_old_revision` (older-revision restore) one attention entry says the rights were reset to all on and should be reviewed.

- [ ] **Step 1: Write the failing tests**: the admin list shows an Edit link per added admin and none for owners; the edit page renders a switch for every right (parametrised over `RIGHTS`, so a new right fails until shown) with its saved state; saving stores the full explicit set; a stale `version` is refused and stores nothing; saving for a removed admin is refused and writes no rows; "Use defaults" clears; the defaults tile saves and an admin without a custom set sees the change; CSRF and login are required, maintenance refuses, an unknown id is refused; the log gets an entry; hostile text is escaped; no inline script and no new script file; the startup notice names rights without a stored default and stays quiet otherwise; a pg test for the older-revision restore path posts the reset notice. Check the page in the mock admin server (`output/mock-admin/serve.py`, restart it) with a screenshot.
- [ ] **Step 2-4:** run (FAIL), implement, run `uv run pytest tests/web tests/test_security_guard.py tests/test_main.py -q` and the pg tests (PASS).
- [ ] **Step 5: Commit** `feat: admin page for per-admin rights and default rights`.

### Task 7: Finalise

**Files:**
- Modify: `docs/developer-guide.md` (the standing rule and how to add or rename a right), `docs/user-guide.md`, `CHANGELOG.md`, `README.md`, the workspace `CLAUDE.md` (outside the git repo) and memory, screenshots if a rights page shot fits

- [ ] **Step 1:** Write the standing rule where the repository carries it (developer guide and the coverage tests' failure messages) and in the workspace `CLAUDE.md` and memory: every new command, button and every change to a command must check whether the admin rights list (`bot/services/admin_rights.py`) needs a change (new right, group, default, owner-only, rename) and whether every existing right still applies and works; `tests/test_admin_rights_coverage.py` must pass. A rename needs a migration (or a rename map) for both tables; a new right needs no migration (missing means off).
- [ ] **Step 2:** Document the feature (user guide: giving an admin rights, defaults, owners always everything, `/admins` owner-only, new commands start off, an older-backup restore resets rights; developer guide; CHANGELOG; README bullet; screenshot).
- [ ] **Step 3:** Full validation: `uv run ruff check .`, `uv run pyright bot`, `uv run pytest`, the full pg suite once, `scripts/smoke-container.sh`, secret scan of the diff.
- [ ] **Step 4: Commit** `docs: per-admin rights`, then merge and push as the user authorised for finished work.
