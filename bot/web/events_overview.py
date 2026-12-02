"""Event overview of the admin page: the view model (two tables) and its data service.

Scheduled events that share the most common slot grid form the first table; events made
by hand and scheduled events with another grid form the second, each grid with its own
header. Booking and cancelling go through ``AdminBookingService`` like the slash commands.
"""
from __future__ import annotations

import datetime
from collections import Counter
from dataclasses import dataclass

from bot.notion.models import FINISHED_STATUSES, EventInfo
from bot.ui import texts


@dataclass(frozen=True)
class SlotCell:
    number: int  # 1-based
    dj_id: int | None  # holder's discord_user_id (negative: guest)
    dj_name: str | None


@dataclass(frozen=True)
class EventRow:
    uid: str
    event_id: str
    date_text: str
    status_text: str
    full: bool
    past: bool
    manual: bool
    genre: str | None
    location: str | None
    notes: str | None
    grid: tuple[str, ...]
    slots: tuple[SlotCell, ...]


@dataclass(frozen=True)
class Table:
    rows: list[EventRow]


@dataclass(frozen=True)
class OverviewView:
    scheduled: Table
    other: Table
    past: bool
    order: str  # "asc" | "desc"


def is_past(event: EventInfo, today: datetime.date) -> bool:
    return event.date < today or event.status in FINISHED_STATUSES


def grid_of(event: EventInfo) -> tuple[str, ...]:
    return tuple(texts.plain_time(event, i) for i in range(event.slot_count))


def event_row(event: EventInfo, manual: bool, today: datetime.date) -> EventRow:
    by_number = event.resolved_slots()
    cells: list[SlotCell] = []
    for number in range(1, event.slot_count + 1):
        slot = by_number.get(number)
        if slot is not None and slot.discord_id is not None:
            cells.append(SlotCell(number, slot.discord_id, slot.dj_name))
        else:
            cells.append(SlotCell(number, None, None))
    open_count = sum(1 for c in cells if c.dj_id is None)
    past = is_past(event, today)
    if event.status in FINISHED_STATUSES:
        status = event.status or ""
    else:
        status = "Full" if open_count == 0 else f"{open_count} open"
    return EventRow(
        uid=event.page_id,
        event_id=event.event_id,
        date_text=event.date.strftime("%a %d.%m.%Y"),
        status_text=status,
        full=open_count == 0,
        past=past,
        manual=manual,
        genre=event.genre,
        location=event.location,
        notes=event.notes,
        grid=grid_of(event),
        slots=tuple(cells),
    )


def _reference_grid(events: list[EventInfo]) -> tuple[str, ...] | None:
    """The most common grid; a tie goes to the grid of the earliest event."""
    if not events:
        return None
    grids = [grid_of(e) for e in events]
    counts = Counter(grids)
    best = max(counts.values())
    return next(g for g in grids if counts[g] == best)


def build_view(
    events: list[EventInfo],
    manual_ids: set[str],
    today: datetime.date,
    past: bool,
    order: str,
) -> OverviewView:
    order = "desc" if order == "desc" else "asc"
    shown = sorted(
        (e for e in events if past or not is_past(e, today)),
        key=lambda e: (e.date, e.start, e.page_id),
    )
    scheduled = [e for e in shown if e.page_id not in manual_ids]
    reference = _reference_grid(scheduled)
    first: list[EventRow] = []
    second: list[EventRow] = []
    for event in shown:
        manual = event.page_id in manual_ids
        row = event_row(event, manual, today)
        if not manual and row.grid == reference:
            first.append(row)
        else:
            second.append(row)
    if order == "desc":
        first.reverse()
        second.reverse()
    return OverviewView(Table(first), Table(second), past, order)


def needs_header(table: Table, index: int) -> bool:
    """A header row goes before the first row and wherever the grid changes."""
    return index == 0 or table.rows[index].grid != table.rows[index - 1].grid
