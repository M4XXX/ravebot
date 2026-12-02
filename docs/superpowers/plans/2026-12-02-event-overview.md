# Event Overview Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An "Event overview" tile and `/events` page on the admin page: events as a table with one column per slot, open slots bookable and booked DJs cancellable through popups, past events and sort order switchable.

**Architecture:** A pure view model (`bot/web/events_overview.py`) turns `EventInfo` lists into two tables (scheduled grid, other events with own headers). A small service in the same module reads Postgres and calls the existing `AdminBookingService` for book/cancel. Rendering lives in `bot/web/events_page.py`; routes and the page script are registered from `bot/web/events_routes.py` like `dj_add.py`. A static `events.js` handles popups, DJ search and the remembered filter/sort.

**Tech Stack:** Python 3.15, aiohttp, asyncpg, pytest (asyncio auto mode), plain JS (CSP `script-src 'self'`, no inline scripts).

**Spec:** `docs/superpowers/specs/2026-12-02-event-overview-design.md`

## Global Constraints

- English UI text; no em dash (U+2014) in strings under `bot/` (`tests/test_no_em_dash.py`). Use `·` or `-`.
- Every user-made value (event id, genre, location, notes, DJ names) goes through `_e` from `bot/web/pages.py`.
- No inline `<script>` code (CSP). Data for JS goes in `data-*` attributes (escaped with `_e`).
- Booking only through `AdminBookingService.book_slot_override(admin_name, dj_id, dj_name, event_name, slot_num)`, cancelling only through `cancel_slot_override(...)` (`bot/services/admin_booking.py`). `admin_name` is `ADMIN_NAME` (`"The admin page"`, `bot/web/app.py`). `event_name` is `event.event_id`.
- Past events (date before `local_today()` or status in `FINISHED_STATUSES`) are never bookable or cancellable.
- POST routes: login, CSRF (handled by `create_app` middleware), maintenance refusal via `_maintenance(service)` (503).
- No database migration. Tile and page work without Notion.
- Commits as M4XXX `<44500247+M4XXX@users.noreply.github.com>`, no AI attribution lines.
- Run `uv run pytest -q` and `uv run ruff check .` before every commit; both green.

## Decisions this plan adds to the spec

- **Grid** of an event = tuple of local `HH:MM` slot start times (`texts.plain_time(event, i)` for `i in range(slot_count)`). The scheduled table's reference grid = the most common grid among the shown scheduled events (tie: the grid of the earliest of them by date, start). A scheduled event goes to table 1 only if its grid equals the reference; otherwise it goes to table 2. So table 1 has exactly `len(reference)` slot columns.
- **Guests** need no `_resolve_dj` extraction: every DJ-list row has `discord_user_id` (negative for guests, `bot/db/djs.py:next_guest_id`), which is what the service methods take. The book form posts that id; the service looks it up in the DJ list.
- **Cancel** posts the DJ id that the page showed. The service cancels only if that DJ still holds the slot.
- **One DJ per slot**: Postgres slots carry one holder (`bot/db/events.py:_slots_by_event`); `extra_dj_page_ids` is not shown.
- **Discord name** in the DJ popup: `AdminPageService.describe(user_id).name` (cached) for positive ids; guests show `Guest (no Discord)`; a failed lookup shows nothing.
- **Filter/sort** are links with query params `past=1` and `order=desc` (defaults: no past, `asc` = soonest first). `events.js` stores the last choice in `localStorage` key `ravebot.events.view` and redirects once when the page is opened without params.
- **Date** format `%a %d.%m.%Y`.

## Review Focus

1. The booking changed between page load and a Cancel click (DJ cancelled themselves, another DJ took the slot): nothing is cancelled, an error tells the admin to reload. Test in Task 2.
2. DJ names, notes or event ids with `<`, `"`, `&`: escaped in cells, headers and `data-*` JSON. Test in Task 3.
3. Slot taken between page load and a Book click: the service's error text is shown, the page still renders (400). Test in Task 4.
4. An event dated today with status `Done`, or a POST naming a past event: treated as past, no book/cancel controls, POST refused. Tests in Tasks 1 and 2.
5. No events at all, or an empty DJ list: the page shows `No events to show.`; the book popup shows `The DJ list is empty.` and no buttons. Tests in Tasks 3 and 4.

---

### Task 1: View model (tables, grids, status, filter, sort)

**Files:**
- Create: `bot/web/events_overview.py`
- Test: `tests/web/test_events_overview.py`

**Interfaces:**
- Consumes: `EventInfo`, `FINISHED_STATUSES` (`bot/notion/models.py`), `texts.plain_time` (`bot/ui/texts.py`).
- Produces:
  ```python
  @dataclass(frozen=True)
  class SlotCell:
      number: int            # 1-based
      dj_id: int | None      # holder's discord_user_id (negative: guest)
      dj_name: str | None

  @dataclass(frozen=True)
  class EventRow:
      uid: str               # EventInfo.page_id
      event_id: str
      date_text: str         # "Sat 05.12.2026"
      status_text: str       # "Full" | "2 open" | stored status for finished events
      full: bool
      past: bool
      manual: bool
      genre: str | None
      location: str | None
      notes: str | None
      grid: tuple[str, ...]  # HH:MM per slot
      slots: tuple[SlotCell, ...]

  @dataclass(frozen=True)
  class Table:
      rows: list[EventRow]   # in display order
      # header row needed before rows[i]: rows[0] always; later rows when grid differs from the previous row

  @dataclass(frozen=True)
  class OverviewView:
      scheduled: Table
      other: Table
      past: bool             # past events included
      order: str             # "asc" | "desc"

  def is_past(event: EventInfo, today: datetime.date) -> bool
  def event_row(event: EventInfo, manual: bool, today: datetime.date) -> EventRow
  def build_view(events: list[EventInfo], manual_ids: set[str], today: datetime.date,
                 past: bool, order: str) -> OverviewView
  def needs_header(table: Table, index: int) -> bool
  ```

- [ ] **Step 1: Write the failing tests** (use `tests.notion.factories.make_event` and `SlotInfo`; set `TZ` via the existing timezone fixture/`monkeypatch` as in `tests/test_timezone.py` if `plain_time` needs it)

```python
TODAY = datetime.date(2026, 12, 2)

def test_status_summary_full_open_and_finished():
    # 4 slots, 2 booked -> "2 open"; all booked -> "Full"; status "Done" -> "Done", past=True
    ...
    assert row.status_text == "2 open" and not row.full
    assert full_row.status_text == "Full" and full_row.full
    assert done_row.status_text == "Done" and done_row.past

def test_today_with_done_status_is_past():
    assert is_past(make_event(date=TODAY, status="Done"), TODAY)
    assert not is_past(make_event(date=TODAY, status="Planned"), TODAY)

def test_past_events_hidden_unless_requested():
    # one event yesterday, one tomorrow
    assert [r.event_id for r in build_view(evs, set(), TODAY, False, "asc").scheduled.rows] == ["tomorrow"]
    assert len(build_view(evs, set(), TODAY, True, "asc").scheduled.rows) == 2

def test_order_desc_reverses_both_tables():
    view = build_view(evs, {"m1", "m2"}, TODAY, False, "desc")
    assert [r.date_text for r in view.scheduled.rows] == sorted(..., reverse=True)
    assert [r.uid for r in view.other.rows] == ["m2", "m1"]

def test_manual_events_go_to_other_table():
    view = build_view([sched, manual], {manual.page_id}, TODAY, False, "asc")
    assert [r.uid for r in view.scheduled.rows] == [sched.page_id]
    assert [r.uid for r in view.other.rows] == [manual.page_id] and view.other.rows[0].manual

def test_scheduled_event_with_other_grid_goes_to_other_table():
    # three scheduled at 20:00/90min x4, one scheduled at 21:00 -> the 21:00 one is in other
    assert odd.page_id in [r.uid for r in view.other.rows]
    assert view.scheduled.rows[0].grid == ("20:00", "21:30", "23:00", "00:30")

def test_header_only_when_grid_changes():
    # other table rows with grids A, A, B -> headers at 0 and 2
    assert [needs_header(view.other, i) for i in range(3)] == [True, False, True]

def test_slot_cells_carry_holder():
    row = event_row(make_event(slot_count=2, slots=[SlotInfo("u:1", 1, "-3", "Guesty", -3)]), False, TODAY)
    assert row.slots == (SlotCell(1, -3, "Guesty"), SlotCell(2, None, None))
```

- [ ] **Step 2: Run** `uv run pytest tests/web/test_events_overview.py -q` — expected: FAIL (module missing).
- [ ] **Step 3: Implement** the dataclasses and functions in `bot/web/events_overview.py`. Use `event.resolved_slots()`; sort key `(date, start, uid)`, reversed for `"desc"`; any `order` other than `"desc"` means `"asc"`. Reference grid per the decision above (`collections.Counter`).
- [ ] **Step 4: Run** the tests — expected: PASS.
- [ ] **Step 5: Commit** `feat: event overview view model`.

### Task 2: Overview service (read, book, cancel)

**Files:**
- Modify: `bot/web/events_overview.py`
- Modify: `bot/web/service.py` (property `events` next to `schedule`, ~line 412)
- Test: `tests/web/test_events_service.py`

**Interfaces:**
- Consumes: Task 1; `db_events.list_events(db, include_past=True)`, `manual_events.get_manual_page_ids(db, ids)`, `djs.get_all_dj_rows(db)`, `ctx.admin_booking_service`, `local_today()`, `describe(user_id)` of `AdminPageService`.
- Produces:
  ```python
  @dataclass(frozen=True)
  class DjCard:
      dj_id: int
      name: str
      discord: str | None          # Discord display name, "Guest (no Discord)" or None
      bookings: list[str]          # upcoming: "RaveBot #43 · Sat 02.01.2026 · Slot 2 · 21:30"

  @dataclass(frozen=True)
  class OverviewPage:
      view: OverviewView
      djs: list[tuple[int, str]]   # DJ list (id, name), alphabetical, for the book popup
      cards: dict[int, DjCard]     # every DJ that holds a slot in the shown rows

  class EventsOverviewService:
      def __init__(self, ctx: BotContext, describe: Callable[[int], Awaitable[UserInfo]],
                   today: Callable[[], datetime.date] = local_today) -> None
      async def page(self, past: bool, order: str) -> OverviewPage
      async def book(self, uid: str, slot: int, dj_id: int) -> ActionResult
      async def cancel(self, uid: str, slot: int, dj_id: int) -> ActionResult
  ```
  `AdminPageService.events` returns `EventsOverviewService(self._ctx, self.describe)`.
- Texts (module constants, used by Task 4 tests): `NO_EVENT = "This event no longer exists. Reload the page."`, `PAST_EVENT = "This event is over. Its slots cannot be changed."`, `BAD_SLOT = "This slot does not exist. Reload the page."`, `NO_DJ = "This DJ is not in the DJ list anymore. Reload the page."`, `CHANGED = "The booking changed meanwhile. Reload the page."`, `NOT_READY = "The bot is not ready yet. Try again in a moment."`.

- [ ] **Step 1: Write the failing tests** with a fake ctx (`db` = object, monkeypatch the three repository functions in `bot.web.events_overview`) and a fake `admin_booking_service` recording calls and returning `(True, "")` or `(False, "Slot 2 is already booked.")`.

```python
async def test_book_calls_override_with_event_id_and_dj_list_name(): 
    r = await svc.book("uid-1", 2, -3)
    assert r.ok and booking.calls == [("book", "The admin page", -3, "Guesty", "2026-12-05 Rave", 2)]

async def test_book_refuses_past_event():
    r = await svc.book("uid-past", 1, 5)
    assert not r.ok and r.message == PAST_EVENT and booking.calls == []

async def test_book_unknown_dj_and_bad_slot():
    assert (await svc.book("uid-1", 2, 999)).message == NO_DJ
    assert (await svc.book("uid-1", 9, 5)).message == BAD_SLOT
    assert (await svc.book("nope", 1, 5)).message == NO_EVENT

async def test_book_service_error_passed_through():
    booking.result = (False, "Slot 2 is already booked.")
    assert (await svc.book("uid-1", 2, 5)).message == "Slot 2 is already booked."

async def test_cancel_uses_current_holder():
    r = await svc.cancel("uid-1", 1, 7)   # slot 1 held by 7 "Kix"
    assert r.ok and booking.calls == [("cancel", "The admin page", 7, "Kix", "2026-12-05 Rave", 1)]

async def test_cancel_refused_when_holder_changed():   # Review Focus 1
    r = await svc.cancel("uid-1", 1, 8)
    assert not r.ok and r.message == CHANGED and booking.calls == []

async def test_page_cards_and_discord_names():
    page = await svc.page(False, "asc")
    assert page.cards[7].discord == "kix.disc" and page.cards[-3].discord == "Guest (no Discord)"
    assert page.cards[7].bookings == ["2026-12-05 Rave · Sat 05.12.2026 · Slot 1 · 20:00"]
    assert page.djs == [(-3, "Guesty"), (7, "Kix")]
```

- [ ] **Step 2: Run** `uv run pytest tests/web/test_events_service.py -q` — expected: FAIL.
- [ ] **Step 3: Implement** `EventsOverviewService`. `book`/`cancel`: `NOT_READY` when `ctx.admin_booking_service` or `ctx.db` is None; find event by uid in `list_events(include_past=True)`; check order: event → past → slot range → DJ (book) / holder (cancel); success texts `f"{name} is booked into slot {slot} of {event_id}."` and `f"{name}'s booking in slot {slot} of {event_id} is cancelled."`. `page`: `describe` errors give `discord=None`; call `describe` only for positive ids, concurrently (`asyncio.gather`).
- [ ] **Step 4: Run** tests — expected: PASS.
- [ ] **Step 5: Commit** `feat: event overview service with admin book and cancel`.

### Task 3: Page rendering

**Files:**
- Create: `bot/web/events_page.py`
- Modify: `bot/web/pages.py` (CSS block: table, pills, slot buttons, popup, top bar; class prefix `ev-`)
- Test: `tests/web/test_events_page.py`

**Interfaces:**
- Consumes: Task 1/2 types; `_page`, `_sub_head`, `_message`, `_csrf_field`, `_e` from `bot/web/pages.py`.
- Produces: `render_events(page: OverviewPage, csrf: str, message: ActionResult | None = None) -> str` and `EVENTS_SCRIPT = "/static/events.js"`.

Markup contract (used by `events.js` in Task 4 and by the tests):
- Top bar: `<a class="ev-past" href="/events?past=1&order=…">` (or without `past` when on), checkbox look with `aria-checked`; sort links `<a class="ev-sort" data-order="asc|desc" href=…>` labelled `Soonest first` / `Latest first`, the active one has class `on`.
- Headings `Scheduled events` and `Other events` (the latter only when `other.rows`); the second carries `(created by hand)`.
- Header row: `Date, Event, Status, Genre, Location, Slot 1 … Slot N (each with <small>HH:MM</small>), Notes`. In table 2 the header is repeated where `needs_header` is true; its slot count is that row's.
- Separator row `<tr class="ev-sep">` with `upcoming · today dd.mm.yyyy · past` between the last non-past and the first past row (or vice versa for `asc`), only when both kinds are present in that table.
- Open slot of a non-past row: `<button type="button" class="ev-book" data-uid data-slot data-time>+ Book DJ</button>`. Past open slot: empty `<td class="ev-off">`.
- Booked slot: `<button type="button" class="ev-dj" data-uid data-slot data-dj data-past="0|1">NAME</button>`.
- One hidden book form `<form id="ev-book-form" method="post" action="/events/book">` with csrf, `uid`, `slot`, `past`, `order` hidden inputs, a search `<input type="search" id="ev-search" placeholder="Search DJ list...">`, and one `<button name="dj" value="ID">NAME</button>` per DJ; with no DJs a `<p>The DJ list is empty.</p>` instead.
- One hidden cancel form `id="ev-cancel-form"` action `/events/cancel` with csrf, `uid`, `slot`, `dj`, `past`, `order`, the confirm text `The slot becomes open again. The DJ gets a DM, like with /cancel dj slot.` and buttons `Yes, cancel it` / `Back`.
- DJ cards: `<div id="ev-cards" data-cards="…">` with `_e(json.dumps({id: {"name","discord","bookings"}}))`. Popup buttons: `Cancel booking` (hidden for `data-past="1"`), `Edit DJ →` linking `/djs/edit?id=ID`, `Close`.
- Empty: no rows in both tables → `<p>No events to show.</p>`.
- Rows with `past` get class `ev-past-row`; `manual` rows show `<span class="ev-tag">by hand</span>`.

- [ ] **Step 1: Write the failing tests** (build `OverviewPage` by hand from Task 1/2 dataclasses)

```python
def test_headers_show_slot_times(): assert "Slot 2<small>21:30</small>" in html
def test_open_slot_button_only_for_future(): 
    assert 'class="ev-book" data-uid="uid-1" data-slot="2"' in html
    assert html.count('class="ev-book"') == 1  # the past row's open slot has none
def test_booked_name_button_and_past_flag(): assert 'data-dj="7" data-past="1"' in past_html
def test_other_table_repeats_header_on_grid_change(): assert html.count("<th>Slot 1") == 3  # sched + 2 other grids
def test_separator_only_with_past_and_upcoming(): assert 'class="ev-sep"' in both and 'class="ev-sep"' not in upcoming_only
def test_escaping_everywhere():                            # Review Focus 2
    # dj name '<b>"X"&', notes '<script>', event_id 'A<b>'
    assert "<b>" not in body_of(html) and "&lt;b&gt;&quot;X&quot;&amp;" in html
    assert "&lt;script&gt;" in html
def test_empty_states():                                   # Review Focus 5
    assert "No events to show." in render_events(empty_page, "c")
    assert "The DJ list is empty." in render_events(page_without_djs, "c")
def test_sort_and_past_links(): assert 'href="/events?past=1&amp;order=desc"' in html and 'class="ev-sort on" data-order="asc"' in html
def test_no_em_dash(): assert "—" not in html
```

- [ ] **Step 2: Run** `uv run pytest tests/web/test_events_page.py -q` — expected: FAIL.
- [ ] **Step 3: Implement** `render_events` in `bot/web/events_page.py` with `_sub_head(csrf)` (back to the overview), `_message(message)`, tables in a horizontal-scroll wrapper, and `_page(body, script=EVENTS_SCRIPT)`. Note `_page` loads one script: `events.js` must also do what `admin-forms.js` does on this page if anything (check `bot/web/static/admin-forms.js`; if the page uses none of its features, nothing more).
- [ ] **Step 4: Run** tests — expected: PASS.
- [ ] **Step 5: Commit** `feat: render the event overview page`.

### Task 4: Routes, page script, dashboard tile

**Files:**
- Create: `bot/web/events_routes.py`
- Create: `bot/web/static/events.js`
- Modify: `bot/web/app.py` (call `events_routes.register(app, service)` next to `dj_add.register`, ~line 1079; add `"booked"`/`"cancelled"` only inside `events_routes`)
- Modify: `bot/web/overview.py:build_tiles` (tile `Tile("Event overview", "/events", schedule, None)` right after `Schedule`, same status text)
- Modify: `tests/web/test_overview.py` (tile list expectation)
- Test: `tests/web/test_events_routes.py`

**Interfaces:**
- Consumes: Tasks 2-3; `_field`, `_read_form`, `_html`, `_redirect`, `_maintenance`, `ADMIN_NAME` from `bot/web/app.py` (import as `dj_add.py` does).
- Produces routes:
  - `GET /events?past=1&order=desc&done=booked|cancelled` → 200 page; `done` maps to fixed texts `The DJ is booked.` / `The booking is cancelled.` (nothing echoed). Service missing (`getattr(service, "events", None)` is None or raises `RuntimeError`) → `render_notice("The event overview is not ready yet.")`, 503.
  - `POST /events/book` fields `uid, slot, dj, past, order` → on ok `303` to `/events?done=booked` plus kept `past`/`order`; on error the page with the error message, 400. Non-integer `slot`/`dj` → error `BAD_SLOT`/`NO_DJ`, 400.
  - `POST /events/cancel` fields `uid, slot, dj, past, order` → same pattern with `done=cancelled`.
  - Maintenance → page with the maintenance text, 503, service not called.
  - `GET /static/events.js` (behind login, like `dj-form.js`).
- `events.js` behaviour: click `.ev-book` → fill `#ev-book-form` `uid`/`slot`, title `Book a DJ for Slot N, HH:MM`, show it as a popup next to the cell, focus `#ev-search`; typing filters DJ buttons case-insensitively by name; Escape/click outside closes. Click `.ev-dj` → popup from `#ev-cards` JSON (name, Discord, bookings, buttons); `Cancel booking` swaps to the confirm view of `#ev-cancel-form` with `uid/slot/dj` filled. Clicks on `.ev-past`/`.ev-sort` store `{past, order}` in `localStorage["ravebot.events.view"]`; on load, if `location.search` has neither `past` nor `order` and the stored value differs from the defaults, `location.replace` with those params. Use `textContent` only (no `innerHTML` with data).

- [ ] **Step 1: Write the failing route tests** (pattern of `tests/web/test_schedule_routes.py`: `FakeService` + `service.events = FakeEvents()`, `_auth`, `make_client`, `_form`)

```python
async def test_page_requires_login(): # GET /events and POST /events/book -> 303 /login
async def test_post_without_csrf_refused(path): # parametrize "/events/book", "/events/cancel"; service not called
async def test_book_redirects_with_done_and_kept_view():
    resp = await client.post("/events/book", headers=h, data=_form(csrf, uid="uid-1", slot="2", dj="-3", past="1", order="desc"), allow_redirects=False)
    assert resp.status == 303 and resp.headers["Location"] == "/events?done=booked&past=1&order=desc"
    assert fake.calls == [("book", "uid-1", 2, -3)]
async def test_done_message_shown(): assert "The DJ is booked." in await (await client.get("/events?done=booked", headers=h)).text()
async def test_book_error_renders_page_400():          # Review Focus 3
    fake.result = ActionResult(False, "Slot 2 is already booked.")
    assert resp.status == 400 and "Slot 2 is already booked." in text and "Scheduled events" in text
async def test_cancel_changed_holder_400():            # Review Focus 1 (route side)
async def test_non_integer_fields_400(): # slot="x" -> BAD_SLOT; dj="x" -> NO_DJ; service not called
async def test_maintenance_refuses_post_503(): # service.maintenance returns text -> 503, fake.calls == []
async def test_script_served_behind_login(): # GET /static/events.js: 303 without cookie, 200 text/javascript with
async def test_dashboard_has_event_overview_tile(): assert 'href="/events"' in dash_text
```

- [ ] **Step 2: Run** `uv run pytest tests/web/test_events_routes.py tests/web/test_overview.py -q` — expected: FAIL.
- [ ] **Step 3: Implement** `bot/web/events_routes.py:register(app, service)`, `events.js`, the tile, and wire `register` into `create_app`. Read `past`/`order` with `_field`; only `"1"` and `"desc"` are honoured.
- [ ] **Step 4: Run** the full suite `uv run pytest -q` and `uv run ruff check .` — expected: all pass.
- [ ] **Step 5: Manual check in a browser** (skill `run` or the dev compose setup with podman): log in, open the tile, book a guest DJ into an open slot, open the DJ popup, cancel with confirm, toggle past events and sort, reload the page without params and confirm the stored choice is applied, and check a phone-width window scrolls the table horizontally. Report what was checked.
- [ ] **Step 6: Commit** `feat: event overview routes, page script and dashboard tile`.

### Task 5: Docs and changelog

**Files:**
- Modify: `docs/user-guide.md` §7.7 (tiles list: add **Event overview**; new short subsection describing the two tables, booking/cancel popups, past filter, sort, remembered choice, that it uses the same booking as `/book dj slot` and `/cancel dj slot`)
- Modify: `docs/developer-guide.md` "Admin registry and admin page" (modules `events_overview.py`, `events_page.py`, `events_routes.py`, `static/events.js`; grid rule; book/cancel via `AdminBookingService`)
- Modify: `CHANGELOG.md` → `## [Unreleased]` → `### Added`: `- Admin page: Event overview page with all events as a table (one column per slot), booking and cancelling DJs from the table, past events and sort order.`

- [ ] **Step 1: Write** the three doc changes.
- [ ] **Step 2: Run** `uv run pytest -q tests/test_no_em_dash.py tests/test_deployment.py` — expected: PASS.
- [ ] **Step 3: Commit** `docs: event overview page`.
