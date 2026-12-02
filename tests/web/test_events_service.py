"""Tests for the event overview service: page data, admin book and cancel."""
import datetime
from types import SimpleNamespace

import pytest

from bot.notion.models import SlotInfo
from bot.web import events_overview as eo
from bot.web.events_overview import (
    BAD_SLOT,
    CHANGED,
    NO_DJ,
    NO_EVENT,
    NOT_READY,
    PAST_EVENT,
    EventsOverviewService,
)
from tests.notion.factories import make_event

TODAY = datetime.date(2026, 12, 2)
EVENT = make_event(
    event_id="2026-12-05 Rave", page_id="uid-1", date=datetime.date(2026, 12, 5),
    slot_count=3, slot_minutes=60,
    slots=[SlotInfo("uid-1:1", 1, "7", "Kix", 7)],
)
PAST = make_event(event_id="Old", page_id="uid-past", date=datetime.date(2026, 11, 1))
DJS = [
    {"discord_user_id": -3, "dj_name": "Guesty"},
    {"discord_user_id": 7, "dj_name": "Kix"},
    {"discord_user_id": 5, "dj_name": "Nova"},
]


class FakeBooking:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.result: tuple[bool, str] = (True, "")

    async def book_slot_override(self, admin_name, dj_id, dj_name, event_name, slot_num):
        self.calls.append(("book", admin_name, dj_id, dj_name, event_name, slot_num))
        return self.result

    async def cancel_slot_override(self, admin_name, dj_id, dj_name, event_name, slot_num):
        self.calls.append(("cancel", admin_name, dj_id, dj_name, event_name, slot_num))
        return self.result


reads: list[bool] = []


@pytest.fixture
def booking(monkeypatch) -> FakeBooking:
    reads.clear()
    async def list_events(db, *, include_past=False):
        reads.append(include_past)
        return [PAST, EVENT] if include_past else [EVENT]

    async def get_event(db, uid):
        return {e.page_id: e for e in (PAST, EVENT)}.get(uid)

    async def manual_ids(db, ids):
        return set()

    async def dj_rows(db):
        return DJS

    monkeypatch.setattr(eo.db_events, "list_events", list_events)
    monkeypatch.setattr(eo.db_events, "get_event", get_event)
    monkeypatch.setattr(eo.manual_events, "get_manual_page_ids", manual_ids)
    monkeypatch.setattr(eo.djs, "get_all_dj_rows", dj_rows)
    return FakeBooking()


def _svc(booking: FakeBooking, ready: bool = True, db: bool = True) -> EventsOverviewService:
    def name_of(user_id: int) -> str | None:
        return "kix.disc" if user_id == 7 else None

    ctx = SimpleNamespace(
        db=object() if db else None, admin_booking_service=booking if ready else None
    )
    return EventsOverviewService(ctx, name_of, today=lambda: TODAY)


async def test_book_calls_override_with_event_id_and_dj_list_name(booking) -> None:
    r = await _svc(booking).book("uid-1", 2, -3)
    assert r.ok and "Guesty" in r.message
    assert booking.calls == [("book", "The admin page", -3, "Guesty", "2026-12-05 Rave", 2)]


async def test_book_refuses_past_event(booking) -> None:
    r = await _svc(booking).book("uid-past", 1, 5)
    assert not r.ok and r.message == PAST_EVENT and booking.calls == []


async def test_book_unknown_dj_bad_slot_unknown_event(booking) -> None:
    svc = _svc(booking)
    assert (await svc.book("uid-1", 2, 999)).message == NO_DJ
    assert (await svc.book("uid-1", 9, 5)).message == BAD_SLOT
    assert (await svc.book("uid-1", 0, 5)).message == BAD_SLOT
    assert (await svc.book("nope", 1, 5)).message == NO_EVENT
    assert booking.calls == []


async def test_book_service_error_passed_through(booking) -> None:
    booking.result = (False, "Slot 2 is already booked.")
    r = await _svc(booking).book("uid-1", 2, 5)
    assert not r.ok and r.message == "Slot 2 is already booked."


async def test_not_ready_without_booking_service(booking) -> None:
    svc = _svc(booking, ready=False)
    assert (await svc.book("uid-1", 2, 5)).message == NOT_READY
    assert (await svc.cancel("uid-1", 1, 7)).message == NOT_READY


async def test_cancel_uses_current_holder(booking) -> None:
    r = await _svc(booking).cancel("uid-1", 1, 7)
    assert r.ok
    assert booking.calls == [("cancel", "The admin page", 7, "Kix", "2026-12-05 Rave", 1)]


async def test_cancel_refused_when_holder_changed(booking) -> None:
    svc = _svc(booking)
    assert (await svc.cancel("uid-1", 1, 8)).message == CHANGED
    assert (await svc.cancel("uid-1", 2, 7)).message == CHANGED  # slot open meanwhile
    assert (await svc.cancel("uid-past", 1, 7)).message == PAST_EVENT
    assert booking.calls == []


async def test_page_cards_and_discord_names(booking) -> None:
    page = await _svc(booking).page(False, "asc")
    assert [r.uid for r in page.view.scheduled.rows] == ["uid-1"]
    assert page.cards[7].discord == "kix.disc"
    assert page.cards[7].bookings == ["2026-12-05 Rave · Sat 05.12.2026 · Slot 1 · 20:00"]
    assert set(page.cards) == {7}
    assert page.djs == [(-3, "Guesty"), (7, "Kix"), (5, "Nova")]


async def test_page_guest_card_and_failed_lookup(booking, monkeypatch) -> None:
    guest_event = make_event(
        event_id="G", page_id="uid-g", date=datetime.date(2026, 12, 6),
        slot_count=2, slots=[SlotInfo("uid-g:1", 1, "-3", "Guesty", -3),
                             SlotInfo("uid-g:2", 2, "5", "Nova", 5)],
    )

    async def list_events(db, *, include_past=False):
        return [guest_event]

    monkeypatch.setattr(eo.db_events, "list_events", list_events)
    page = await _svc(booking).page(False, "asc")
    assert page.cards[-3].discord == "Guest (no Discord)"
    assert page.cards[5].discord is None


async def test_book_refuses_slot_taken_since_page_load(booking) -> None:
    r = await _svc(booking).book("uid-1", 1, 5)  # slot 1 is held by Kix (7)
    assert not r.ok and r.message == CHANGED and booking.calls == []


async def test_book_and_cancel_refuse_ambiguous_event_id(booking, monkeypatch) -> None:
    twin = make_event(
        event_id="2026-12-05 RAVE", page_id="uid-2", date=datetime.date(2026, 12, 6),
        slot_count=3, slots=[SlotInfo("uid-2:1", 1, "7", "Kix", 7)],
    )

    async def list_events(db, *, include_past=False):
        return [EVENT, twin]

    monkeypatch.setattr(eo.db_events, "list_events", list_events)
    svc = _svc(booking)
    assert (await svc.book("uid-2", 2, 5)).message == eo.AMBIGUOUS
    assert (await svc.cancel("uid-2", 1, 7)).message == eo.AMBIGUOUS
    assert booking.calls == []


async def test_page_reads_past_events_only_when_shown(booking) -> None:
    await _svc(booking).page(False, "asc")
    await _svc(booking).page(True, "asc")
    assert reads == [False, True]


async def test_post_reads_only_upcoming_events(booking) -> None:
    svc = _svc(booking)
    assert (await svc.book("uid-past", 1, 5)).message == PAST_EVENT
    assert (await svc.book("uid-1", 2, -3)).ok
    assert (await svc.cancel("uid-past", 1, 7)).message == PAST_EVENT
    assert reads == [False, False, False]


async def test_page_none_without_database(booking) -> None:
    assert await _svc(booking, db=False).page(False, "asc") is None


class FakeEventCancel:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.result = SimpleNamespace(ok=True, message="RaveBot canceled. Kix got a DM.")

    async def cancel_event(self, admin_name, event_name):
        self.calls.append((admin_name, event_name))
        return self.result


def _cancel_svc(booking, cancel=None) -> EventsOverviewService:
    svc = _svc(booking)
    svc._ctx.event_cancel_service = cancel
    return svc


async def test_cancel_event_calls_the_event_cancel_service(booking) -> None:
    cancel = FakeEventCancel()
    r = await _cancel_svc(booking, cancel).cancel_event("uid-1")
    assert r.ok and r.message == "RaveBot canceled. Kix got a DM."
    assert cancel.calls == [("The admin page", "2026-12-05 Rave")]


async def test_cancel_event_passes_a_failure_through(booking) -> None:
    cancel = FakeEventCancel()
    cancel.result = SimpleNamespace(ok=False, message="This event cannot be canceled.")
    r = await _cancel_svc(booking, cancel).cancel_event("uid-1")
    assert not r.ok and r.message == "This event cannot be canceled."


async def test_cancel_event_refuses_past_unknown_and_not_ready(booking) -> None:
    cancel = FakeEventCancel()
    svc = _cancel_svc(booking, cancel)
    assert (await svc.cancel_event("uid-past")).message == PAST_EVENT
    assert (await svc.cancel_event("nope")).message == NO_EVENT
    assert (await _cancel_svc(booking, None).cancel_event("uid-1")).message == NOT_READY
    assert cancel.calls == []


async def test_cancel_event_refuses_ambiguous_event_id(booking, monkeypatch) -> None:
    twin = make_event(event_id="2026-12-05 rave", page_id="uid-2", date=datetime.date(2026, 12, 6))

    async def list_events(db, *, include_past=False):
        return [EVENT, twin]

    monkeypatch.setattr(eo.db_events, "list_events", list_events)
    cancel = FakeEventCancel()
    assert (await _cancel_svc(booking, cancel).cancel_event("uid-2")).message == eo.AMBIGUOUS
    assert cancel.calls == []
