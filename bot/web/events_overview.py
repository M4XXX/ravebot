"""Event overview of the admin page: the view model (two tables) and its data service.

Scheduled events that share the most common slot grid form the first table; events made
by hand and scheduled events with another grid form the second, each grid with its own
header. Booking and cancelling go through ``AdminBookingService`` like the slash commands.
"""
from __future__ import annotations

import datetime
import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from bot.db import djs, manual_events
from bot.db import events as db_events
from bot.notion.models import FINISHED_STATUSES, EventInfo
from bot.results import ActionResult, Change
from bot.timezone import local_today
from bot.ui import texts
from bot.web.app import ADMIN_NAME

logger = logging.getLogger(__name__)

GUEST_TEXT = "Guest (no Discord)"
NO_EVENT = "This event no longer exists. Reload the page."
PAST_EVENT = "This event is over. Its slots cannot be changed."
BAD_SLOT = "This slot does not exist. Reload the page."
NO_DJ = "This DJ is not in the DJ list anymore. Reload the page."
CHANGED = "The booking changed meanwhile. Reload the page."
NOT_READY = "The bot is not ready yet. Try again in a moment."
AMBIGUOUS = (
    "Another event has the same name (apart from upper and lower case), so the bot cannot "
    "tell them apart. Rename one of them first."
)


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
    today: datetime.date | None = None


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
    # Finished events (also a canceled one dated later) sort with the past ones
    shown = sorted(
        (e for e in events if past or not is_past(e, today)),
        key=lambda e: (not is_past(e, today), e.date, e.start, e.page_id),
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
    return OverviewView(Table(first), Table(second), past, order, today)


def needs_header(table: Table, index: int) -> bool:
    """A header row goes before the first row and wherever the grid changes."""
    return index == 0 or table.rows[index].grid != table.rows[index - 1].grid


@dataclass(frozen=True)
class DjCard:
    dj_id: int
    name: str
    discord: str | None  # Discord display name, GUEST_TEXT or None
    bookings: list[str]  # upcoming bookings, soonest first


@dataclass(frozen=True)
class OverviewPage:
    view: OverviewView
    djs: list[tuple[int, str]]  # the DJ list (id, name) for the book popup
    cards: dict[int, DjCard]  # every DJ that holds a slot in the shown rows


def _booking_line(event: EventInfo, number: int) -> str:
    return (
        f"{event.event_id} · {event.date.strftime('%a %d.%m.%Y')} · Slot {number} · "
        f"{texts.plain_time(event, number - 1)}"
    )


class EventsOverviewService:
    """Reads the page data and books or cancels through ``AdminBookingService``."""

    def __init__(
        self,
        ctx: Any,
        name_of: Callable[[int], str | None],
        today: Callable[[], datetime.date] = local_today,
    ) -> None:
        self._ctx = ctx
        self._name_of = name_of  # cached Discord name only: no Discord call per DJ
        self._today = today

    def _discord_name(self, dj_id: int) -> str | None:
        if dj_id < 0:
            return GUEST_TEXT
        try:
            return self._name_of(dj_id)
        except Exception:
            logger.warning("Could not look up a DJ for the event overview", exc_info=True)
            return None

    async def page(self, past: bool, order: str) -> OverviewPage | None:
        """The page data, or None while the database is not open yet."""
        db = self._ctx.db
        if db is None:
            return None
        events = await db_events.list_events(db, include_past=past)
        manual = await manual_events.get_manual_page_ids(db, [e.page_id for e in events])
        rows = await djs.get_all_dj_rows(db)
        today = self._today()
        view = build_view(events, manual, today, past, order)
        holders: dict[int, str] = {}
        for row in [*view.scheduled.rows, *view.other.rows]:
            for cell in row.slots:
                if cell.dj_id is not None:
                    holders.setdefault(cell.dj_id, cell.dj_name or str(cell.dj_id))
        upcoming = sorted(
            (e for e in events if not is_past(e, today)), key=lambda e: (e.date, e.start)
        )
        cards: dict[int, DjCard] = {}
        for dj_id in holders:
            discord = self._discord_name(dj_id)
            lines = [
                _booking_line(e, number)
                for e in upcoming
                for number, slot in sorted(e.resolved_slots().items())
                if slot.discord_id == dj_id and number <= e.slot_count
            ]
            cards[dj_id] = DjCard(dj_id, holders[dj_id], discord, lines)
        dj_list = [(r["discord_user_id"], r["dj_name"]) for r in rows]
        return OverviewPage(view, dj_list, cards)

    async def _target(self, uid: str, slot: int | None = None) -> EventInfo | str:
        """The event to change, or the error text. Reads the upcoming events only (the ones
        AdminBookingService searches), plus the clicked event when it is not among them."""
        events = await db_events.list_events(self._ctx.db)
        event = next((e for e in events if e.page_id == uid), None)
        if event is None:
            gone = await db_events.get_event(self._ctx.db, uid) is None
            return NO_EVENT if gone else PAST_EVENT
        if is_past(event, self._today()):
            return PAST_EVENT
        if slot is not None and not 1 <= slot <= event.slot_count:
            return BAD_SLOT
        # AdminBookingService and EventCancelService find the event by its id,
        # case-insensitive, first match
        key = event.event_id.casefold()
        if any(e.page_id != uid and e.event_id.casefold() == key for e in events):
            return AMBIGUOUS
        return event

    async def book(self, uid: str, slot: int, dj_id: int) -> ActionResult:
        booking = self._ctx.admin_booking_service
        if booking is None or self._ctx.db is None:
            return ActionResult(False, NOT_READY)
        event = await self._target(uid, slot)
        if isinstance(event, str):
            return ActionResult(False, event)
        held = event.resolved_slots().get(slot)
        if held is not None and held.discord_id is not None:
            # force_slot_holder would replace a DJ who booked after the page was loaded
            return ActionResult(False, CHANGED)
        rows = await djs.get_all_dj_rows(self._ctx.db)
        name = next((r["dj_name"] for r in rows if r["discord_user_id"] == dj_id), None)
        if name is None:
            return ActionResult(False, NO_DJ)
        ok, message = await booking.book_slot_override(
            admin_name=ADMIN_NAME, dj_id=dj_id, dj_name=name,
            event_name=event.event_id, slot_num=slot,
        )
        if not ok:
            return ActionResult(False, message)
        return ActionResult(
            True, f"{name} is booked into slot {slot} of {event.event_id}.",
            change=Change(f"booked {name} into slot {slot} of {event.event_id}"),
        )

    async def cancel(self, uid: str, slot: int, dj_id: int) -> ActionResult:
        booking = self._ctx.admin_booking_service
        if booking is None or self._ctx.db is None:
            return ActionResult(False, NOT_READY)
        event = await self._target(uid, slot)
        if isinstance(event, str):
            return ActionResult(False, event)
        holder = event.resolved_slots().get(slot)
        if holder is None or holder.discord_id != dj_id:
            return ActionResult(False, CHANGED)
        name = holder.dj_name or str(dj_id)
        ok, message = await booking.cancel_slot_override(
            admin_name=ADMIN_NAME, dj_id=dj_id, dj_name=name,
            event_name=event.event_id, slot_num=slot,
        )
        if not ok:
            return ActionResult(False, message)
        return ActionResult(
            True, f"{name}'s booking in slot {slot} of {event.event_id} is cancelled.",
            change=Change(f"cancelled {name} from slot {slot} of {event.event_id}"),
        )

    async def cancel_event(self, uid: str) -> ActionResult:
        """Cancel the whole event through EventCancelService, like /cancel event."""
        service = getattr(self._ctx, "event_cancel_service", None)
        if service is None or self._ctx.db is None:
            return ActionResult(False, NOT_READY)
        event = await self._target(uid)
        if isinstance(event, str):
            return ActionResult(False, event)
        result = await service.cancel_event(ADMIN_NAME, event.event_id)
        change = None
        if result.ok:
            count = getattr(result, "count", 0) or None
            name = getattr(result, "event_id", None) or event.event_id
            change = Change(f"cancelled event {name}", count=count)
        return ActionResult(bool(result.ok), result.message, change=change)
