"""Tests for the event overview page markup."""
import datetime
import re

from bot.notion.models import SlotInfo
from bot.results import ActionResult
from bot.web.events_overview import DjCard, OverviewPage, build_view
from bot.web.events_page import render_events
from tests.notion.factories import make_event

TODAY = datetime.date(2026, 12, 2)
DAY = datetime.timedelta(days=1)


def _slot(uid: str, number: int, dj_id: int, name: str) -> SlotInfo:
    return SlotInfo(f"{uid}:{number}", number, str(dj_id), name, dj_id)


def _ev(uid: str, date: datetime.date, **kw):
    kw.setdefault("slot_count", 4)
    kw.setdefault("slot_minutes", 90)
    return make_event(event_id=uid, page_id=uid, date=date, **kw)


def _page(events, manual=(), past=False, order="asc", djs=None, cards=None) -> OverviewPage:
    view = build_view(list(events), set(manual), TODAY, past, order)
    return OverviewPage(view, [(-3, "Guesty"), (7, "Kix")] if djs is None else djs, cards or {})


FUTURE = _ev("uid-1", TODAY + DAY, slots=[_slot("uid-1", 1, 7, "Kix")])
OLD = _ev("uid-old", TODAY - DAY, status="Done", slots=[_slot("uid-old", 1, 7, "Kix")])


def test_headers_show_slot_times() -> None:
    html = render_events(_page([FUTURE]), "c")
    assert "Slot 2<small>21:30</small>" in html and "Slot 4<small>00:30</small>" in html
    assert "Scheduled events" in html and "Other events" not in html


def test_open_slot_button_only_for_future() -> None:
    html = render_events(_page([FUTURE, OLD], past=True), "c")
    assert 'class="ev-book" data-uid="uid-1" data-slot="2" data-time="21:30"' in html
    assert html.count('class="ev-book"') == 3  # slots 2-4 of the future event only
    assert 'class="ev-off"' in html


def test_booked_name_button_and_past_flag() -> None:
    html = render_events(_page([FUTURE, OLD], past=True), "c")
    assert 'class="ev-dj" data-uid="uid-1" data-slot="1" data-dj="7" data-past="0">Kix<' in html
    assert 'data-uid="uid-old" data-slot="1" data-dj="7" data-past="1"' in html
    assert "ev-past-row" in html


def test_other_table_repeats_header_on_grid_change() -> None:
    m1 = _ev("m1", TODAY + DAY, start=datetime.time(19, 0), slot_count=3, slot_minutes=60)
    m2 = _ev("m2", TODAY + 2 * DAY, start=datetime.time(22, 0), slot_count=2, slot_minutes=120)
    html = render_events(_page([FUTURE, m1, m2], manual={"m1", "m2"}), "c")
    assert html.count("<th>Slot 1<small>") == 3
    assert "Other events" in html and "(created by hand)" in html
    assert "Slot 2<small>00:00</small>" in html and html.count('class="ev-tag"') == 2


def test_separator_only_with_past_and_upcoming() -> None:
    assert 'class="ev-sep"' in render_events(_page([FUTURE, OLD], past=True), "c")
    assert "today 02.12.2026" in render_events(_page([FUTURE, OLD], past=True), "c")
    assert 'class="ev-sep"' not in render_events(_page([FUTURE]), "c")


def test_escaping_everywhere() -> None:
    nasty = _ev(
        "A<b>", TODAY + DAY, notes="<script>x</script>", genre='"G"&',
        slots=[_slot("A<b>", 1, 9, '<b>"X"&')],
    )
    cards = {9: DjCard(9, '<b>"X"&', None, ['A<b> · Slot 1'])}
    html = render_events(_page([nasty], cards=cards), "c")
    assert "<b>" not in html and "<script>x" not in html
    assert "&lt;b&gt;&quot;X&quot;&amp;" in html and "&lt;script&gt;" in html
    assert "&quot;G&quot;&amp;" in html


def test_cards_embedded_as_json_attribute() -> None:
    cards = {7: DjCard(7, "Kix", "kix.disc", ["uid-1 · Sat 03.12.2026 · Slot 1 · 20:00"])}
    html = render_events(_page([FUTURE], cards=cards), "c")
    found = re.search(r'id="ev-cards" data-cards="([^"]*)"', html)
    assert found and "kix.disc" in found.group(1) and "&quot;7&quot;" in found.group(1)


def test_empty_states() -> None:
    assert "No events to show." in render_events(_page([]), "c")
    html = render_events(_page([FUTURE], djs=[]), "c")
    assert "The DJ list is empty." in html and 'type="submit" name="dj"' not in html


def test_book_and_cancel_forms() -> None:
    html = render_events(_page([FUTURE], past=True, order="desc"), "tok")
    assert 'id="ev-book-form" method="post" action="/events/book"' in html
    assert 'id="ev-cancel-form" method="post" action="/events/cancel"' in html
    assert html.count('name="csrf" value="tok"') >= 3  # logout, book, cancel
    assert '<button type="submit" name="dj" value="-3">Guesty</button>' in html
    assert 'name="past" value="1"' in html and 'name="order" value="desc"' in html
    assert "like with /cancel dj slot" in html and 'href="/djs/edit?id=' not in html


def test_sort_and_past_links() -> None:
    html = render_events(_page([FUTURE]), "c")
    assert 'class="ev-past" href="/events?past=1&amp;order=asc" aria-checked="false"' in html
    assert 'class="ev-sort on" data-order="asc"' in html
    assert 'class="ev-sort" data-order="desc" href="/events?order=desc"' in html
    on = render_events(_page([FUTURE], past=True, order="desc"), "c")
    assert 'class="ev-past on" href="/events?order=desc" aria-checked="true"' in on


def test_message_and_script() -> None:
    html = render_events(_page([FUTURE]), "c", ActionResult(False, "Nope <x>"))
    assert 'class="msg err"' in html and "Nope &lt;x&gt;" in html
    assert '<script src="/static/events.js" defer>' in html
    assert "—" not in html


def test_separator_wording_follows_the_order() -> None:
    asc = render_events(_page([FUTURE, OLD], past=True, order="asc"), "c")
    desc = render_events(_page([FUTURE, OLD], past=True, order="desc"), "c")
    assert "past · today 02.12.2026 · upcoming" in asc
    assert "upcoming · today 02.12.2026 · past" in desc


def test_bar_carries_the_current_view_for_the_script() -> None:
    assert '<div class="ev-bar" data-past="0" data-order="asc">' in render_events(
        _page([FUTURE]), "c"
    )
    assert '<div class="ev-bar" data-past="1" data-order="desc">' in render_events(
        _page([FUTURE], past=True, order="desc"), "c"
    )


def test_one_separator_with_a_canceled_future_event() -> None:
    canceled = _ev("uid-c", TODAY + 2 * DAY, status="Canceled")
    later = _ev("uid-l", TODAY + 3 * DAY)
    html = render_events(_page([FUTURE, OLD, canceled, later], past=True), "c")
    assert html.count('class="ev-sep"') == 1


def test_status_is_a_cancel_button_only_on_upcoming_rows() -> None:
    guest = _ev("uid-g", TODAY + 2 * DAY, slots=[_slot("uid-g", 1, -3, "Guesty"),
                                                 _slot("uid-g", 2, 7, "Kix")])
    html = render_events(_page([guest, OLD], past=True), "c")
    found = re.search(r'<button type="button" class="ev-status ev-pill warn"([^>]*)>2 open<', html)
    assert found
    attrs = found.group(1)
    assert 'data-uid="uid-g"' in attrs and 'data-event="uid-g"' in attrs
    assert "data-date=\"" in attrs
    assert 'data-dm="[&quot;Kix&quot;]"' in attrs and 'data-hand="[&quot;Guesty&quot;]"' in attrs
    assert html.count('class="ev-status') == 1  # the Done row keeps a plain pill


def test_event_cancel_form() -> None:
    html = render_events(_page([FUTURE], past=True, order="desc"), "tok")
    form = html[html.index('id="ev-event-form"'):]
    form = form[: form.index("</form>")]
    assert 'method="post" action="/events/cancel-event"' in form
    assert 'name="csrf" value="tok"' in form and 'name="uid"' in form
    assert 'name="past" value="1"' in form and 'name="order" value="desc"' in form
    assert "Are you sure you want to cancel this event? This cannot be undone." in form
    assert ">Yes, cancel event</button>" in form and ">Cancel event</button>" in form


def test_status_button_escapes_names() -> None:
    nasty = _ev("A<b>", TODAY + DAY, slots=[_slot("A<b>", 1, 9, '<b>"X"&')])
    html = render_events(_page([nasty]), "c")
    assert "<b>" not in html and "&lt;b&gt;" in html
