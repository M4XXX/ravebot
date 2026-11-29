# Event Posters, Part 1: Engine Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The bot renders one poster per fully booked event with the default template, gets it approved in the DJ management channel and attaches approved posters to announcements.

**Architecture:** A pure Pillow renderer (`bot/poster/`) is fed by a reconcile service that compares a content digest per event with the newest stored poster version. Votes live in Postgres; the announcement service asks one pure function which poster a message must show. Part 2 (`2026-11-29-event-posters-2-editor.md`) adds the drag and drop editor; until then the default template applies.

**Tech Stack:** Python 3.13, disnake 2.12, asyncpg, Alembic, Pillow, fontTools (new), pytest.

**Spec:** `docs/superpowers/specs/2026-11-29-event-poster-design.md`

## Global Constraints

- Feature is off by default; nothing changes for servers that do not enable it.
- Canvas 1080 x 1920, JPEG quality 92. Two columns above 8 DJs by default.
- Ethnocentric must not be added to the repository. Only OFL fonts, each with its licence text.
- Approved = at least one accept and no block, counting current bot admins (`ctx.is_admin`) only.
- A poster failure never delays or prevents an announcement or any other feature.
- Rendering and image decoding run in `asyncio.to_thread`, one at a time.
- Background limits: PNG/JPEG, 20 MB, 36 megapixels.
- Rendered images and background copies of ended events are removed after 7 days.
- All user-visible Discord texts go in `bot/ui/texts.py`; no em dash (`tests/test_no_em_dash.py`).
- Before each commit: `uv run pytest -q` and `uv run ruff check .` pass.
- Work on branch `feat/event-posters`. Commit as `M4XXX <44500247+M4XXX@users.noreply.github.com>`, no AI attribution lines.

## Review Focus

1. A DJ name in Japanese, with symbols or emoji, or 80 characters long: renders without error, never over a logo (Task 2).
2. A broken, huge or deleted background image: skipped, the next one is used, one log entry (Task 5).
3. Cancel and rebook within seconds: one new review message, not several (Task 6).
4. An admin removed from the admin list after blocking: the block no longer counts and announcements follow (Task 6, Task 8).
5. Message Content Intent enabled: DM and log handling behave as before; guild messages are not treated as DMs (Task 7).

## File Structure

| File | Responsibility |
|---|---|
| `bot/poster/template.py` | Template dataclasses, default layout, JSON, validation |
| `bot/poster/fonts.py`, `bot/poster/fonts/` | Font library with per-character fallback; font files and licences |
| `bot/poster/data.py` | Event to poster content, content digest, sample data |
| `bot/poster/render.py` | Pure renderer |
| `bot/db/posters.py` | All poster tables |
| `bot/poster/rules.py` | Pure approval, picture choice, background choice |
| `bot/services/poster_settings.py` | Switches, channel, requirements |
| `bot/services/poster_backgrounds.py` | Channel scan, download, selection |
| `bot/services/posters.py` | Reconcile, review messages, votes |
| `bot/ui/poster_review.py` | Persistent review buttons |
| `bot/cogs/poster_cog.py` | `/poster` commands, loop, listeners |

---

### Task 1: Template model

**Files:** Create `bot/poster/__init__.py`, `bot/poster/template.py`; Test `tests/poster/test_template.py`

**Interfaces — Produces:**
```python
CANVAS = (1080, 1920)
@dataclass(frozen=True) class Element:
    id: str; type: str   # title|date|subtitle|lineup|club_logo|qr|footer|text
    x: int; y: int; w: int; h: int
    enabled: bool = True; text: str = ""; font: str = "michroma"; color: str = "#FFFFFF"; size: int = 43
@dataclass(frozen=True) class LineupStyle:
    name_font: str = "michroma"; detail_font: str = "michroma"; max_name_size: int = 100
    show_genre: bool = True; show_logos: bool = True; logo_side: str = "right"; two_column_above: int = 8
@dataclass(frozen=True) class Template:
    elements: tuple[Element, ...]; lineup: LineupStyle = LineupStyle()
    darken: int = 20; outline: bool = True
    date_format: str = "weekday_dmy"; time_format: str = "24h"
def default_template() -> Template
def to_json(t: Template) -> str
def from_json(raw: str) -> Template          # raises TemplateError(str)
class TemplateError(ValueError)
```
Default boxes `(x, y, w, h, size)`: title `32,116,1016,90,75` text `{title}`; date `32,234,1016,52,43` text `{date} · {timezone}`; subtitle `32,314,1016,52,43` text `{location}`; lineup `32,422,1016,1018`; club_logo `32,1628,194,194`; qr `854,1628,194,194`; footer `32,1854,1016,50,36` text `Please use an optimized Avatar`.

Validation: 0 <= darken <= 90; size 8..300; box inside canvas with w,h >= 20; colour `#RRGGBB`; at most 10 `text` elements; exactly one element of every other type; unique ids; `logo_side` in left/right; `two_column_above` 1..100; `time_format` in `24h`,`12h`; `date_format` in `weekday_dmy`,`dmy`,`iso`; text up to 200 characters; unknown JSON keys rejected.

- [ ] Write tests: `test_default_template_boxes` (values above), `test_json_round_trip`, `test_rejects_out_of_range` (parametrized over each rule, `pytest.raises(TemplateError)`).
- [ ] Run `uv run pytest tests/poster/test_template.py -q`: FAIL (module missing).
- [ ] Implement.
- [ ] Run again: PASS. Commit `feat: poster template model`.

### Task 2: Fonts, poster data and renderer

**Files:** Create `bot/poster/fonts.py`, `bot/poster/fonts/*`, `bot/poster/data.py`, `bot/poster/render.py`; Modify `pyproject.toml`, `uv.lock`, `NOTICE`; Test `tests/poster/test_fonts.py`, `test_data.py`, `test_render.py`

**Interfaces — Consumes:** Task 1. **Produces:**
```python
class FontLibrary:
    def __init__(self, uploads: Mapping[str, bytes] | None = None) -> None
    def ids(self) -> list[str]                      # built-in ids first
    def digest(self, font_id: str) -> str
    def runs(self, text: str, font_id: str, size: int) -> list[tuple[str, ImageFont.FreeTypeFont]]
@dataclass(frozen=True) class SlotData: time: str; name: str; genre: str; logo: bytes | None
@dataclass(frozen=True) class PosterData: texts: dict[str, str]; slots: tuple[SlotData, ...]  # texts: element id -> filled text
def build_poster_data(event: EventInfo, names: Mapping[int, str], logos: Mapping[int, bytes], template: Template, zone: str) -> PosterData
def sample_data(count: int, template: Template) -> PosterData
def input_digest(data: PosterData, template: Template, assets: Mapping[str, bytes], fonts: FontLibrary) -> str
@dataclass(frozen=True) class Box: kind: str; x: int; y: int; w: int; h: int
def lineup_layout(count: int, element: Element, style: LineupStyle) -> LineupLayout   # row_h, name_size, detail_size, logo_size, columns, rows: tuple[Box, ...]
def render(data: PosterData, template: Template, background: bytes | None, assets: Mapping[str, bytes], fonts: FontLibrary) -> bytes
```
`assets` keys: `club_logo`, `qr`.

Fonts: add `fonttools` dependency (cmap lookup for fallback). Take from `github.com/google/fonts`: `ofl/michroma`, `ofl/orbitron`, `ofl/audiowide`, `ofl/russoone` (ids `michroma` default, `orbitron`, `audiowide`, `russo_one`) and the fallbacks `ofl/notosans`, `ofl/notosanssymbols2`, `ofl/notosansjp`, each folder's `OFL.txt` as `bot/poster/fonts/<id>.OFL.txt`. Verify each folder really is OFL before copying; stop and ask if one is not. Check `.gitignore` and `.dockerignore` do not exclude the files. An unknown font id uses `michroma`.

Placeholders: `{title}` = `texts.event_name(event)`, `{date}`, `{start_time}`, `{location}`, `{genre}`, `{notes}`, `{timezone}` (abbreviation), `{dj_count}`. Unknown ones stay as typed; separators left dangling by an empty value (` · `) are removed. Slot time from `event.slot_start(i)`: `21:00` or `9pm`/`9:30pm`.

Layout rules (`lineup_layout`): columns = 2 if count > `two_column_above` else 1; rows per column = ceil(count/columns); column gap 32; `row_h = min(h // rows, 230)`; block centred vertically; `detail = max(int(row_h*0.22), 7)`; `name = min(2*detail, max_name_size)`; `logo = row_h - 16`, at most 35% of column width; text width = column width - logo - 16 (full width without logos); columns fill top to bottom, left first.

Drawing: background cover-scaled and centred, else fill `#1a1a2e`; black layer at `darken`%; text centred in its box (lineup left aligned at the logo-free side), shrunk to fit width and height, names shrink down to the detail size and then end with `…`; names, title and subtitle emulate bold with a same-colour stroke of `max(1, size//40)`; with `outline` a black stroke of `max(1, size//18)` behind; club logo and QR fitted into their box (upscaling allowed), QR scaled with `Image.Resampling.NEAREST`; an undecodable logo is skipped.

- [ ] Write tests:
  - `test_runs_fall_back_per_character`: `runs("DJ ねこ", "michroma", 40)` has at least 2 runs and no run's font misses its characters.
  - `test_layout_counts`: with the default lineup box, `lineup_layout(4)` -> columns 1, row_h 230, name 100; `(8)` -> 1, 127, 54; `(9)` -> 2, 203, 88; `(20)` -> 2, 101, 44; count 1, 2 and 100 produce boxes inside the element.
  - `test_build_data_placeholders`: empty location gives empty subtitle; date text `Saturday 14.11.2026 · CET`; 12h format `9pm`.
  - `test_digest_changes_only_with_content`: changed name, logo, title, template colour change it; a changed note unused by the template does not.
  - `test_render_is_1080x1920_jpeg` (background and none).
  - `test_render_survives_hostile_input`: names `"ねこ🎧" `, `"X"*80`, a corrupt logo, 100 slots: no exception.
  - `test_long_name_does_not_enter_logo_area`: render white text on black with and without the long name; pixels in the logo column are identical.
- [ ] Run `uv run pytest tests/poster -q`: FAIL.
- [ ] Implement.
- [ ] PASS. Render `sample_data(6, default_template())` and `(20, …)` to the scratchpad and look at both images; fix overlaps. Commit `feat: poster renderer`.

### Task 3: Database

**Files:** Create `migrations/versions/0024_event_posters.py`, `bot/db/posters.py`; Modify `bot/db/announcements.py`, `bot/sync/botdata.py` (docstring: poster tables are not mirrored); Test `tests/test_migration_0024.py`, `tests/pg/test_posters_repo.py`

Tables:
- `poster_templates(guild_id BIGINT PK, template TEXT NOT NULL, updated_at TIMESTAMPTZ)`
- `poster_assets(id SERIAL PK, guild_id BIGINT, kind TEXT CHECK IN ('club_logo','qr','font'), name TEXT, data BYTEA)`; unique per guild for `club_logo` and `qr`
- `poster_backgrounds(attachment_id BIGINT PK, guild_id BIGINT, channel_id BIGINT, message_id BIGINT, posted_at TIMESTAMPTZ, state TEXT DEFAULT 'ok' CHECK IN ('ok','rejected','removed'), last_used_at TIMESTAMPTZ NULL)`
- `posters(id SERIAL PK, event_id TEXT, version INTEGER, digest TEXT, background_id BIGINT, background BYTEA NULL, image BYTEA NULL, review_channel_id BIGINT NULL, review_message_id BIGINT NULL, review_closed BOOLEAN DEFAULT false, created_at TIMESTAMPTZ DEFAULT now(), UNIQUE(event_id, version))`
- `poster_votes(poster_id INTEGER REFERENCES posters(id) ON DELETE CASCADE, admin_id BIGINT, vote TEXT CHECK IN ('accept','block'), voted_at TIMESTAMPTZ DEFAULT now(), PRIMARY KEY(poster_id, admin_id))`
- `announcement_posts` gains `with_poster BOOLEAN NOT NULL DEFAULT false`, `poster_id INTEGER NULL`

**Interfaces — Produces:** dataclasses `Poster` (all columns except the two blobs, plus `votes: dict[int, str]`) and `Background`; functions `latest_poster(pool, event_id)`, `get_poster(pool, poster_id)`, `get_poster_by_message(pool, message_id)`, `list_posters(pool, event_id)`, `create_poster(pool, event_id, digest, background_id, background, image) -> Poster` (version = previous + 1), `get_image(pool, poster_id) -> bytes | None`, `get_background_copy(pool, poster_id)`, `set_review_message(pool, poster_id, channel_id, message_id)`, `close_review(pool, poster_id)`, `set_vote(pool, poster_id, admin_id, vote)`, `purge_images(pool, event_ids)`, `upsert_background(pool, Background)`, `list_backgrounds(pool, guild_id)`, `set_background_state(pool, attachment_id, state)`, `mark_background_used(pool, attachment_id)`, `get_template(pool, guild_id) -> str | None`, `save_template(pool, guild_id, raw)`, `list_assets`, `put_asset(pool, guild_id, kind, name, data) -> int`, `delete_asset(pool, guild_id, asset_id)`. `AnnouncementPost` gains `with_poster: bool = False`, `poster_id: int | None = None`; `claim_post(..., with_poster: bool = False)`; `set_poster(pool, post_id, poster_id)`.

- [ ] Write the migration SQL test (pattern `tests/test_migration_0023.py`) and real-SQL repo tests: version numbering, vote overwrite, cascade, purge keeps rows.
- [ ] Run: FAIL. Implement. Run with a podman PostgreSQL (`RAVEBOT_TEST_POSTGRES_URL`): `uv run pytest tests/test_migration_0024.py tests/pg -q`: PASS.
- [ ] Commit `feat: poster tables`.

### Task 4: Pure rules and settings

**Files:** Create `bot/poster/rules.py`, `bot/services/poster_settings.py`; Test `tests/poster/test_rules.py`, `tests/services/test_poster_settings.py`

**Interfaces — Produces:**
```python
def is_approved(votes: Mapping[int, str], is_admin: Callable[[int], bool]) -> bool
@dataclass(frozen=True) class PosterState: id: int; approved: bool; fresh: bool   # fresh: digest matches the event now
def picture_for_new(latest: PosterState | None) -> int | None
def picture_for_edit(latest: PosterState | None, shown: PosterState | None) -> int | None
def choose_background(backgrounds: Sequence[Background], tried: set[int], assigned: set[int]) -> Background | None
@dataclass(frozen=True) class PosterSettings:
    enabled: bool; channel_id: int | None; general: bool; start: bool; intent: bool
async def load(db, guild_id, intent: bool) -> PosterSettings
async def set_enabled(db, guild_id, on) / set_channel(db, guild_id, channel_id | None) / set_kind(db, guild_id, kind, on)
async def missing_requirements(db, guild: Any, settings: PosterSettings) -> list[str]
```
Config keys `poster_enabled` (default off), `poster_channel`, `announcement_general_poster`, `announcement_start_poster` (both default on).

`picture_for_new`: latest id if approved and fresh. `picture_for_edit`: that; else `shown.id` if shown is approved; else None.
`choose_background`: state `ok` only; exclude `tried` (empty result stays None); prefer not in `assigned` if any remain; never used first, newest `posted_at`; otherwise oldest `last_used_at`.
Requirements, each one sentence: management channel set; poster channel set; intent on; View Channel and Read Message History in the poster channel; Send Messages, Embed Links and Attach Files in the management channel.

- [ ] Write tests: approval (no votes false; accept true; accept+block false; non-admin block ignored; non-admin accept alone false); the edit table (new approved fresh -> new; new pending, old approved -> old; shown blocked -> None; stale latest, shown approved -> shown); background order; each missing requirement; defaults.
- [ ] FAIL, implement, PASS. Commit `feat: poster rules and settings`.

### Task 5: Background collection

**Files:** Create `bot/services/poster_backgrounds.py`; Test `tests/services/test_poster_backgrounds.py`

**Interfaces — Produces:**
```python
def prepare_background(data: bytes) -> bytes        # validated, cover-cropped 1080x1920 JPEG; raises BackgroundError
class BackgroundService:
    def __init__(self, bot, db, log_service)
    async def scan(self, guild_id: int, channel_id: int) -> int           # full history, upsert, returns new count
    async def on_message(self, message) -> None
    async def on_raw_message_delete(self, payload) -> None                # marks removed
    async def take(self, guild_id, channel_id, tried: set[int], assigned: set[int]) -> tuple[int, bytes] | None
```
`take` loops over `choose_background`: re-fetch the message for a fresh attachment URL, download (reuse the host check and streaming limit of `bot/services/logo.py`), `prepare_background` in a thread behind one semaphore. NotFound marks `removed`, a bad file marks `rejected` and logs once; a network error skips it for this call only. Content types `image/png`, `image/jpeg`; all attachments of a message count.

- [ ] Write tests with fake channel history: collects two attachments of one message, ignores GIF, video, 21 MB; `prepare_background` rejects 37 MP and garbage, output is 1080x1920; `take` falls through deleted -> corrupt -> good and logs once.
- [ ] FAIL, implement, PASS. Commit `feat: poster background collection`.

### Task 6: Review flow

**Files:** Create `bot/services/posters.py`, `bot/ui/poster_review.py`; Modify `bot/ui/texts.py`; Test `tests/services/test_posters.py`, `tests/ui/test_poster_review.py`

**Interfaces — Consumes:** Tasks 2-5. **Produces:**
```python
class PosterService:
    def __init__(self, ctx, bot, backgrounds: BackgroundService, view: disnake.ui.View | None = None)
    def notify_changed(self) -> None                   # debounced 10 s, like ManagementLineupService
    async def reconcile(self) -> None                  # never raises
    async def vote(self, message_id: int, admin_id: int, vote: str) -> str      # private reply text
    async def new_background(self, message_id: int, admin_id: int) -> str
    async def state_for(self, event: EventInfo, poster_id: int | None = None) -> PosterState | None
    async def file_for(self, poster_id: int) -> disnake.File | None
    async def affected_events(self, template: Template) -> int                  # used by part 2
class PosterReviewView(GatedView)   # persistent; custom ids poster:accept, poster:block, poster:new
```
`ctx.poster_service` is added to `BotContext`.

`reconcile` (under one lock; only when active, enabled, no missing requirement, no maintenance): for every event that is today or later, not Done/Canceled and fully booked: build data and digest. No version -> take a background, render, create, post review. Digest differs -> new version with the stored background copy (no votes). Review message missing -> post it again. Then close reviews: a superseded version loses its buttons and says it is outdated unless an announcement in state `posted` shows it; reviews of canceled or past events are closed; 7 days after the event date purge images. No background available -> one log entry per cause.

Votes: refused for non-admins (private text), for closed reviews, for canceled or past events. The review message lists "Accepted by" and "Blocked by" and is edited after each vote, then `ctx.announcement_service.tick()` is scheduled so pictures follow quickly. `new_background`: only on the latest version and only when the event is fully booked; `tried` = all `background_id` of the event; nothing else available -> private text, no new version.

- [ ] Write tests (in-memory repo fake, fake channel): creates one review per full event; none for open, canceled or past; second reconcile posts nothing; lineup change -> version 2, same background, no votes, version 1 closed; version 1 stays open while an announcement shows it; open lineup after change -> no new version; five `notify_changed` calls -> one reconcile; vote replace; admin removed after block -> approved again; non-admin refused; new background excludes tried; none left -> message; render error -> logged once, other events processed; deleted review message re-posted; disabled -> nothing.
- [ ] Write view test: all three buttons call the service with `inter.message.id`; `view.is_persistent()`.
- [ ] FAIL, implement, PASS. Commit `feat: poster review in the DJ management channel`.

### Task 7: Commands, intent and startup wiring

**Files:** Create `bot/cogs/poster_cog.py`; Modify `bot/main.py`, `bot/context.py`, `bot/cogs/announcements_cog.py`, every `notify_management` caller (add `notify_posters` inside `notify_management` in `bot/services/management_lineup.py`), `tests/test_security_guard.py`; Test `tests/cogs/test_poster_cog.py`, `tests/test_main.py`, `tests/cogs/test_onboarding.py`

**Interfaces — Produces:** `async def message_content_enabled(token: str, client: httpx.AsyncClient | None = None) -> bool` in `bot/main.py` (GET `/api/v10/applications/@me`; true if `flags` has bit 18 or 19; false on any error); `create_bot(message_content: bool = False)`; `ctx.poster_intent: bool`.

Querying the application flags before login replaces "try, then restart without the intent": the bot never requests an intent Discord would refuse.

Commands (admin gate as in `AnnouncementsCog`, private answers): `/poster show` (switch, channel, missing requirements), `/poster enable`, `/poster disable`, `/poster channel [channel]` (text or announcement channel; scans history), `/announcements poster kind state`. Cog loop every minute calls `reconcile`; listeners forward `on_message` and `on_raw_message_delete` to the background service for the poster channel only. A full scan runs at startup and on channel change.

- [ ] Write tests: flag bits and error -> False; `create_bot(True).intents.message_content`; commands call the setters; enable reports missing requirements; guard test classifies the new cog and view; a guild message in any channel never reaches the DM conversation handling of `OnboardingCog.on_message`.
- [ ] FAIL, implement, PASS. Commit `feat: poster commands and startup`.

### Task 8: Announcement attachments

**Files:** Modify `bot/services/announcements.py`, `bot/main.py`; Test `tests/services/test_announcements.py`

**Interfaces — Consumes:** `PosterService.state_for/file_for`, `picture_for_new`, `picture_for_edit`, `set_poster`. `AnnouncementService.posters: PosterService | None = None`.

Posting: `claim_post(with_poster=<kind switch>)`; if enabled and `with_poster`, attach `picture_for_new`. Editing: the wanted picture is `picture_for_edit(latest, shown)`, or None for a canceled event, or the current one unchanged while the feature is disabled. Digest = `digest(text)` plus `|poster:<id>` only when an id is shown, so existing posts are not re-edited. Edit passes `attachments=[]` plus `file=` to replace, `attachments=[]` to remove, neither when the picture is unchanged. After attaching: `set_poster` and `mark_background_used`. Any poster error: log once, send or edit the text alone.

- [ ] Write tests: approved poster attached; pending -> text only; approved later -> added; new version pending -> old stays, a new post has none; approval -> replaced; block -> removed; withdraw -> back; blocking admin removed -> attached; cancel removes; kind switch off -> never; switch change does not affect earlier posts; `state_for` raising -> announcement still posted; publish still runs with a poster; text-only edit keeps the attachment.
- [ ] FAIL, implement, PASS. Commit `feat: attach approved posters to announcements`.

### Task 9: Setup wizard step and documentation

**Files:** Modify `bot/ui/setup_wizard.py`, `bot/ui/texts.py`, `bot/cogs/admin.py` (`/config show`), `docs/user-guide.md`, `docs/developer-guide.md`, `CHANGELOG.md`, `README.md`; Test `tests/ui/test_setup_wizard.py`, `tests/ui/test_setup_options.py`

Step `"posters"` after `announcement_channel`: switch button `setup:poster_toggle`, channel select `setup:poster_channel` (text and news), clear, Back, Next; the text lists missing requirements, Next stays enabled. New marker `steps_v7`, shifting drafts at or after the old `booking_rules` index by one. The user guide covers the Developer Portal intent, permissions, review rules and fonts.

- [ ] Write tests: step order; draft migration; activation stores switch and channel; layout and registered views contain the new ids.
- [ ] FAIL, implement, PASS. Commit `feat: poster step in the setup wizard`.

### Task 10: Verification

- [ ] Full suite with real-SQL tests against podman PostgreSQL, ruff, `scripts/smoke-container.sh` with podman.
- [ ] Backup export, then import into an empty database: posters and votes survive.
- [ ] Live run on a test server (owner): enable, post two images, fill an event, review, announce, block, change a DJ. Report results.
