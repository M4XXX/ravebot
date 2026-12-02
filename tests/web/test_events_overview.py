"""Tests for the event overview view model (tables, grids, status, filter, sort)."""
import datetime

from bot.notion.models import SlotInfo
from bot.web.events_overview import SlotCell, build_view, event_row, is_past, needs_header
from tests.notion.factories import make_event

TODAY = datetime.date(2026, 12, 2)
DAY = datetime.timedelta(days=1)


def _slot(uid: str, number: int, dj_id: int, name: str) -> SlotInfo:
    return SlotInfo(f"{uid}:{number}", number, str(dj_id), name, dj_id)


def _sched(uid: str, date: datetime.date, **kw) -> object:
    kw.setdefault("slot_count", 4)
    kw.setdefault("slot_minutes", 90)
    return make_event(event_id=uid, page_id=uid, date=date, **kw)


def test_status_summary_full_open_and_finished() -> None:
    open_ev = _sched("a", TODAY + DAY, slots=[_slot("a", 1, 1, "X"), _slot("a", 3, 2, "Y")])
    full_ev = _sched(
        "b", TODAY + DAY, slot_count=2, slots=[_slot("b", 1, 1, "X"), _slot("b", 2, 2, "Y")]
    )
    done_ev = _sched("c", TODAY + DAY, status="Done")
    row = event_row(open_ev, False, TODAY)
    full_row = event_row(full_ev, False, TODAY)
    done_row = event_row(done_ev, False, TODAY)
    assert row.status_text == "2 open" and not row.full
    assert full_row.status_text == "Full" and full_row.full
    assert done_row.status_text == "Done" and done_row.past


def test_today_with_done_status_is_past() -> None:
    assert is_past(make_event(date=TODAY, status="Done"), TODAY)
    assert is_past(make_event(date=TODAY, status="Canceled"), TODAY)
    assert is_past(make_event(date=TODAY - DAY, status="Planned"), TODAY)
    assert not is_past(make_event(date=TODAY, status="Planned"), TODAY)


def test_past_events_hidden_unless_requested() -> None:
    evs = [_sched("yesterday", TODAY - DAY), _sched("tomorrow", TODAY + DAY)]
    hidden = build_view(evs, set(), TODAY, False, "asc")
    shown = build_view(evs, set(), TODAY, True, "asc")
    assert [r.event_id for r in hidden.scheduled.rows] == ["tomorrow"]
    assert [r.event_id for r in shown.scheduled.rows] == ["yesterday", "tomorrow"]
    assert shown.past and not hidden.past


def test_order_desc_reverses_both_tables() -> None:
    evs = [
        _sched("s1", TODAY + DAY),
        _sched("s2", TODAY + 2 * DAY),
        make_event(event_id="m1", page_id="m1", date=TODAY + DAY),
        make_event(event_id="m2", page_id="m2", date=TODAY + 3 * DAY),
    ]
    view = build_view(evs, {"m1", "m2"}, TODAY, False, "desc")
    assert view.order == "desc"
    assert [r.uid for r in view.scheduled.rows] == ["s2", "s1"]
    assert [r.uid for r in view.other.rows] == ["m2", "m1"]
    assert build_view(evs, {"m1", "m2"}, TODAY, False, "weird").order == "asc"


def test_manual_events_go_to_other_table() -> None:
    sched = _sched("s", TODAY + DAY)
    manual = _sched("m", TODAY + 2 * DAY)
    view = build_view([sched, manual], {"m"}, TODAY, False, "asc")
    assert [r.uid for r in view.scheduled.rows] == ["s"]
    assert [r.uid for r in view.other.rows] == ["m"] and view.other.rows[0].manual


def test_scheduled_event_with_other_grid_goes_to_other_table() -> None:
    evs = [_sched(f"s{i}", TODAY + i * DAY) for i in range(1, 4)]
    odd = _sched("odd", TODAY + 5 * DAY, start=datetime.time(21, 0))
    view = build_view([*evs, odd], set(), TODAY, False, "asc")
    assert [r.uid for r in view.other.rows] == ["odd"] and not view.other.rows[0].manual
    assert view.scheduled.rows[0].grid == ("20:00", "21:30", "23:00", "00:30")
    assert len(view.scheduled.rows) == 3


def test_reference_grid_tie_goes_to_earliest_event() -> None:
    first = _sched("first", TODAY + DAY, start=datetime.time(19, 0))
    second = _sched("second", TODAY + 2 * DAY)
    view = build_view([second, first], set(), TODAY, False, "asc")
    assert [r.uid for r in view.scheduled.rows] == ["first"]


def test_header_only_when_grid_changes() -> None:
    a1 = make_event(event_id="a1", page_id="a1", date=TODAY + DAY)
    a2 = make_event(event_id="a2", page_id="a2", date=TODAY + 2 * DAY)
    b = make_event(event_id="b", page_id="b", date=TODAY + 3 * DAY, slot_count=2)
    view = build_view([a1, a2, b], {"a1", "a2", "b"}, TODAY, False, "asc")
    assert [needs_header(view.other, i) for i in range(3)] == [True, False, True]


def test_slot_cells_carry_holder() -> None:
    ev = make_event(page_id="u", slot_count=2, slots=[_slot("u", 1, -3, "Guesty")])
    row = event_row(ev, False, TODAY)
    assert row.slots == (SlotCell(1, -3, "Guesty"), SlotCell(2, None, None))
    assert row.date_text == ev.date.strftime("%a %d.%m.%Y")


def test_finished_future_event_groups_with_past() -> None:
    old = _sched("old", TODAY - DAY, status="Done")
    canceled = _sched("canceled", TODAY + 2 * DAY, status="Canceled")
    soon = _sched("soon", TODAY + DAY)
    later = _sched("later", TODAY + 3 * DAY)
    asc = build_view([old, canceled, soon, later], set(), TODAY, True, "asc")
    assert [r.uid for r in asc.scheduled.rows] == ["old", "canceled", "soon", "later"]
    desc = build_view([old, canceled, soon, later], set(), TODAY, True, "desc")
    assert [r.uid for r in desc.scheduled.rows] == ["later", "soon", "canceled", "old"]
