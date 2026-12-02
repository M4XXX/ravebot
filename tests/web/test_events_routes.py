"""Tests for the event overview routes (page, book, cancel, script)."""
import datetime

import aiohttp
import pytest

from bot.notion.models import SlotInfo
from bot.results import ActionResult
from bot.web.auth import SessionManager
from bot.web.events_overview import BAD_SLOT, CHANGED, NO_DJ, OverviewPage, build_view
from tests.notion.factories import make_event
from tests.web.test_app import FakeService, _auth, make_client

TODAY = datetime.date(2026, 12, 2)
EVENT = make_event(
    event_id="2026-12-05 Rave", page_id="uid-1", date=datetime.date(2026, 12, 5),
    slot_count=3, slots=[SlotInfo("uid-1:1", 1, "7", "Kix", 7)],
)


class FakeEvents:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.result = ActionResult(True, "Done.")
        self.views: list[tuple] = []

    async def page(self, past, order):
        self.views.append((past, order))
        return OverviewPage(build_view([EVENT], set(), TODAY, past, order), [(7, "Kix")], {})

    async def book(self, uid, slot, dj_id):
        self.calls.append(("book", uid, slot, dj_id))
        return self.result

    async def cancel(self, uid, slot, dj_id):
        self.calls.append(("cancel", uid, slot, dj_id))
        return self.result

    async def cancel_event(self, uid):
        self.calls.append(("cancel_event", uid))
        return self.result


def _service() -> FakeService:
    service = FakeService()
    service.events = FakeEvents()
    return service


def _form(csrf: str, **fields) -> aiohttp.FormData:
    form = aiohttp.FormData()
    form.add_field("csrf", csrf)
    for key, value in fields.items():
        form.add_field(key, value)
    return form


async def test_page_requires_login() -> None:
    async with make_client(_service()) as client:
        get = await client.get("/events", allow_redirects=False)
        post = await client.post("/events/book", data={"uid": "x"}, allow_redirects=False)
    assert get.status == 303 and get.headers["Location"] == "/login"
    assert post.status == 303


async def test_page_lists_events_and_reads_view_params() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.get("/events?past=1&order=desc", headers=headers)
        text = await resp.text()
        await client.get("/events?past=yes&order=sideways", headers=headers)
    assert resp.status == 200 and "2026-12-05 Rave" in text and "Kix" in text
    assert service.events.views == [(True, "desc"), (False, "asc")]


@pytest.mark.parametrize("path", ["/events/book", "/events/cancel", "/events/cancel-event"])
async def test_post_without_csrf_refused(path) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            path, headers=headers, data=_form("wrong", uid="uid-1", slot="2", dj="7")
        )
    assert resp.status == 403 and service.events.calls == []


async def test_book_redirects_with_done_and_kept_view() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/events/book", headers=headers, allow_redirects=False,
            data=_form(csrf, uid="uid-1", slot="2", dj="-3", past="1", order="desc"),
        )
    assert resp.status == 303
    assert resp.headers["Location"] == "/events?done=booked&past=1&order=desc"
    assert service.events.calls == [("book", "uid-1", 2, -3)]


async def test_cancel_redirects_with_done() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/events/cancel", headers=headers, allow_redirects=False,
            data=_form(csrf, uid="uid-1", slot="1", dj="7", order="asc"),
        )
    assert resp.headers["Location"] == "/events?done=cancelled"
    assert service.events.calls == [("cancel", "uid-1", 1, 7)]


async def test_done_messages_shown() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(_service(), sessions) as client:
        booked = await (await client.get("/events?done=booked", headers=headers)).text()
        gone = await (await client.get("/events?done=cancelled", headers=headers)).text()
        other = await (await client.get("/events?done=<b>x", headers=headers)).text()
    assert "The DJ is booked." in booked and "The booking is cancelled." in gone
    assert "&lt;b&gt;x" not in other and "<b>x" not in other


async def test_book_error_renders_page_400() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.events.result = ActionResult(False, "Slot 2 is already booked.")
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/events/book", headers=headers, data=_form(csrf, uid="uid-1", slot="2", dj="5")
        )
        text = await resp.text()
    assert resp.status == 400
    assert "Slot 2 is already booked." in text and "Scheduled events" in text


async def test_cancel_changed_holder_400() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.events.result = ActionResult(False, CHANGED)
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/events/cancel", headers=headers, data=_form(csrf, uid="uid-1", slot="1", dj="8")
        )
        text = await resp.text()
    assert resp.status == 400 and CHANGED in text


@pytest.mark.parametrize(
    ("slot", "dj", "text"), [("x", "7", BAD_SLOT), ("2", "x", NO_DJ), ("", "7", BAD_SLOT)]
)
async def test_non_integer_fields_400(slot, dj, text) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/events/book", headers=headers, data=_form(csrf, uid="uid-1", slot=slot, dj=dj)
        )
        body = await resp.text()
    assert resp.status == 400 and text in body and service.events.calls == []


async def test_maintenance_refuses_post_503() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.maintenance = lambda: "A backup import is running."
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/events/book", headers=headers, data=_form(csrf, uid="uid-1", slot="2", dj="7")
        )
        text = await resp.text()
    assert resp.status == 503 and "A backup import is running." in text
    assert service.events.calls == []


async def test_not_ready_without_service_503() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(FakeService(), sessions) as client:
        resp = await client.get("/events", headers=headers)
        text = await resp.text()
    assert resp.status == 503 and "The event overview is not ready yet." in text


async def test_page_not_ready_when_service_has_no_data_503() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = _service()

    async def no_page(past, order):
        return None

    service.events.page = no_page
    async with make_client(service, sessions) as client:
        resp = await client.get("/events", headers=headers)
        text = await resp.text()
    assert resp.status == 503 and "The event overview is not ready yet." in text


async def test_script_served_behind_login() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(_service(), sessions) as client:
        anon = await client.get("/static/events.js", allow_redirects=False)
        ok = await client.get("/static/events.js", headers=headers)
        text = await ok.text()
    assert anon.status == 303
    assert ok.status == 200 and ok.content_type == "text/javascript" and "ev-book" in text


async def test_dashboard_has_event_overview_tile() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(_service(), sessions) as client:
        dash = await (await client.get("/", headers=headers)).text()
    assert 'href="/events"' in dash and "Event overview" in dash


async def test_cancel_event_shows_the_result_on_the_page() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.events.result = ActionResult(True, "2026-12-05 Rave is canceled. Kix <got> a DM.")
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/events/cancel-event", headers=headers,
            data=_form(csrf, uid="uid-1", past="1", order="desc"),
        )
        text = await resp.text()
    assert resp.status == 200 and 'class="msg ok"' in text
    assert "Kix &lt;got&gt; a DM." in text
    assert service.events.calls == [("cancel_event", "uid-1")]
    assert service.events.views[-1] == (True, "desc")


async def test_cancel_event_failure_400() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.events.result = ActionResult(False, "This event is over. Its slots cannot be changed.")
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/events/cancel-event", headers=headers, data=_form(csrf, uid="uid-1")
        )
        text = await resp.text()
    assert resp.status == 400 and "This event is over." in text


async def test_cancel_event_refused_in_maintenance_503() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.maintenance = lambda: "A backup import is running."
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/events/cancel-event", headers=headers, data=_form(csrf, uid="uid-1")
        )
    assert resp.status == 503 and service.events.calls == []
