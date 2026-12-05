"""Tests for the DJ pages of the admin page (routes, forms, uploads, limits)."""

import aiohttp
import pytest

from bot.services.dj_admin import DjResult
from bot.web.auth import SessionManager
from tests.notion.factories import make_event
from tests.web.test_app import FakeService, _auth, make_client

ROW = {
    "discord_user_id": -1, "dj_name": "Moonbeat <b>", "vrchat_name": "Moon",
    "stream_url_primary": "https://twitch.tv/moon", "stream_url_backup": None,
    "active_booking": False, "has_logo": True,
}
DISCORD_ROW = {**ROW, "discord_user_id": 123456789012345678, "dj_name": "Nova"}


class FakeDjs:
    def __init__(self) -> None:
        self.rows = [ROW, DISCORD_ROW]
        self.calls: list[tuple] = []
        self.result = DjResult(True, "Done.")
        self.bookings = []

    async def list_djs(self):
        return self.rows

    async def get_dj(self, dj_id):
        return next((r for r in self.rows if r["discord_user_id"] == dj_id), None)

    async def add_dj(self, **kwargs):
        self.calls.append(("add", kwargs))
        return self.result

    async def edit_dj(self, **kwargs):
        self.calls.append(("edit", kwargs))
        return self.result

    async def delete_dj(self, **kwargs):
        self.calls.append(("delete", kwargs))
        return self.result

    async def future_bookings(self, dj_id):
        return self.bookings


def _service() -> FakeService:
    service = FakeService()
    service.djs = FakeDjs()
    return service


def _form(csrf: str, **fields) -> aiohttp.FormData:
    form = aiohttp.FormData()
    form.add_field("csrf", csrf)
    for key, value in fields.items():
        if isinstance(value, tuple):
            form.add_field(key, value[1], filename=value[0], content_type="image/png")
        else:
            form.add_field(key, value)
    return form


async def test_dashboard_links_to_the_dj_page() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(_service(), sessions) as client:
        text = await (await client.get("/", headers=headers)).text()
    assert 'href="/djs"' in text


async def test_dj_list_escapes_and_marks_guests() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(_service(), sessions) as client:
        text = await (await client.get("/djs", headers=headers)).text()
    assert "Moonbeat &lt;b&gt;" in text and "<b>" not in text.split("Moonbeat")[1][:12]
    assert ">Guest<" in text and ">Discord<" in text
    assert 'href="/djs/add"' in text and 'action="/djs/add"' not in text
    assert 'type="file"' not in text


async def test_add_dj_with_logo_and_guest() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/djs/add",
            headers=headers,
            data=_form(csrf, name="Moon", link="twitch.tv/m", alt_link="", vrchat="",
                       discord_id="", logo=("l.png", b"PNGDATA")),
            allow_redirects=False,
        )
        assert resp.status == 303 and resp.headers["Location"] == "/djs?done=added"
    kind, kwargs = service.djs.calls[0]
    assert kind == "add" and kwargs["name"] == "Moon" and kwargs["discord_id"] is None
    assert kwargs["logo"] == b"PNGDATA"


async def test_add_dj_without_a_file_has_no_logo_and_bad_id_is_rejected() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        await client.post(
            "/djs/add", headers=headers,
            data=_form(csrf, name="A", link="https://a.b", discord_id="123456789012345678"),
        )
        resp = await client.post(
            "/djs/add", headers=headers,
            data=_form(csrf, name="B", link="https://a.b", discord_id="nope"),
        )
        assert resp.status == 400 and 'value="B"' in await resp.text()
    assert len(service.djs.calls) == 1
    assert service.djs.calls[0][1]["logo"] is None
    assert service.djs.calls[0][1]["discord_id"] == 123456789012345678


async def test_add_dj_failure_keeps_the_typed_values() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.djs.result = DjResult(False, "There is already a DJ called \"X\".")
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/djs/add", headers=headers, data=_form(csrf, name="X", link="https://a.b")
        )
        text = await resp.text()
    assert resp.status == 400 and "already a DJ" in text and 'value="https://a.b"' in text


async def test_dj_posts_need_csrf_and_login() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        bad = await client.post("/djs/add", headers=headers, data=_form("wrong", name="A"))
        assert bad.status == 403
        anon = await client.post(
            "/djs/delete", data={"id": "-1", "csrf": "x"}, allow_redirects=False
        )
        assert anon.status == 303 and anon.headers["Location"] == "/login"
    assert service.djs.calls == []


async def test_edit_form_and_save() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        page = await client.get("/djs/edit?id=-1", headers=headers)
        text = await page.text()
        assert page.status == 200 and 'value="https://twitch.tv/moon"' in text
        assert "A logo is saved" in text
        resp = await client.post(
            "/djs/edit", headers=headers,
            data=_form(csrf, id="-1", name="Moon", link="https://a.b", alt_link="", vrchat=""),
        )
        assert resp.status == 200
        missing = await client.get("/djs/edit?id=77", headers=headers)
        assert missing.status == 404
        junk = await client.get("/djs/edit?id=abc", headers=headers)
        assert junk.status == 404
    kind, kwargs = service.djs.calls[0]
    assert kind == "edit" and kwargs["dj_id"] == -1
    assert kwargs["fields"] == {"name": "Moon", "link": "https://a.b", "alt_link": "", "vrchat": ""}


async def test_edit_ignores_a_tampered_discord_id_field() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/djs/edit", headers=headers,
            data=_form(csrf, id="-1", discord_id="999", name="Moon", link="https://a.b",
                       alt_link="", vrchat=""),
        )
        assert resp.status == 200
    kind, kwargs = service.djs.calls[0]
    assert kind == "edit" and kwargs["dj_id"] == -1
    assert "discord_id" not in kwargs["fields"]


async def test_edit_failure_shows_the_form_again() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.djs.result = DjResult(False, "The DJ name is required.")
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/djs/edit", headers=headers,
            data=_form(csrf, id="-1", name="", link="https://a.b", alt_link="", vrchat=""),
        )
        text = await resp.text()
    assert resp.status == 400 and "name is required" in text and "Edit a DJ" in text


async def test_delete_confirm_lists_bookings_then_deletes() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.djs.bookings = [(make_event(event_id="Rave One"), 0)]
    async with make_client(service, sessions) as client:
        text = await (await client.get("/djs/delete?id=-1", headers=headers)).text()
        assert "Rave One" in text and "cancelled" in text
        resp = await client.post(
            "/djs/delete", headers=headers, data=_form(csrf, id="-1")
        )
        assert resp.status == 200
    assert service.djs.calls == [("delete", {"admin_name": "The admin page", "dj_id": -1})]


async def test_delete_confirm_bookings_read_failure_names_no_notion() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = _service()

    async def broken(dj_id):  # noqa: ANN001, ANN202
        raise OSError("db down")

    service.djs.future_bookings = broken
    async with make_client(service, sessions) as client:
        resp = await client.get("/djs/delete?id=-1", headers=headers)
        text = await resp.text()
    assert resp.status == 502
    assert "Could not read the bookings. Try again." in text


async def test_big_bodies_are_only_allowed_on_the_upload_routes() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    async with make_client(_service(), sessions) as client:
        big = await client.post(
            "/admins/add", headers=headers, data={"csrf": csrf, "id": "1" * 6000}
        )
        assert big.status == 413
        logo = await client.post(
            "/djs/add", headers=headers,
            data=_form(csrf, name="A", link="https://a.b", logo=("l.png", b"x" * 100_000)),
        )
        assert logo.status == 200
        huge = await client.post(
            "/djs/add", headers=headers,
            data=_form(csrf, name="A", link="https://a.b", logo=("l.png", b"x" * 7_000_000)),
        )
        assert huge.status == 413


async def test_logout_ends_the_session_for_a_copied_cookie_too() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    async with make_client(_service(), sessions) as client:
        await client.post("/logout", headers=headers, data={"csrf": csrf}, allow_redirects=False)
        resp = await client.get("/djs", headers=headers, allow_redirects=False)
    assert resp.status == 303 and resp.headers["Location"] == "/login"


@pytest.mark.parametrize(
    "method,path",
    [("GET", "/djs"), ("GET", "/djs/add"), ("GET", "/djs/edit?id=-1"), ("GET", "/djs/delete?id=-1"),
     ("POST", "/djs/add"), ("POST", "/djs/edit"), ("POST", "/djs/delete")],
)
async def test_every_dj_route_needs_login(method, path) -> None:
    service = _service()
    async with make_client(service) as client:
        resp = await client.request(method, path, data={"id": "-1", "csrf": "x"},
                                    allow_redirects=False)
    assert resp.status == 303 and resp.headers["Location"] == "/login"
    assert service.djs.calls == []


@pytest.mark.parametrize("path", ["/djs/add", "/djs/edit", "/djs/delete"])
async def test_every_dj_post_needs_csrf(path) -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post(path, headers=headers, data={"id": "-1", "csrf": "wrong"})
    assert resp.status == 403
    assert service.djs.calls == []


class _NotionService(FakeService):
    def __init__(self, problem):
        super().__init__()
        self.djs = FakeDjs()
        self.problem = problem
        self.recreated = 0

    def notion_problem(self):
        return self.problem

    async def recreate_notion(self):
        from bot.web.service import ActionResult

        self.recreated += 1
        self.problem = None
        return ActionResult(True, "New Notion databases were created.")


async def test_notion_card_only_when_databases_are_missing() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(_NotionService(None), sessions) as client:
        text = await (await client.get("/", headers=headers)).text()
        assert "Create new databases" not in text
        resp = await client.get("/notion/recreate", headers=headers, allow_redirects=False)
        assert resp.status == 303
    async with make_client(_NotionService("Events data source returned 404"), sessions) as c:
        text = await (await c.get("/", headers=headers)).text()
        assert "Notion databases not found" in text and "returned 404" in text
        assert 'href="/notion/recreate"' in text


async def test_recreate_needs_confirmation_csrf_and_login() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _NotionService("gone")
    async with make_client(service, sessions) as client:
        confirm = await (await client.get("/notion/recreate", headers=headers)).text()
        assert "Nothing is copied" in confirm and 'action="/notion/recreate"' in confirm
        bad = await client.post("/notion/recreate", headers=headers, data={"csrf": "x"})
        assert bad.status == 403
        anon = await client.post("/notion/recreate", data={"csrf": csrf}, allow_redirects=False)
        assert anon.status == 303
        assert service.recreated == 0
        ok = await client.post("/notion/recreate", headers=headers, data={"csrf": csrf})
        assert ok.status == 200 and "New Notion databases were created" in await ok.text()
    assert service.recreated == 1


@pytest.mark.parametrize(
    ("path", "fields"),
    [
        ("/djs/add", {"name": "Moon", "link": "https://a.b"}),
        ("/djs/edit", {"id": "-1", "name": "Moon", "link": "https://a.b"}),
        ("/djs/delete", {"id": "-1"}),
    ],
)
async def test_dj_writes_refused_in_maintenance(path, fields) -> None:
    from bot.ui import texts

    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.maintenance = lambda: texts.MAINTENANCE
    async with make_client(service, sessions) as client:
        resp = await client.post(path, headers=headers, data=_form(csrf, **fields))
        assert resp.status == 503
        assert texts.MAINTENANCE in await resp.text()
    assert service.djs.calls == []


async def test_add_dj_warnings_show_as_amber_notice() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.djs.result = DjResult(True, "Added.", ("Not a Twitch, YouTube or VRCDN link.",))
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/djs/add", headers=headers, data=_form(csrf, name="X", link="mixcloud.com/x")
        )
        text = await resp.text()
    assert resp.status == 200 and 'class="msg warn"' in text and "Not a Twitch" in text


async def test_dj_search_filters_by_name_and_counts() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = _service()
    service.djs.rows = [
        {**ROW, "discord_user_id": 1, "dj_name": "Orbit"},
        {**ROW, "discord_user_id": 2, "dj_name": "Nova Corvus"},
        {**ROW, "discord_user_id": 3, "dj_name": "Moonbeat"},
    ]
    async with make_client(service, sessions) as client:
        text = await (await client.get("/djs?q=or", headers=headers)).text()
    # Every row is sent (the live filter needs them); non-matching ones are hidden.
    assert "Orbit" in text and "Nova Corvus" in text
    assert 'data-name="moonbeat" hidden' in text and 'data-name="orbit" hidden' not in text
    assert "2 of 3 DJs match" in text
    assert 'data-filter="dj-list"' in text and 'data-name="orbit"' in text
    assert "data-filter-count" in text and 'name="q"' in text


async def test_dj_search_query_is_escaped() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(_service(), sessions) as client:
        text = await (await client.get(
            '/djs?q=<script>alert(1)</script>"%25', headers=headers
        )).text()
    assert "<script>alert" not in text and "&lt;script&gt;" in text
    assert "0 of 2 DJs match" in text


async def test_add_page_has_labelled_fields_and_hooks() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(_service(), sessions) as client:
        text = await (await client.get("/djs/add", headers=headers)).text()
    assert "max. 80 characters" in text and "up to 80" not in text
    assert ">DJ name</label>" in text and ">Discord user ID</label>" in text
    assert "\u2190 Back to the DJ list" in text and 'href="/djs"' in text
    for hook in ("data-dj-check", "data-dj-poster", "data-dj-discord", 'type="file"'):
        assert hook in text
    assert "onclick" not in text


async def test_refused_add_rerenders_the_add_page_with_values() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.djs.result = DjResult(False, "The DJ name is required.")
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/djs/add", headers=headers, allow_redirects=False,
            data=_form(csrf, name="Typed", link="my stream", vrchat="V"),
        )
        text = await resp.text()
    assert resp.status == 400 and "The DJ name is required." in text
    assert 'value="Typed"' in text and 'value="my stream"' in text
    assert "<h3>Add a DJ</h3>" in text


async def test_link_warning_shows_as_amber_notice_on_the_list() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.djs.result = DjResult(True, "Added.", ("Not a Twitch, YouTube or VRCDN link.",))
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/djs/add", headers=headers, allow_redirects=False,
            data=_form(csrf, name="A", link="mixcloud.com/x"),
        )
        text = await resp.text()
    assert resp.status == 200 and 'class="msg warn"' in text
    assert "Not a Twitch, YouTube or VRCDN link." in text and "DJ list" in text


async def test_add_route_needs_login_and_csrf_get_is_guarded() -> None:
    async with make_client(_service()) as client:
        resp = await client.get("/djs/add", allow_redirects=False)
    assert resp.status == 303 and resp.headers["Location"] == "/login"


async def test_edit_page_matches_the_add_page() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        edit = await (await client.get("/djs/edit?id=-1", headers=headers)).text()
        guest_row = DISCORD_ROW
        service.djs.rows.append({**guest_row, "discord_user_id": 5, "has_logo": False})
        plain = await (await client.get("/djs/edit?id=5", headers=headers)).text()
    assert "Edit a DJ" in edit and "Back to the DJ list" in edit
    for needle in (
        "data-dj-poster", "data-dj-discord", "data-dj-result", "/static/dj-form.js",
        'for="f-name"', 'for="f-link"', 'for="f-logo"', 'name="id" value="-1"',
        ">Save<", ">Cancel<", "A logo is saved",
    ):
        assert needle in edit, needle
    assert "Add DJ" not in edit
    assert 'value="Moonbeat &lt;b&gt;"' in edit
    # The Discord ID is shown read-only, and the page script loads its status.
    assert "data-dj-id" in edit and "readonly" in edit and "Guest" in edit
    assert "A logo is saved" not in plain


async def test_add_page_keeps_check_and_has_no_edit_parts() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(_service(), sessions) as client:
        text = await (await client.get("/djs/add", headers=headers)).text()
    assert "data-dj-check" in text and "Add DJ" in text and 'name="discord_id"' in text
    assert "data-dj-id" not in text and 'name="id"' not in text


# --- Discord user name -------------------------------------------------------------------

BOTH = "Enter either a Discord user ID or a Discord user name, not both."


async def test_add_page_has_id_and_name_with_the_check_button_level() -> None:
    from bot.web.pages import CSS

    sessions = SessionManager(secret=b"k" * 32)
    headers, _ = _auth(sessions)
    async with make_client(_service(), sessions) as client:
        text = await (await client.get("/djs/add", headers=headers)).text()
    row = text.split('<div class="idrow">', 1)[1].split('<div class="idhelp">', 1)[0]
    # ID input, name input and the Check button share the one row.
    assert 'name="discord_id"' in row and 'name="discord_name"' in row
    assert "data-dj-check" in row
    assert ">Discord user name</label>" in text
    assert "Optional \u00b7 the unique @name, not the server nickname" in text
    assert ".idrow{display:flex;gap:8px;align-items:flex-end;flex-wrap:wrap}" in CSS


async def test_add_with_a_name_passes_it_on() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/djs/add", headers=headers, allow_redirects=False,
            data=_form(csrf, name="A", link="https://a.b", discord_name="@Luna"),
        )
    assert resp.status == 303
    kind, kwargs = service.djs.calls[0]
    assert kind == "add" and kwargs["discord_name"] == "@Luna" and kwargs["discord_id"] is None


async def test_add_with_id_and_name_is_refused() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/djs/add", headers=headers, allow_redirects=False,
            data=_form(csrf, name="A", link="https://a.b",
                       discord_id="123456789012345678", discord_name="luna"),
        )
        text = await resp.text()
    assert resp.status == 400 and BOTH in text and service.djs.calls == []
    assert 'value="luna"' in text


async def test_guest_edit_shows_the_stored_name_and_saves_it() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    service.djs.rows = [{**ROW, "discord_name": "luna_dj"}, DISCORD_ROW]
    async with make_client(service, sessions) as client:
        page = await (await client.get("/djs/edit?id=-1", headers=headers)).text()
        plain = await (await client.get(
            "/djs/edit?id=123456789012345678", headers=headers)).text()
        resp = await client.post(
            "/djs/edit", headers=headers,
            data=_form(csrf, id="-1", name="Moon", link="https://a.b", alt_link="",
                       vrchat="", discord_name="new_name"),
        )
        assert resp.status == 200
    assert 'name="discord_name"' in page and 'value="luna_dj"' in page
    assert "data-dj-check" in page
    assert 'name="discord_name"' not in plain and "data-dj-check" not in plain
    _, kwargs = service.djs.calls[0]
    assert kwargs["fields"]["discord_name"] == "new_name"


async def test_edit_with_id_and_name_is_refused() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/djs/edit", headers=headers,
            data=_form(csrf, id="123456789012345678", discord_id="123456789012345678",
                       name="Nova", link="https://a.b", discord_name="luna"),
        )
        text = await resp.text()
    assert resp.status == 400 and BOTH in text and service.djs.calls == []


async def test_edit_of_a_discord_dj_passes_a_crafted_name_to_the_service() -> None:
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    service = _service()
    async with make_client(service, sessions) as client:
        await client.post(
            "/djs/edit", headers=headers,
            data=_form(csrf, id="123456789012345678", name="Nova", link="https://a.b",
                       discord_name="luna"),
        )
    _, kwargs = service.djs.calls[0]
    assert kwargs["fields"]["discord_name"] == "luna"  # the service refuses it
