"""The Event overview page of the admin page: two tables, filter/sort links and popups.

The popups run from /static/events.js; the page carries their data in data-* attributes
(no inline script, see the CSP). Booking and cancelling are plain POST forms.
"""
from __future__ import annotations

import json
from urllib.parse import urlencode

from bot.results import ActionResult
from bot.web.events_overview import EventRow, OverviewPage, Table, needs_header
from bot.web.pages import _csrf_field, _e, _message, _page, _sub_head

EVENTS_SCRIPT = "/static/events.js"
CANCEL_TEXT = "The slot becomes open again. The DJ gets a DM, like with /cancel dj slot."
EVENT_INFO_TEXT = (
    "Cancels the whole event, like /cancel event: the bookings are removed, booked DJs get "
    "a DM and the DJ channel gets a notice."
)
EVENT_CONFIRM_TEXT = "Are you sure you want to cancel this event? This cannot be undone."


def _href(past: bool, order: str) -> str:
    params = {}
    if past:
        params["past"] = "1"
    params["order"] = order
    if params == {"order": "asc"}:
        return "/events"
    return "/events?" + urlencode(params)


def _top_bar(page: OverviewPage) -> str:
    view = page.view
    past_link = (
        f'<a class="ev-past{" on" if view.past else ""}" '
        f'href="{_e(_href(not view.past, view.order))}" '
        f'aria-checked="{"true" if view.past else "false"}" role="checkbox">'
        '<span class="ev-box"></span> Show past events</a>'
    )
    sorts = ""
    for order, label in (("asc", "Soonest first"), ("desc", "Latest first")):
        on = " on" if view.order == order else ""
        sorts += (
            f'<a class="ev-sort{on}" data-order="{order}" '
            f'href="{_e(_href(view.past, order))}">{label}</a>'
        )
    return (
        f'<div class="ev-bar" data-past="{1 if view.past else 0}" data-order="{view.order}">'
        f'{past_link}<span class="ev-seg">{sorts}</span></div>'
    )


def _header(row: EventRow, width: int) -> str:
    slots = "".join(
        f"<th>Slot {i + 1}<small>{_e(time)}</small></th>" for i, time in enumerate(row.grid)
    )
    blanks = "<th></th>" * (width - len(row.grid))
    return (
        "<tr><th>Date</th><th>Event</th><th>Status</th><th>Genre</th><th>Location</th>"
        f"{slots}{blanks}<th>Notes</th></tr>"
    )


def _slot_cell(row: EventRow, index: int) -> str:
    cell = row.slots[index]
    if cell.dj_id is not None:
        return (
            f'<td><button type="button" class="ev-dj" data-uid="{_e(row.uid)}" '
            f'data-slot="{cell.number}" data-dj="{cell.dj_id}" '
            f'data-past="{1 if row.past else 0}">{_e(cell.dj_name or cell.dj_id)}</button></td>'
        )
    if row.past:
        return '<td class="ev-off"></td>'
    return (
        f'<td><button type="button" class="ev-book" data-uid="{_e(row.uid)}" '
        f'data-slot="{cell.number}" data-time="{_e(row.grid[index])}">+ Book DJ</button></td>'
    )


def _status(row: EventRow, status_class: str) -> str:
    """A plain pill; on an upcoming event a button that opens the cancel-event popup."""
    if row.past:
        return f'<span class="ev-pill {status_class}">{_e(row.status_text)}</span>'
    dm: list[str] = []
    hand: list[str] = []
    for cell in row.slots:
        if cell.dj_id is None:
            continue
        name = cell.dj_name or str(cell.dj_id)
        target = dm if cell.dj_id > 0 else hand
        if name not in target:
            target.append(name)
    return (
        f'<button type="button" class="ev-status ev-pill {status_class}" '
        f'data-uid="{_e(row.uid)}" data-event="{_e(row.event_id)}" '
        f'data-date="{_e(row.date_text)}" data-dm="{_e(json.dumps(dm))}" '
        f'data-hand="{_e(json.dumps(hand))}">{_e(row.status_text)}</button>'
    )


def _row(row: EventRow, width: int) -> str:
    status_class = "ok" if row.full else ("off" if row.past else "warn")
    tag = ' <span class="ev-tag">by hand</span>' if row.manual else ""
    cells = "".join(_slot_cell(row, i) for i in range(len(row.slots)))
    blanks = "<td></td>" * (width - len(row.slots))
    css = ' class="ev-past-row"' if row.past else ""
    return (
        f"<tr{css}><td>{_e(row.date_text)}</td><td>{_e(row.event_id)}{tag}</td>"
        f"<td>{_status(row, status_class)}</td>"
        f"<td>{_e(row.genre or '')}</td><td>{_e(row.location or '')}</td>{cells}{blanks}"
        f'<td class="ev-notes">{_e(row.notes or "")}</td></tr>'
    )


def _table(table: Table, today_text: str) -> str:
    width = max(len(r.grid) for r in table.rows)
    first, second = ("past", "upcoming") if table.rows[0].past else ("upcoming", "past")
    body = ""
    for index, row in enumerate(table.rows):
        if index and row.past != table.rows[index - 1].past:
            body += (
                f'<tr class="ev-sep"><td colspan="{width + 6}">'
                f"{_e(first)} · today {_e(today_text)} · {_e(second)}</td></tr>"
            )
        if needs_header(table, index):
            body += _header(row, width)
        body += _row(row, width)
    return f'<div class="ev-wrap"><table class="ev-table">{body}</table></div>'


def _book_form(page: OverviewPage, csrf: str) -> str:
    if page.djs:
        choices = "".join(
            f'<button type="submit" name="dj" value="{dj_id}">{_e(name)}</button>'
            for dj_id, name in page.djs
        )
        picker = (
            '<input type="search" id="ev-search" placeholder="Search DJ list..." '
            f'autocomplete="off"><div class="ev-list">{choices}</div>'
        )
    else:
        picker = '<p class="muted">The DJ list is empty.</p>'
    return (
        '<form id="ev-book-form" method="post" action="/events/book" class="ev-pop" hidden>'
        f'{_csrf_field(csrf)}{_view_fields(page)}'
        '<input type="hidden" name="uid" value=""><input type="hidden" name="slot" value="">'
        f'<p class="ev-cap" data-title></p>{picker}'
        '<button type="button" class="btn g sm" data-close>Close</button></form>'
    )


def _cancel_form(page: OverviewPage, csrf: str) -> str:
    return (
        '<form id="ev-cancel-form" method="post" action="/events/cancel" class="ev-pop" hidden>'
        f'{_csrf_field(csrf)}{_view_fields(page)}'
        '<input type="hidden" name="uid" value=""><input type="hidden" name="slot" value="">'
        '<input type="hidden" name="dj" value="">'
        '<div data-info></div>'
        f'<div data-confirm hidden><p class="ev-cap">{_e(CANCEL_TEXT)}</p>'
        '<button type="submit" class="btn red sm">Yes, cancel it</button> '
        '<button type="button" class="btn g sm" data-back>Back</button></div></form>'
    )


def _event_form(page: OverviewPage, csrf: str) -> str:
    return (
        '<form id="ev-event-form" method="post" action="/events/cancel-event" class="ev-pop" '
        f'hidden>{_csrf_field(csrf)}{_view_fields(page)}'
        '<input type="hidden" name="uid" value="">'
        f'<div data-info><h4 data-title></h4><p class="ev-cap">{_e(EVENT_INFO_TEXT)}</p>'
        '<dl data-people></dl>'
        '<div class="racts"><button type="button" class="btn red sm" data-ask>Cancel event'
        '</button><button type="button" class="btn g sm" data-close>Close</button></div></div>'
        f'<div data-confirm hidden><p class="ev-cap">{_e(EVENT_CONFIRM_TEXT)}</p>'
        '<button type="submit" class="btn red sm">Yes, cancel event</button> '
        '<button type="button" class="btn g sm" data-back>Back</button></div></form>'
    )


def _view_fields(page: OverviewPage) -> str:
    past = '<input type="hidden" name="past" value="1">' if page.view.past else ""
    return f'{past}<input type="hidden" name="order" value="{_e(page.view.order)}">'


def _cards(page: OverviewPage) -> str:
    data = {
        str(dj_id): {"name": c.name, "discord": c.discord, "bookings": c.bookings}
        for dj_id, c in page.cards.items()
    }
    return f'<div id="ev-cards" data-cards="{_e(json.dumps(data))}" hidden></div>'


def render_events(
    page: OverviewPage,
    csrf: str,
    message: ActionResult | None = None,
) -> str:
    view = page.view
    today_text = view.today.strftime("%d.%m.%Y") if view.today else ""
    body = _sub_head(csrf) + "<h2>Event overview</h2>" + _message(message) + _top_bar(page)
    if not view.scheduled.rows and not view.other.rows:
        body += '<p class="muted">No events to show.</p>'
    if view.scheduled.rows:
        body += "<h3>Scheduled events</h3>" + _table(view.scheduled, today_text)
    if view.other.rows:
        body += (
            '<h3>Other events <small class="muted">(created by hand)</small></h3>'
            + _table(view.other, today_text)
        )
    body += (
        _book_form(page, csrf) + _cancel_form(page, csrf) + _event_form(page, csrf)
        + _cards(page)
    )
    return _page(body, script=EVENTS_SCRIPT)
