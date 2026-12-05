# Per-admin command rights Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The owner switches individual Discord commands and admin buttons on and off per added admin, with default rights that uncustomised admins follow live.

**Architecture:** One registry module (`bot/services/admin_rights.py`) lists every right (36 slash command leaves plus button-only rights) and resolves "may this person do this". Rights live in Postgres (defaults table, per-admin table), are cached in `AdminRegistry`, and are enforced in the one shared command check, in autocompletes and in every admin-gated button, modal and view. The owner edits them on the admin page (`/admins`).

**Tech Stack:** Python, disnake, aiohttp (string-built HTML), asyncpg, alembic, pytest.

**Spec:** `docs/superpowers/specs/2026-12-05-admin-permissions-design.md`

## Global Constraints

- Owners (`ADMIN_USER_IDS`) are never restricted; only the owner changes rights, on the admin page.
- A right's key is the leaf command's `qualified_name` (for example `schedule rule add`), or `button:<name>` for a button-only right. disnake runs the cog check on every nesting level, so enforcement must resolve the leaf and must not block a parent group on its own.
- A right with no stored value counts as off for admins (with and without custom settings). Owners are unaffected.
- An admin with no stored custom set follows the current defaults live. Saving an admin's rights page stores the full explicit set for that admin (every right, on or off); "Use defaults" deletes it. Removing an admin deletes their rights.
- At rollout the defaults hold every right on. Refusal text is the existing "You don't have permission to use this command." (ephemeral, not logged).
- Saving rights, saving defaults and "Use defaults" write an admin log entry (existing admin log).
- Admin page: session and CSRF on every change, escaped output, per-path body limit, maintenance refusal. English text, no em dash, no inline script, scripts under `bot/web/static/`.
- Commits authored `M4XXX <44500247+M4XXX@users.noreply.github.com>`, no AI attribution; run `uv run ruff check .`, `uv run pyright bot` and the affected tests before each commit.

## Review Focus

- A right removed while an admin still holds an old button or open view: every check runs at click time, never at view creation.
- The rights cache is not loaded (database hiccup at start): admins fail closed (no rights), owners still work, loading is retried.
- Autocompletes run no cog check and leak DJ names and event ids: each must use the right of its own command.
- An admin is removed and added again: the old custom set must not come back (rows deleted on remove, also when removed by `/admins remove`).
- Poster votes: a vote counts only while the voter is an admin with the poster review right; removing the right stops its votes counting.

## File structure

- Create `bot/services/admin_rights.py`: `Right`, `RIGHTS`, `GROUPS`, `BUTTON_RIGHTS`, pure resolver.
- Create `migrations/versions/0029_admin_rights.py`, `bot/db/admin_rights.py`.
- Modify `bot/services/admin_registry.py`, `bot/context.py`: cache and `can`.
- Modify `bot/cogs/admin.py`, `bot/cogs/setup.py`, `bot/cogs/admins_cog.py`, `bot/cogs/schedule_cog.py`, autocompletes, `bot/ui/*.py`, `bot/services/posters.py`, `bot/poster/rules.py`: enforcement.
- Create `bot/web/admin_rights_page.py`, `bot/web/static/admin-rights.js`; modify `bot/web/app.py`, `bot/web/service.py`, `bot/web/overview.py`: admin page.
- Tests: `tests/services/test_admin_rights.py`, `tests/db/test_admin_rights.py`, `tests/pg/test_admin_rights.py`, `tests/test_admin_rights_coverage.py`, `tests/web/test_admin_rights_routes.py`, extend `tests/test_security_guard.py`.

---

### Task 1: Rights registry and the coverage test

**Files:**
- Create: `bot/services/admin_rights.py`, `tests/services/test_admin_rights.py`, `tests/test_admin_rights_coverage.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) class Right: key: str; label: str; group: str; kind: Literal["command","button"]`
- Produces: `RIGHTS: tuple[Right, ...]`, `GROUPS: tuple[tuple[str, tuple[Right, ...]], ...]` (display order: Setup, Schedule, Events, DJs, Posters, Announcements, Admins), `RIGHT_KEYS: frozenset[str]`, `BUTTON_RIGHTS: dict[str, str]` (view/modal class name to right key).
- Produces: `def resolve(*, is_owner: bool, is_admin: bool, custom: Mapping[str, bool] | None, defaults: Mapping[str, bool], key: str) -> bool`: owner True; non-admin False; admin with `custom` not None uses `custom.get(key, False)`; otherwise `defaults.get(key, False)`; unknown keys False for admins.

- [ ] **Step 1: Write the failing tests**

`tests/services/test_admin_rights.py`: `test_resolve_owner_always_true`, `test_resolve_non_admin_false`, `test_custom_set_ignores_defaults`, `test_no_custom_follows_defaults`, `test_missing_value_is_off_even_with_custom_set`, `test_unknown_key_false_for_admin`, `test_every_right_has_a_label_and_a_known_group`, `test_keys_are_unique`.

`tests/test_admin_rights_coverage.py` (reuse `_cog_classes`, `_build`, `_ctx` from `tests/test_security_guard.py`): `test_every_slash_command_leaf_has_exactly_one_right` (walks every cog's `get_slash_commands()` children to the leaves, like the helper used while planning, and asserts the set of leaf `qualified_name`s equals the set of `kind == "command"` keys in `RIGHTS`, both directions, with a message naming the missing key and telling the author to add the right and a default), `test_every_button_right_is_used` (every `button:` right appears as a value in `BUTTON_RIGHTS`).

- [ ] **Step 2: Run them** (`uv run pytest tests/services/test_admin_rights.py tests/test_admin_rights_coverage.py -q`), expected FAIL (module missing).

- [ ] **Step 3: Implement `bot/services/admin_rights.py`.** Command rights: the 36 leaves `config show, create event, edit event, post lineup update, book dj slot, cancel dj slot, cancel event, automatic dj booking, list all djs, dj add, dj edit, dj remove, admins add, admins remove, admins list, announcements show/channel/general/start/publish/poster/rule add/rule edit/rule remove, poster show/enable/disable/channel, schedule show/default/apply/rule add/rule edit/rule remove, setup`. Button-only rights: `button:poster-review` (accept, block, new background), `button:lineup-info` ("Send me more information" on the management lineup), `button:log-reply` (log reply view and modal). Group by first word (`setup`, `schedule`, `poster`/`announcements` shown as Posters and Announcements, `admins`, DJs = `book dj slot, cancel dj slot, dj *, list all djs, automatic dj booking`, Events = `create event, edit event, cancel event, post lineup update, config show`). Plain labels, for example "Change an event: genre, location, note".

- [ ] **Step 4: Run the tests**, expected PASS.

- [ ] **Step 5: Commit** `feat: admin rights registry and coverage test`.

### Task 2: Storage and migration

**Files:**
- Create: `migrations/versions/0029_admin_rights.py`, `bot/db/admin_rights.py`, `tests/db/test_admin_rights.py`, `tests/pg/test_admin_rights.py`, `tests/test_migration_0029.py`
- Modify: `bot/db/web_admins.py` (`remove_web_admin` also deletes the admin's rights, in one transaction), `tests/db/test_web_admins.py`

**Interfaces:**
- Produces tables `admin_right_defaults(right_key TEXT PRIMARY KEY, allowed BOOLEAN NOT NULL)` and `admin_rights(discord_user_id BIGINT NOT NULL, right_key TEXT NOT NULL, allowed BOOLEAN NOT NULL, PRIMARY KEY (discord_user_id, right_key))`. The migration inserts every right of `RIGHTS` as allowed into the defaults (rollout: all on); the keys are written as literals in the migration, not imported.
- Produces `async def load_defaults(db) -> dict[str, bool]`, `async def save_defaults(db, values: Mapping[str, bool]) -> None` (replace in one transaction), `async def load_custom(db) -> dict[int, dict[str, bool]]`, `async def save_custom(db, user_id: int, values: Mapping[str, bool]) -> None` (replace), `async def clear_custom(db, user_id: int) -> None`.

- [ ] **Step 1: Write the failing tests**: db fakes in the style of `tests/db/test_web_admins.py`; a pg test that saves defaults and a custom set, reloads them, clears, and that `remove_web_admin` deletes that admin's rights (`tests/pg/test_admin_rights.py`); `tests/test_migration_0029.py` like `tests/test_migration_0028.py` (upgrade creates both tables and fills the defaults with every key allowed; downgrade drops them).
- [ ] **Step 2: Run them**, expected FAIL.
- [ ] **Step 3: Implement** the migration (revision `0029`, down `0028`) and the repository; `remove_web_admin` deletes from `admin_rights` too.
- [ ] **Step 4: Run** the unit tests and `RAVEBOT_TEST_POSTGRES_URL=... uv run pytest tests/pg/test_admin_rights.py tests/pg/test_postgres.py -q` against the throwaway podman Postgres, expected PASS.
- [ ] **Step 5: Commit** `feat: store admin rights and defaults`.

### Task 3: Registry cache and `ctx.can`

**Files:**
- Modify: `bot/services/admin_registry.py`, `bot/context.py`, `tests/services/test_admin_registry.py`, `tests/test_context.py`

**Interfaces:**
- Consumes: Task 1 `resolve`, `RIGHT_KEYS`; Task 2 repository.
- Produces on `AdminRegistry`: `def can(self, user_id: int, key: str) -> bool` (sync, from the cache; owners True; not loaded means admins False), `async def set_defaults(values)`, `async def set_custom(user_id, values)`, `async def clear_custom(user_id)`, `def defaults(self) -> dict[str, bool]`, `def custom(self, user_id: int) -> dict[str, bool] | None`; `load()` also loads defaults and customs; `remove` also drops the cached custom set.
- Produces `BotContext.can(self, user_id: int, key: str) -> bool`: with a registry, `registry.can`; without one (tests, env only), owners from `config.admin_user_ids` True, others False.

- [ ] **Step 1: Write the failing tests**: owner always True, not-loaded admin False and owner True, custom beats defaults, `set_defaults` is live for an admin without a custom set, `clear_custom` returns the admin to the defaults, removing and re-adding an admin has no old custom set, an empty `ctx.admins` falls back to env owners.
- [ ] **Step 2-4:** run (FAIL), implement, run (PASS). The registry keeps writes under its existing lock.
- [ ] **Step 5: Commit** `feat: cache admin rights in the registry`.

### Task 4: Enforce commands and autocompletes

**Files:**
- Modify: `bot/cogs/admin.py` (`admin_command_check`, autocompletes at the two `is_admin` calls in the cog), `bot/cogs/setup.py`, `bot/cogs/admins_cog.py`, `bot/cogs/schedule_cog.py` (`_active_admin`), `tests/cogs/test_admin.py`, `tests/cogs/test_admins_cog.py`, `tests/cogs/test_schedule_cog.py`, `tests/test_admin_rights_coverage.py`, `tests/test_security_guard.py`

**Interfaces:**
- Consumes: `ctx.can(user_id, key)`.
- Produces: `async def admin_command_check(ctx, inter)` unchanged signature; after the existing server, home and admin checks it resolves the leaf key from `inter.application_command.qualified_name` and returns False (the existing permission denial answers) when `ctx.can` is False. A parent group name (a key that has child rights but is no right itself) passes this step so the child's own check decides; `setup.py` and `admins_cog.py` call the same helper (admins keep their extra owner check).
- Autocompletes of `edit event`, `cancel event`, `book dj slot`, `cancel dj slot`, `dj edit`, `dj remove` and the schedule rule commands return `[]` when the user lacks the right of their own command.

- [ ] **Step 1: Write the failing tests**: for every command right, an admin with that right off is refused and one with it on passes (parametrised from `RIGHTS`, using the cogs and a fake `inter` whose `application_command.qualified_name` is the key); an owner passes all; an admin passes a parent group; the denial text is the existing one; each autocomplete returns `[]` for a blocked admin and values for an allowed one; a right missing from the stored defaults blocks.
- [ ] **Step 2-4:** run (FAIL), implement, run `uv run pytest tests/cogs tests/test_security_guard.py tests/test_admin_rights_coverage.py -q` (PASS).
- [ ] **Step 5: Commit** `feat: enforce admin rights on commands and autocompletes`.

### Task 5: Enforce buttons, modals and poster votes

**Files:**
- Modify: `bot/ui/poster_review.py`, `bot/ui/management_lineup.py`, `bot/ui/log_reply.py`, `bot/ui/schedule_views.py`, `bot/ui/setup_wizard.py` (three `is_admin` sites), `bot/cogs/admin.py` (`_ConfirmDelete`, `_ConfirmCancelEvent`), `bot/services/posters.py` (vote, new background, review text), `bot/poster/rules.py`, their tests, `tests/test_security_guard.py`

**Interfaces:**
- Consumes: `ctx.can`, `BUTTON_RIGHTS`. Mapping: `PosterReviewView`, accept/block/new background -> `button:poster-review`; `ManagementInfoView` -> `button:lineup-info`; `ReplyModal`, `LogReplyView` -> `button:log-reply`; `ApplyChangesView` -> `schedule apply`; `SetupWizardView`, `ValuesModal` -> `setup`; `_ConfirmDelete` -> `dj remove`; `_ConfirmCancelEvent` -> `cancel event`.
- `is_approved(votes, is_admin)` keeps its signature; callers pass `lambda a: ctx.can(a, "button:poster-review")`. The same predicate builds the accepted and blocked lists in `_review_text`.
- Every check runs at click or submit time and answers with the view's existing admin-only text.

- [ ] **Step 1: Write the failing tests**: for each mapped class, a blocked admin is refused at click time even though the view was created while allowed; an allowed admin works; an owner works; a vote by an admin whose poster right was switched off afterwards no longer counts (`is_approved` and the review text); `test_every_view_and_modal_is_classified` in `tests/test_security_guard.py` also asserts every admin-gated view or modal class appears in `BUTTON_RIGHTS`.
- [ ] **Step 2-4:** run (FAIL), implement, run `uv run pytest tests/ui tests/cogs tests/poster tests/services tests/test_security_guard.py -q` (PASS).
- [ ] **Step 5: Commit** `feat: enforce admin rights on buttons and poster votes`.

### Task 6: Admin page: Edit button, rights page, defaults tile

**Files:**
- Create: `bot/web/admin_rights_page.py`, `bot/web/static/admin-rights.js`, `tests/web/test_admin_rights_routes.py`
- Modify: `bot/web/app.py` (routes, static route), `bot/web/service.py` (`AdminPageService` methods), `bot/web/overview.py` (`_admin_row` Edit button and "Custom"/"Uses defaults" tag, defaults tile under the admin list in `render_admins`), `tests/web/test_app.py` fakes, `tests/test_security_guard.py` (route list), `tests/web/test_pages.py` if its page lists need the new page

**Interfaces:**
- Consumes: `registry.defaults()/custom()/set_defaults()/set_custom()/clear_custom()`, `GROUPS`.
- Produces routes: `GET /admins/rights?id=<id>` (the edit page for an added admin; owners and unknown ids get the existing "not an added admin" message), `POST /admins/rights` (save the full set: every right key as a switch field `r_<index>`, unchecked means off), `POST /admins/rights/reset` ("Use defaults"), `POST /admins/rights/defaults` (save the defaults tile). Each: login, CSRF, maintenance refusal, admin log entry, redirect with a result message.
- Produces `render_admin_rights(row, groups, values, defaults, csrf, message)` and `render_defaults_tile(groups, defaults, csrf)`: grouped switches (the shared `toggle()`), per-group "all on" / "all off" buttons wired by `admin-rights.js`, switches that differ from the defaults marked "custom" on the edit page, "Use defaults" button, Save at the right.
- Field names carry the index into `RIGHTS` (not the key), so an unknown field is ignored and a missing one counts as off.

- [ ] **Step 1: Write the failing tests**: the admin list shows an Edit link per added admin and none for owners; the edit page renders a switch for every right in `RIGHTS` (parametrised, so a new right fails until shown) with the saved state; saving stores the full explicit set and the page marks differences; "Use defaults" clears; the defaults tile saves and an admin without a custom set sees the change; CSRF and login are required, maintenance refuses, an unknown admin id is refused; the log gets an entry; hostile text in names is escaped; `admin-rights.js` is served and the page loads it with no inline script.
- [ ] **Step 2-4:** run (FAIL), implement, run `uv run pytest tests/web tests/test_security_guard.py -q` (PASS). Check the page in the mock admin server (`output/mock-admin/serve.py`, restart it) with a screenshot.
- [ ] **Step 5: Commit** `feat: admin page for per-admin rights and default rights`.

### Task 7: Finalise

**Files:**
- Modify: `CLAUDE.md` (project, repository root of `DiscordRaveBot`), memory entry, `CHANGELOG.md`, `README.md`, `docs/user-guide.md`, `docs/developer-guide.md`, `docs/assets/render.sh` and `docs/assets/src/render_admin_page.py` if a screenshot is added

- [ ] **Step 1:** Add to the project `CLAUDE.md` and to memory the standing rule: every new command, button and every change to a command must check whether the admin rights list (`bot/services/admin_rights.py`) needs a change (new right, group, default value) and whether every existing right still applies and works; `tests/test_admin_rights_coverage.py` must pass.
- [ ] **Step 2:** Document the feature (user guide: how to give an admin rights, defaults, owner always everything, new commands start off; developer guide: how to add a right; CHANGELOG; README bullet; screenshot of the rights page if it fits the existing set).
- [ ] **Step 3:** Run full validation: `uv run ruff check .`, `uv run pyright bot`, `uv run pytest`, the full pg suite once, `scripts/smoke-container.sh`, secret scan of the diff.
- [ ] **Step 4: Commit** `docs: per-admin rights`, then merge and push as the user authorised for finished work.
