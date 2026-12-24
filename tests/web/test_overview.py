"""Tests for the landing page (bot/web/overview.py) and its route."""
import datetime
import re
import tomllib
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from bot.db.issues import IssueRow
from bot.db.outbox import OutboxStats
from bot.policy import BookingRules
from bot.web.app import create_app
from bot.web.auth import COOKIE_NAME, SessionManager
from bot.web.overview import (
    ChannelSettings,
    OverviewFacts,
    Permission,
    _tile_html,
    build_alerts,
    build_tiles,
    check_permissions,
    render_overview,
)
from bot.web.service import ActionResult, AdminRow, ServerInfo, SyncStatus, UserInfo

SHARED_TAG = '<script src="/static/admin-forms.js" defer></script>'

NOW = datetime.datetime(2026, 11, 20, 12, 30, tzinfo=datetime.UTC)
SERVER = ServerInfo(111111111111111111, "Rave Galaxy", "https://cdn.discordapp.com/i.png")


class Perms:
    def __init__(self, **missing: bool) -> None:
        self._missing = missing

    def __getattr__(self, name: str) -> bool:
        return not self._missing.get(name, False)


class Channel:
    def __init__(self, name: str, **missing: bool) -> None:
        self.name = name
        self._perms = Perms(**missing)

    def permissions_for(self, me):
        return self._perms


def _guild(**channels: Channel):
    by_id = {int(key[1:]): channel for key, channel in channels.items()}
    return SimpleNamespace(me=object(), get_channel=by_id.get)


def _by_name(lines: list[Permission]) -> dict[str, Permission]:
    return {line.name: line for line in lines}


def test_missing_manage_messages_names_the_management_channel() -> None:
    guild = _guild(c1=Channel("dj-booking"), c2=Channel("dj-management", manage_messages=True))
    lines = _by_name(
        check_permissions(
            guild, ChannelSettings(dj_channel=1, management_channel=2, members_intent=True)
        )
    )
    manage = lines["Manage messages"]
    assert not manage.ok and manage.missing_in == ("#dj-management",)
    assert manage.purpose == "delete duplicated messages"
    assert lines["Send messages"].ok and lines["Members access"].ok
    assert "Attach files" not in lines and "Read history" not in lines  # nothing to check


def test_unset_channels_are_skipped_and_members_line_stays() -> None:
    lines = check_permissions(_guild(), ChannelSettings())
    assert [line.name for line in lines] == ["Members access"]
    assert not lines[0].ok  # the intent is off


def test_attach_files_only_with_posters_and_read_history_for_poster_channel() -> None:
    guild = _guild(c3=Channel("announce", attach_files=True), c4=Channel("posters"))
    off = _by_name(check_permissions(guild, ChannelSettings(announcement_channel=3)))
    assert "Attach files" not in off
    on = _by_name(
        check_permissions(
            guild, ChannelSettings(announcement_channel=3, poster_channel=4, posters_on=True)
        )
    )
    assert on["Attach files"].missing_in == ("#announce",)
    assert on["Read history"].ok and on["Read history"].purpose == "poster images"


def test_deleted_channel_counts_as_missing() -> None:
    lines = _by_name(check_permissions(_guild(), ChannelSettings(dj_channel=9)))
    assert not lines["View channels"].ok
    assert lines["View channels"].missing_in == ("channel 9",)


def _status(enabled=True, issues=(), **kw):
    values = {
        "enabled": enabled, "last_run": NOW, "last_error": None,
        "outbox": OutboxStats(0, None, None), "issues": list(issues),
        "problem": None, "maintenance": None,
    }
    values.update(kw)
    return SyncStatus(**values)


def _issue():
    return IssueRow(
        id=7, kind="conflict", entity="dj", entity_key="42", summary="x",
        pg_payload={}, notion_payload={}, created_at=NOW, resolved_at=None, resolution=None,
    )


def _tiles(sync=None):
    facts = OverviewFacts(
        djs=23, next_event=datetime.date(2026, 12, 5), rules=BookingRules(),
        general_announcements_on=True, start_announcements_on=False,
        poster_on=False,
    )
    return build_tiles(4, facts, sync)


def test_twelve_tiles_with_notion_eleven_without() -> None:
    assert [t.title for t in _tiles(_status())] == [
        "Event overview", "Admins", "DJs", "Schedule", "Booking rules", "Announcements",
        "Discord events", "Poster", "DJ applications", "History", "Notion sync",
        "Data & backup",
    ]
    for sync in (None, _status(enabled=False)):
        assert len(_tiles(sync)) == 11
    tiles = {t.title: t for t in _tiles(_status(issues=[_issue()]))}
    assert tiles["Admins"].status == "4 with bot commands"
    assert tiles["DJs"].status == "23 DJs"
    assert tiles["Schedule"].status == "Next event Sat 05.12.2026"
    assert tiles["Event overview"].status == "Next event Sat 05.12.2026"
    assert tiles["Event overview"].href == "/events"
    assert [t.title for t in tiles.values() if t.wide] == ["Event overview"]
    assert "2 slots" in tiles["Booking rules"].status and "60" in tiles["Booking rules"].status
    assert tiles["Announcements"].status == "General announcements: on"
    assert tiles["Announcements"].more == (("Start announcements: off", "off"),)
    assert (tiles["Poster"].status, tiles["Poster"].dot) == ("Off", "off")
    assert "1 open conflict" in tiles["Notion sync"].status and tiles["Notion sync"].dot == "warn"
    assert tiles["Data & backup"].status == "Download or restore"


def test_alerts_link_to_the_page_that_fixes_them() -> None:
    assert build_alerts(_status(), None) == []
    alerts = build_alerts(_status(issues=[_issue()], last_error="boom"), None)
    assert [a.href for a in alerts] == ["/sync", "/sync"]
    assert "1 open sync conflict or warning" in alerts[0].text
    assert "boom" in alerts[1].text
    gone = build_alerts(None, "gone")
    assert gone[0].href == "/notion/recreate" and "keep working" in gone[0].text
    assert "paused" in build_alerts(None, "gone", True)[0].text
    pending = build_alerts(_status(enabled=False, problem="p", can_retry=True), None)
    assert pending[0].href == "/sync" and "import has not run" in pending[0].text


def _render(server=SERVER, permissions=(), tiles=(), alerts=(), message=None) -> str:
    return render_overview(server, list(permissions), list(tiles), list(alerts), "tok", message)


def test_page_shows_server_permissions_and_title_tooltip() -> None:
    perms = [
        Permission("View channels", "see channels", True, ()),
        Permission("Manage messages", "delete duplicated messages", False, ("#dj-booking",)),
    ]
    page = _render(permissions=perms)
    assert "Rave Galaxy" in page and "Server ID 111111111111111111" in page
    assert '<img class="planet" src="https://cdn.discordapp.com/i.png"' in page
    assert '<span class="y">✓</span><span>View channels' in page
    assert '<span class="n">✗</span><span title="Missing in #dj-booking">Manage messages' in page
    assert "Add an admin" not in page and "/backup/export" not in page


def test_page_escapes_server_name_channel_label_and_csrf_and_checks_icon() -> None:
    import html

    xss = '"><img src=x onerror=alert(1)>'
    server = ServerInfo(1, xss, "https://example.com/i.png")
    perms = [Permission("Manage messages", "x", False, (xss,))]
    page = render_overview(server, perms, [], [], xss, None)
    assert xss not in page
    assert html.escape(xss, quote=True) in page
    assert f'title="Missing in {html.escape(xss, quote=True)}"' in page
    assert "example.com" not in page and "<img" not in page
    assert f'name="csrf" value="{html.escape(xss, quote=True)}"' in page
    assert 'action="/logout"' in page
    icon = render_overview(SERVER, [], [], [], "tok", None)
    assert '<img class="planet" src="https://cdn.discordapp.com/i.png"' in icon
    assert icon.count('name="csrf" value="tok"') == 1


def test_page_without_server() -> None:
    page = _render(server=None, permissions=[Permission("x", "y", True, ())])
    assert "The bot is not on a server yet." in page and 'class="perm"' not in page


def test_page_tiles_are_links_and_alerts_are_bars() -> None:
    page = _render(tiles=_tiles(_status()), alerts=build_alerts(None, "gone <i>x"))
    assert len(re.findall(r'<a class="tile(?: wide)?" href=', page)) == 12
    assert '<a class="tile wide" href="/events">' in page
    assert '<a class="tile" href="/admins">' in page and 'href="/data"' in page
    assert '<a class="msg err" href="/notion/recreate">' in page
    assert "gone <i>x" not in page and "gone &lt;i&gt;x" in page
    assert "<script" not in page.lower().replace(SHARED_TAG, "")
    assert " on" + "click" not in page


def test_page_message_and_phone_css() -> None:
    page = _render(message=ActionResult(True, "Done."))
    assert 'class="msg ok"' in page and "Done." in page
    assert "@media (max-width:560px){.perm{grid-template-columns:22px 1fr}}" in page


def test_tiles_are_equal_in_size_and_one_column_on_phones() -> None:
    page = _render(tiles=_tiles(_status()))
    assert (".tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));"
            "grid-auto-rows:1fr;") in page
    assert ".tile{display:flex;flex-direction:column;" in page
    assert "@media (max-width:560px){.tiles{grid-template-columns:1fr;grid-auto-rows:auto}}" in page


# --- the route -----------------------------------------------------------------------------

PASSWORD = "S3cret-Pass-xyz-9071"


class Fake:
    def __init__(self, server=SERVER, sync=None, facts=None, fail=False) -> None:
        self.server = server
        self.sync = sync
        self.facts = facts or OverviewFacts(
            djs=2,
            permissions=[Permission("Manage messages", "delete duplicated messages", False,
                                    ("#dj-management",))],
        )
        self.fail = fail

    def server_info(self):
        return self.server

    async def list_admins(self):
        return [AdminRow(UserInfo(1, "Boss", None, True), True)]

    async def sync_status(self):
        return self.sync

    async def overview(self):
        if self.fail:
            raise RuntimeError("db down")
        return self.facts


async def _get(service, path="/"):
    sessions = SessionManager(secret=b"k" * 32)
    token, _ = sessions.create()
    app = create_app(service, PASSWORD, sessions=sessions, fail_delay=0)
    client = TestClient(TestServer(app), cookie_jar=aiohttp.DummyCookieJar())
    await client.start_server()
    try:
        resp = await client.get(path, headers={"Cookie": f"{COOKIE_NAME}={token}"})
        return resp, await resp.text()
    finally:
        await client.close()


async def test_route_landing_page() -> None:
    sync = _status(issues=[_issue()])
    resp, text = await _get(Fake(sync=sync))
    assert resp.status == 200
    assert len(re.findall(r'<a class="tile(?: wide)?" href=', text)) == 12
    assert 'href="/sync"' in text and "1 open sync conflict" in text
    assert 'title="Missing in #dj-management"' in text
    assert "Add an admin" not in text and 'action="/admins/add"' not in text
    assert "/backup/export" not in text and "Admins with bot commands" not in text


@pytest.mark.parametrize("path", ["/", "/djs"])
async def test_csp_allows_own_scripts(path) -> None:
    class Djs(Fake):
        @property
        def djs(self):
            class D:
                async def list_djs(self):
                    return []

            return D()

    resp, _ = await _get(Djs(), path)
    csp = resp.headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "connect-src 'self'" in csp
    assert "img-src 'self' blob: https://cdn.discordapp.com" in csp


async def test_route_without_server_and_with_failing_overview() -> None:
    resp, text = await _get(Fake(server=None, facts=OverviewFacts()))
    assert resp.status == 200 and "The bot is not on a server yet." in text
    assert 'class="perm"' not in text
    resp, text = await _get(Fake(fail=True))
    assert resp.status == 200 and len(re.findall(r'<a class="tile(?: wide)?" href=', text)) == 11


@pytest.mark.parametrize(("general", "start"), [
    (True, True), (True, False), (False, True), (False, False)
])
def test_announcements_tile_shows_both_kinds(general, start) -> None:
    facts = OverviewFacts(general_announcements_on=general, start_announcements_on=start)
    [tile] = [t for t in build_tiles(0, facts, None) if t.title == "Announcements"]
    html = _tile_html(tile)

    def row(label: str, on: bool) -> str:
        dot = '<span class="dot"></span>' if on else '<span class="dot off"></span>'
        return f'<div class="s">{dot}{label}: {"on" if on else "off"}</div>'

    assert row("General announcements", general) + row("Start announcements", start) in html


def test_the_overview_shows_the_running_version_next_to_the_title() -> None:
    with open("pyproject.toml", "rb") as handle:
        version = tomllib.load(handle)["project"]["version"]
    assert f'<small class="ver">v{version}</small></div>' in _render()


def test_the_image_carries_the_file_the_version_is_read_from() -> None:
    with open("Dockerfile") as handle:
        runtime = handle.read().split("AS runtime")[1]
    assert "/app/pyproject.toml" in runtime
