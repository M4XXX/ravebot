# Admin Page Reorganisation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A clean landing page (warnings, server panel with permissions, clickable tiles), own pages for Admins, Data & backup, Notion sync and Add a DJ, labelled form fields with live checks, and stream link checks that warn instead of refusing.

**Architecture:** Server-rendered aiohttp pages as today. New page renderers live in a new module; routes stay registered in `create_app`. One shared static script (`admin-forms.js`) adds live checks, clear buttons, counters and the DJ search to every page; one page script (`dj-add.js`) drives the Discord check and the two DJ previews. Every page keeps working without JavaScript.

**Tech Stack:** Python 3.13, aiohttp, disnake, Pillow (poster renderer), plain JavaScript, pytest, Playwright for the browser check.

**Spec:** `docs/superpowers/specs/2026-11-30-poster-editor-and-admin-pages-design.md`, Part B (B1–B8). Mockup: `docs/superpowers/specs/2026-11-30-admin-pages-mockup.html` (look and texts).

## Global Constraints

- Login, CSRF and maintenance behaviour unchanged; moved forms keep their routes; only the showing page and redirect targets change.
- No inline script, no `on*` attributes; tiles are `<a>` blocks.
- CSP on every admin page: today's policy plus `script-src 'self'; connect-src 'self'; img-src 'self' blob: https://cdn.discordapp.com` (the current `POSTER_CSP`), so one policy for all pages.
- Helper texts say "max. N characters", never "up to N".
- Stream links: required and max. 500 characters are refusals; everything else is an amber warning and the link is saved as typed (with today's "no scheme → `https://` prepended" rule). Warning texts: "Not a Twitch, YouTube or VRCDN link. It is saved as typed." and "This does not look like a link (spaces or nothing after the scheme). It is saved as typed."
- Permission lines fit one line; "Manage messages · delete duplicated messages"; a missing per-channel permission names the channel in the line's `title` tooltip.
- New routes appear in `tests/test_security_guard.py`; new endpoints behind login and CSRF; writing ones refuse during maintenance.
- Phone width: tiles and the permission list become one column.
- Commits authored as the configured git user, no AI attribution lines. Branch `feat/event-posters`, no push.

## Review Focus

1. A stream link like `my stream` saved through `/dj` command, admin page and Notion intake → saved as typed with a warning, never refused (Task 1).
2. Bot not on a server / no channels configured → landing page renders, permission list shows only what can be checked, no 500 (Task 2).
3. Check button with an ID of a deleted Discord account or during a Discord outage → readable result, page still saves (Task 5).
4. DJ search with characters like `<`, `%`, `"` → no injection, server `?q=` fallback escapes (Task 4).
5. Every moved action (remove admin, sync actions, restore) → lands back on its new page, not on `/` (Task 3).

## File Structure

| File | Responsibility |
|---|---|
| `bot/services/dj_validation.py` | `check_link` returns warnings |
| `bot/services/dj_admin.py`, `bot/sync/intake.py`, `bot/web/*` | callers of the link check |
| `bot/web/overview.py` (new) | landing page data (tiles, warnings, permissions) and render functions for `/`, `/admins`, `/data`, `/sync` |
| `bot/web/pages.py` | DJ list and add pages, field helpers with label + helper |
| `bot/web/dj_add.py` (new) | Check and preview endpoints for the add page |
| `bot/web/app.py` | routes, redirects, single CSP |
| `bot/web/static/admin-forms.js` (new) | live checks, ×, counters, password toggle, DJ search |
| `bot/web/static/dj-add.js` (new) | Check button, poster and Discord previews |

---

### Task 1: Stream link check warns instead of refusing

**Files:** Modify `bot/services/dj_validation.py`, `bot/services/dj_admin.py`, `bot/sync/intake.py`, the admin page DJ handlers in `bot/web/app.py`, the `/dj` command replies; Test `tests/services/test_dj_validation.py`, existing tests of dj_admin, intake and DJ routes.

**Interfaces — Produces:**
- `@dataclass(frozen=True) class LinkCheck: value: str | None; error: str | None; warnings: tuple[str, ...] = ()` in `dj_validation.py`.
- `check_link(raw: str, label: str) -> LinkCheck`, `check_optional_link(raw: str | None) -> LinkCheck`.
- Refusals only: empty (`"The {label} is required."`) and longer than `MAX_LINK_LENGTH` (today's text). Warnings: the two texts from Global Constraints (host check uses `stream_link_ok`).
- `DjResult` gains `warnings: tuple[str, ...] = ()`; add and edit pass link warnings through; the admin page shows them as an amber notice after saving; `/dj` command replies append them; intake saves and ignores them.

- [ ] **Step 1: Failing tests**: `check_link("my stream", "stream link")` → value `"https://my stream"`, no error, 1 warning; `check_link("mixcloud.com/x", …)` → host warning; `check_link("twitch.tv/a", …)` → no warnings, value `"https://twitch.tv/a"`; `check_link("rtmp://host/live", …)` → kept, host warning; empty → error; 501 chars → error. Update existing tests that expected refusals for spaces/missing host to expect warnings.
- [ ] **Step 2: Run** `uv run pytest -q tests/services tests/sync tests/web/test_dj_routes.py` → FAIL.
- [ ] **Step 3: Implement** and update all callers listed above.
- [ ] **Step 4: Run** the full suite `uv run pytest -q` → PASS.
- [ ] **Step 5: Commit** `feat: stream link checks warn and save the link as typed`

### Task 2: Landing page

**Files:** Create `bot/web/overview.py`; Modify `bot/web/app.py` (`get_index`, single CSP), `bot/web/pages.py` (remove the moved cards from `render_dashboard` or replace it); Test `tests/web/test_overview.py` (new), `tests/web/test_app.py`.

**Interfaces — Produces:**
- `@dataclass(frozen=True) class Tile: title: str; href: str; status: str; dot: str | None  # "on" | "off" | "warn" | None`
- `@dataclass(frozen=True) class Alert: text: str; href: str; link_text: str`
- `@dataclass(frozen=True) class Permission: name: str; purpose: str; ok: bool; missing_in: tuple[str, ...]`
- `def check_permissions(guild, settings) -> list[Permission]` — pure function over a guild object and the configured channel ids (DJ/booking channel, DJ management channel, announcement channel, poster image channel; each only when set). Lines and purposes exactly: View channels · see channels; Send messages · menus, lineups; Embed links · lineup cards; Attach files · posters (announcement channel, only when posters are on); Read history · poster images (poster channel); Manage messages · delete duplicated messages (management channel); Members access · find DJs (from `bot.intents.members`).
- `def render_overview(server, permissions, tiles, alerts, csrf, message) -> str`.
- Tiles and status lines as spec B1 item 4; Notion tile hidden by the same condition that hides the Notion cards today. Warnings: Notion databases not found, Notion import not run, open sync conflicts/warnings (count), last sync error — each linking to `/sync` (Notion recreate warning links to `/notion/recreate`).
- `SECURITY_HEADERS["Content-Security-Policy"]` becomes the poster policy; `POSTER_CSP` and its per-path branch go away.

- [ ] **Step 1: Failing tests**: landing page contains the server name, ID and icon; permission lines (✓/✗) with a ✗ line carrying `title="Missing in #name"`; 8 tiles (7 without Notion) each an `<a class="tile" href=…>`; no "Add an admin" form and no backup buttons on `/`; a warning bar for open conflicts links to `/sync`; bot not on a server → "The bot is not on a server yet." and no permission list; CSP header of `/` and `/djs` contains `script-src 'self'`. `check_permissions` unit tests with fake guild/channel objects (missing manage_messages in the management channel → ✗ with channel name; unset channel → line skipped or ✓ for server-wide ones).
- [ ] **Step 2: Run** `uv run pytest -q tests/web` → FAIL. **Step 3: Implement** (CSS for tiles, permission grid two columns, one column under 560 px, per the mockup). **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat: landing page with tiles, warnings and the bot's permissions`

### Task 3: Admins, Data & backup and Notion sync pages

**Files:** Modify `bot/web/overview.py`, `bot/web/app.py`, `tests/test_security_guard.py`; Test `tests/web/test_overview.py`, existing admin/backup/sync route tests.

**Interfaces — Produces:** routes `GET /admins`, `GET /data`, `GET /sync`; render functions `render_admins(rows, csrf, message)`, `render_data(sync, csrf, message)`, `render_sync(sync, csrf, message)`. Redirect targets: admin add/remove → `/admins`; backup restore confirmation Cancel and result → `/data`; every `/sync/*` action → `/sync`; Notion recreate → `/sync`. Each page starts with `<a class="back" href="/">← Back to the overview</a>`. Texts: Admins (Add first, then list), Data (three cards), Sync (explanation card first) as in the mockup and spec B2–B4.

- [ ] **Step 1: Failing tests**: each page requires login; `/admins` shows the add form before the list; adding an admin redirects to `/admins`; `/data` has download and restore buttons and the "what a backup holds" text; restore Cancel links to `/data`; `/sync` shows the explanation and open issues; a sync issue action redirects to `/sync`; guard test lists the three routes.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat: admins, data and Notion sync pages`

### Task 4: DJ list and Add a DJ page

**Files:** Modify `bot/web/pages.py` (`render_djs`, new `render_dj_add`, field helper), `bot/web/app.py` (`GET /djs` with `q`, `GET /djs/add`, `POST /djs/add` re-renders `/djs/add` on errors, redirects to `/djs` on success); Test `tests/web/test_dj_routes.py`.

**Interfaces — Produces:**
- `render_djs(rows, csrf, message, query: str = "")`: "+ Add a DJ" tile linking to `/djs/add`; search form `GET /djs` with `<input name="q" data-filter="dj-list">`; list rows carry `data-name` (lower-cased DJ name) for the live filter; helper line "N of M DJs match" (`<small data-filter-count>`).
- `render_dj_add(csrf, message, values, checks: dict | None = None)`: fields with labels and helpers (B6), the Check button (`<button type="button" data-dj-check>`), result box, poster preview `<img data-dj-poster>`, Discord preview container `<div data-dj-discord>`, and the page script `<script src="/static/dj-add.js" defer>`.
- `def labeled_input(name, label, value, *, helper="", required=False, maxlength=None, kind="text", check=None, clear=False) -> str` in `pages.py`: label above, input with `data-check="<rule>"` and `data-clear` attributes for the shared script, helper `<small data-helper>` below. Rules used: `required`, `maxlen`, `digits:17-20`, `digits`, `int:LOW-HIGH`, `hhmm`, `link`.

- [ ] **Step 1: Failing tests**: `/djs?q=or` lists only matching names and "2 of 3 DJs match"; `q` with `<script>` is escaped; `/djs` has no add form but a link to `/djs/add`; `/djs/add` shows labelled fields with "max. 80 characters"; a refused add re-renders `/djs/add` with typed values; success redirects to `/djs`; a link warning from Task 1 appears as amber notice on `/djs`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat: DJ search and a separate Add a DJ page`

### Task 5: Discord check and DJ previews

**Files:** Create `bot/web/dj_add.py`, `bot/web/static/dj-add.js`; Modify `bot/web/app.py` (routes, static file), `tests/test_security_guard.py`; Test `tests/web/test_dj_add.py` (new).

**Interfaces — Produces:**
- `POST /djs/check` (field `discord_id`) → JSON `{"state": "member"|"not_member"|"unknown"|"guest"|"invalid", "name": str|None, "avatar": str|None, "sees_channel": bool|None, "will_be": "Discord DJ"|"Guest", "text": str}`. "member": found on the server; `sees_channel` from the DJ management channel permissions; "not_member": user exists but not on the server; "unknown": no such user or lookup failed (text says which). Uses the existing user lookup in `bot/web/service.py` (`describe`).
- `POST /djs/preview/poster` (multipart: `name`, optional `logo`) → `image/jpeg`: stored template (default if none), sample event with three slots, the new DJ in slot 2 between sample DJs 1 and 3; logo processed like a DJ logo (same limits; unusable → 400 with the DJ logo error text); rendered through the poster preview lock in a thread; works with posters switched off. Errors → 400 text.
- Discord preview: built in `dj-add.js` from the page (event title "Sample Night", date line, Slot | DJ columns 21:00/22:00/23:00, new DJ highlighted) with `textContent` only — no endpoint.
- `dj-add.js`: Check button → POST with CSRF, renders the result box; name/logo changes → debounced 500 ms poster preview request (one in flight, newest wins).

- [ ] **Step 1: Failing tests**: check requires login and CSRF; a member returns `member` with name and `will_be` "Discord DJ"; a member who cannot see the management channel → `sees_channel: false`, still "Discord DJ"; empty id → `guest`; non-digits → `invalid`; lookup exception → `unknown` with text; poster preview returns a 1080x1920 JPEG; an unusable or oversized logo → 400 with the DJ logo error text; during maintenance the preview still answers (read-only) and check still answers; guard test lists both routes.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat: Discord check and poster and Discord previews when adding a DJ`

### Task 6: Labelled fields and live checks on every page

**Files:** Create `bot/web/static/admin-forms.js`; Modify `bot/web/pages.py`, `bot/web/schedule_page.py`, `bot/web/poster_page.py` (settings/upload forms only; the poster editor keeps its own fields) and the page shell (`_page`) to load the script; Test `tests/web/test_pages.py` + route tests.

Per-field behaviour is the table in spec B6 (label above, helper below; ✓ / red ! / amber ! trailing icons; × clear on text fields marked `data-clear`; counters "n / max" on Note and Template text; password show/hide; DJ list live filter on `data-filter`). The script reads only `data-*` attributes; it never builds HTML from strings; the server stays authoritative.

- [ ] **Step 1: Failing tests**: every visible `<input>`/`<textarea>`/`<select>` on each admin page has a `<label>` (or `<span>` label inside a label element) with text; no page has inline script or `on*` attributes; every page loads `/static/admin-forms.js`; `GET /static/admin-forms.js` requires login and is JavaScript; no helper text contains "up to"; script contains no `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`document.write`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Browser check** (throwaway launcher with test fakes in the scratchpad, never committed): landing tiles clickable and lit on hover/focus, permission list two columns and one column at 390 px width; Admins/Data/Sync pages and back links; DJ search filters while typing and × clears it; Add a DJ: name ✓, stream link without scheme shows "Saved as https://…", `my stream` shows the amber warning and saves; Check button states; poster preview updates after typing a name and picking a logo; Discord preview highlights the name; login password toggle; Note counter. No console or CSP errors. Screenshots to the scratchpad.
- [ ] **Step 6: Commit** `feat: labelled fields with live checks on the admin page`

### Task 7: Documentation and verification

**Files:** `docs/user-guide.md` (admin page chapter), `docs/developer-guide.md` (pages, routes, scripts, CSP, link check contract), `CHANGELOG.md`.

- [ ] Document the landing page, the new pages, the DJ add flow, field checks, and that stream link problems are warnings.
- [ ] Run `uv run pytest -q`, `uv run ruff check bot tests`, `uv run pyright bot` (no new errors vs. 129), `scripts/smoke-container.sh` (podman) → all pass.
- [ ] Commit `docs: admin page reorganisation`
