# Event overview (admin page) — design

Date: 2026-12-02. Status: approved by the owner in chat; mockups: `output/.superpowers/brainstorm/22091-1796213634/content/event-overview-{tables,v2,v3}.html` (outside the repo).

## Intent

Admins want one page that shows the whole lineup situation at a glance: which events are coming, who plays when, which slots are still open. Today they use `/schedule show` (next 10 events, no DJs) or the Discord lineup posts (one event at a time). They also want to fill or free a slot without typing a slash command.

## Goals

- A new dashboard tile **Event overview** on the admin page, opening a sub page `/events`.
- A readable table of events with one column per slot. The column header holds the slot time; each cell holds the DJ name or an open-slot button.
- Book a DJ into an open slot and cancel a booking from this page.
- Show past events on request, and switch the sort order.

## Non-goals

- Editing event data (genre, location, notes, status, dates). The page only reads these.
- Creating or cancelling events.
- Editing a DJ. The popup may link to the existing DJ edit page.
- Changing the booking rules (slot limit, cancel cutoff) or the DM/announcement behaviour.

## Anti-goals

- Booking or cancelling through this page must not behave differently from `/book dj slot` and `/cancel dj slot`. No second booking implementation.
- No change for past events: they must never become bookable or cancellable.

## Page layout

Dashboard: one more tile "Event overview" next to Schedule, with a status line, e.g. `Next event Sat 19.12.` or `No upcoming event` (same wording as the Schedule tile). Added in `bot/web/overview.py` `build_tiles`, after the Schedule tile. Tile and page are shown without Notion (the data is in Postgres).

Page `/events` (GET), with the standard back link top left and **← Back** at the bottom left, both to the dashboard (like other sub pages).

**Top bar** (above the tables):
- Left: checkbox **Show past events** (off by default).
- Right: segmented switch **Soonest first** / **Latest first** (default: soonest first). It orders by date, then start time, in both tables.
- Both choices are query parameters (`?past=1&order=desc`) so the page is linkable and works without JavaScript. The page also remembers the last choice in the browser (localStorage) and re-applies it when the page is opened without parameters. (Owner confirmed "remember the choice"; the mechanism is the builder's call, see below.)

**Table 1 — Scheduled events.** Columns: Date, Event (event id), Status, Genre, Location, Slot 1..N, Notes.
- N = the largest `slot_count` among the scheduled events shown. Cells beyond an event's own slot count are empty.
- Header of "Slot k" shows the slot time as second line (`HH:MM`, local time zone). All scheduled events normally share one grid. If a scheduled event has a different start, slot length or slot count (a rule/default changed over time), its times would be wrong under the shared header: such an event is treated like a hand-made one and goes to table 2.
- Status cell: summary pill. `Full` when every slot is booked, else `n open`. Done/Canceled events (only visible with "Show past events") show their stored status text, dimmed.

**Table 2 — Other events** (hand-made, i.e. in `manual_events`, plus scheduled events whose grid differs from table 1). Same columns as table 1. Each event whose grid (start, slot length, slot count) differs from the previous row gets its own header row above it with its own Slot times. Events directly after each other with an identical grid share one header row. The table is hidden when there are no such events. Rows carry a small "by hand" tag.

**Slot cells.**
- Open slot (future event): dashed button `+ Book DJ`.
- Booked slot: DJ name, clickable (dotted underline). Guests without Discord show their DJ list name like everyone else. More than one DJ in a slot (`extra_dj_page_ids`) is shown comma-separated, each name clickable.
- Past events: slots are read-only (open slot shows an empty dimmed cell, no button). Booked names are still clickable and open the info popup without the cancel button.

**Past events.** "Show past events" adds events dated before today and events with status Done/Canceled; they are dimmed. A thin separator row `upcoming · today dd.mm. · past` marks the boundary when both are shown. Without the checkbox, only events dated today or later and not Done/Canceled are shown (same rule as `future_events` in `bot/services/lineup.py`).

**Mobile.** Tables scroll horizontally inside a container (no re-layout). The top bar wraps.

## Booking and cancelling

**Book (popup).** Click `+ Book DJ` → a popup next to the cell with title "Book a DJ for Slot k, HH:MM", a search field and the DJ list (all DJs in the DJ list, alphabetical, filtered live by the search text). Clicking a name books that DJ at once; the page reloads with a success or error message. The event name, slot number and the choice go to a POST route (e.g. `/events/book`) with the session CSRF token.
- Service call: `AdminBookingService.book_slot_override(admin_name, dj_id, dj_name, event_name, slot_num)` (`bot/services/admin_booking.py`), the same as `/book dj slot`. Admin rules apply as there (no slot limit, no cancel cutoff, no confirmation).
- A DJ without a Discord id (guest): `book_dj_slot` resolves the DJ-list entry through `_resolve_dj` in `bot/cogs/admin.py`. The builder must reuse or extract that logic so the page books guests exactly as `/book dj slot guest:` does.
- Errors from the service (slot taken meanwhile, event gone) are shown on the page as an error message; nothing is retried.

**DJ popup (booked name).** Shows: DJ name, Discord name, the booked event/slot/time, and the DJ's other upcoming bookings (event + slot + time). Buttons: **Cancel booking** (future events only), **Edit DJ →** (link to the existing `/djs/edit` page), **Close**. Only data that exists today is shown (DJ list: name, Discord name/id; bookings). No "times played" or notes.

**Cancel.** `Cancel booking` first shows a confirmation in the popup ("The slot becomes open again. The DJ gets a DM, like with `/cancel dj slot`." — text must match what the service really does). Confirm → POST `/events/cancel` with CSRF → `AdminBookingService.cancel_slot_override(...)`, same as `/cancel dj slot`. Result as page message.

All POST routes need the same session/CSRF checks, maintenance refusal (`maintenance()` text, like other write pages) and `Notion` independence as the existing admin pages.

## Data

- Events: `bot/db/events.list_events(db, include_past=True)`; filter and sort in Python.
- Hand-made: `bot/db/manual_events.get_manual_page_ids` (one query for the page's events).
- DJs: the DJ list repository used by `/djs` (`bot/db/djs.py`).
- "Today": `bot.timezone.local_today()`.
- No database migration.

## Constraints

- Follow the existing admin page style: server-rendered HTML in `bot/web/pages.py` style, inline CSS block, small JS file in `bot/web/static/` (like `dj-form.js`) for popups, search and the remembered choice. New JS files must be registered the way the existing static scripts are in `bot/web/app.py`.
- All text escaped with the existing `_e` helper; DJ names come from users.
- English UI text. Docs: update `docs/user-guide.md` (admin page section: tiles list and a short description of the page) and `docs/developer-guide.md`; add a CHANGELOG entry under Unreleased → Added.
- Tests: pure rendering/grouping logic (grid grouping, sort, past filter, status summary) unit tested; routes tested like the other admin pages (login required, CSRF, book/cancel call the service with the right arguments, past events refused).

## Left to the builder

- Module split (e.g. `bot/web/events_page.py` like `schedule_page.py`) and function names.
- Exact popup markup, CSS and the route names/paths, as long as booking and cancelling go through the two service methods above.
- How the remembered sort/past choice is stored (localStorage vs. cookie); it must not break the page when JavaScript is off.
- Whether the popup data (DJ list, other bookings) is embedded in the page or fetched; embedded is simpler.

## Builder's calls (not discussed with the owner; check while reading)

- Scheduled events with a deviating grid move to the "Other events" table.
- Status cell is a summary (`Full` / `n open`), as the owner accepted the assumption; Done/Canceled show their stored text.
- All upcoming events are listed (no limit); the owner accepted this assumption.
- DJ popup shows only data that exists; "Edit DJ →" link added.
