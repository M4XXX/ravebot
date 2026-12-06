"""Tests for the admin history page: rows, paging, the fragment, escaping, the tile."""
import datetime
import re
import zoneinfo
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

from bot.context import BotContext
from bot.db import history as db_history
from bot.db.history import Entry
from bot.services.admin_registry import AdminRegistry
from bot.web.history_page import PAGE_SIZE, render_history, render_history_rows
from bot.web.overview import OverviewFacts, build_tiles, gather_facts
from bot.web.service import AdminPageService, HistoryPageData
from tests.web.test_announcements_routes import GUILD_ID, SHARED_TAG, _session
from tests.web.test_app import HEADERS, XSS_SCRIPT, FakeService, make_client
from tests.web.test_discord_events_page import store as _store

HIST_TAG = '<script src="/static/history.js" defer></script>'
UTC = datetime.UTC


def _entry(i: int, **kw: Any) -> Entry:
    base: dict[str, Any] = {
        "id": i,
        "at": datetime.datetime(2026, 12, 5, 10, 30, tzinfo=UTC),
        "actor_kind": "admin",
        "actor_id": 5,
        "actor_name": "Luna",
        "area": "Poster",
        "action": "x",
        "summary": f"Changed thing {i}",
        "old_value": None,
        "new_value": None,
        "count": None,
    }
    base.update(kw)
    return Entry(**base)


class FakeDb:
    """list_page and count over an in-memory list, newest first."""

    def __init__(self, entries: list[Entry]) -> None:
        self.entries = sorted(entries, key=lambda e: -e.id)
        self.calls: list[tuple] = []

    async def list_page(self, db, guild_id, before_id, limit=25):
        self.calls.append((guild_id, before_id, limit))
        rows = [e for e in self.entries if before_id is None or e.id < before_id]
        return rows[:limit]

    async def count(self, db, guild_id):
        return len(self.entries)


@pytest.fixture(autouse=True)
def zone(monkeypatch) -> None:
    monkeypatch.setattr(
        "bot.web.history_page.get_timezone", lambda: zoneinfo.ZoneInfo("Europe/Berlin")
    )


def _fake(monkeypatch, entries: list[Entry]) -> FakeDb:
    fake = FakeDb(entries)
    monkeypatch.setattr(db_history, "list_page", fake.list_page)
    monkeypatch.setattr(db_history, "count", fake.count)
    return fake


def _bot() -> MagicMock:
    guild = MagicMock()
    guild.id = GUILD_ID
    bot = MagicMock()
    bot.guilds = [guild]
    return bot


class HService(FakeService):
    def __init__(self) -> None:
        super().__init__()
        registry = AdminRegistry(frozenset({1}), object())
        registry._loaded = True
        ctx = BotContext(config=MagicMock(), db=cast(Any, object()), admins=registry)
        self.real = AdminPageService(ctx, _bot())

    async def history_page(self, before_id):
        return await self.real.history_page(before_id)


async def _get(path: str, service=None) -> tuple[int, str, Any]:
    sessions, headers, _ = await _session()
    async with make_client(service or HService(), sessions) as client:
        resp = await client.get(path, headers=headers)
        return resp.status, await resp.text(), resp


def _rows(text: str) -> list[str]:
    return re.findall(r'class="hrow"', text)


# --- paging ------------------------------------------------------------------------


async def test_first_page_has_25_rows_newest_first_and_a_load_more_link(monkeypatch) -> None:
    _fake(monkeypatch, [_entry(i) for i in range(1, 31)])
    status, text, resp = await _get("/history")
    assert status == 200
    for name, value in HEADERS.items():
        assert resp.headers.get(name) == value
    assert len(_rows(text)) == 25
    assert text.index("Changed thing 30<") < text.index("Changed thing 6<")
    assert "Changed thing 5<" not in text
    assert 'href="/history?before=6"' in text
    assert '<div data-next="6"' in text
    assert HIST_TAG in text


async def test_exactly_25_rows_has_no_link(monkeypatch) -> None:
    _fake(monkeypatch, [_entry(i) for i in range(1, 26)])
    _, text, _ = await _get("/history")
    assert len(_rows(text)) == 25
    assert "Load more" not in text and "data-next" not in text


async def test_empty_history(monkeypatch) -> None:
    _fake(monkeypatch, [])
    status, text, _ = await _get("/history")
    assert status == 200 and "No history yet." in text and "Load more" not in text


async def test_before_past_the_oldest_entry_says_no_more(monkeypatch) -> None:
    _fake(monkeypatch, [_entry(i) for i in range(1, 6)])
    status, text, _ = await _get("/history?before=1")
    assert status == 200 and "No more entries." in text and "No history yet." not in text
    assert "Load more" not in text


def test_row_shows_a_single_known_value() -> None:
    data = HistoryPageData(
        [_entry(2, new_value="<b>#news</b>"), _entry(1, old_value="#old")], None
    )
    html = render_history_rows(data)
    assert "to &lt;b&gt;#news&lt;/b&gt;" in html and "<b>#news" not in html
    assert "from #old" in html
    assert "from #old to" not in html and "from  to" not in html


async def test_before_pages_on(monkeypatch) -> None:
    fake = _fake(monkeypatch, [_entry(i) for i in range(1, 31)])
    _, text, _ = await _get("/history?before=6")
    assert len(_rows(text)) == 5 and "Changed thing 5<" in text and "Load more" not in text
    assert fake.calls[-1] == (GUILD_ID, 6, 26)


async def test_fragment_has_rows_and_the_next_sentinel(monkeypatch) -> None:
    _fake(monkeypatch, [_entry(i) for i in range(1, 61)])
    status, text, resp = await _get("/history/more?before=36")
    assert status == 200 and resp.content_type == "text/html"
    assert len(_rows(text)) == 25
    assert '<div data-next="11"></div>' in text
    assert "<html" not in text and "No more entries." not in text


async def test_fragment_ends_with_no_more_entries(monkeypatch) -> None:
    _fake(monkeypatch, [_entry(i) for i in range(1, 31)])
    _, text, _ = await _get("/history/more?before=6")
    assert len(_rows(text)) == 5
    assert '<p class="muted">No more entries.</p>' in text and "data-next" not in text


@pytest.mark.parametrize(
    "before", ["abc", "0", "-1", "1.5", "", "1234567890123456789", " 5", "5 ", "%EF%BC%95"]
)
@pytest.mark.parametrize("path", ["/history", "/history/more"])
async def test_tampered_before_is_a_400(monkeypatch, path, before) -> None:
    fake = _fake(monkeypatch, [_entry(1)])
    status, text, resp = await _get(f"{path}?before={before}")
    assert status == 400 and resp.content_type == "text/plain"
    assert "<" not in text and fake.calls == []


async def test_more_requires_before(monkeypatch) -> None:
    _fake(monkeypatch, [_entry(1)])
    status, _, _ = await _get("/history/more")
    assert status == 400


async def test_largest_valid_before(monkeypatch) -> None:
    _fake(monkeypatch, [_entry(1)])
    status, _, _ = await _get("/history?before=" + "9" * 18)
    assert status == 200


async def test_not_ready_without_a_server(monkeypatch) -> None:
    _fake(monkeypatch, [])
    service = HService()
    service.real = AdminPageService(
        BotContext(config=MagicMock(), db=None, admins=service.real._ctx.admins),
        MagicMock(guilds=[]),
    )
    status, _, _ = await _get("/history", service)
    assert status == 503


async def test_no_history_method_is_a_503() -> None:
    status, _, _ = await _get("/history", FakeService())
    assert status == 503


# --- rows --------------------------------------------------------------------------


def test_row_shows_zone_actor_tag_summary_values_and_count() -> None:
    data = HistoryPageData(
        [
            _entry(
                2, actor_kind="owner", actor_name="Owner", area="Backup",
                old_value="a", new_value="b", count=3,
                at=datetime.datetime(2026, 7, 1, 22, 30, tzinfo=UTC),
            ),
            _entry(1),
        ],
        None,
    )
    html = render_history_rows(data)
    assert "2026-07-02 00:30" in html  # summer time, UTC+2
    assert "2026-12-05 11:30" in html  # winter time, UTC+1
    # the owner is named "Owner"; no extra tag repeats it
    assert html.count("Owner") == 1 and "<strong>Owner</strong>" in html
    assert "Backup" in html and "Poster" in html
    assert "from a to b" in html and "3 items" in html
    assert "from " not in html.split("Changed thing 1")[1]


def test_values_are_escaped_everywhere() -> None:
    bad = XSS_SCRIPT
    data = HistoryPageData(
        [_entry(1, actor_name=bad, summary=bad, old_value=bad, new_value=bad, area=bad)], None
    )
    for html in (render_history(data, "csrf"), render_history_rows(data)):
        assert "<script>alert" not in html.replace(SHARED_TAG, "").replace(HIST_TAG, "")
        assert "&lt;script&gt;" in html


def test_page_has_only_its_own_script_and_no_inline_handlers() -> None:
    html = render_history(HistoryPageData([_entry(1)], None), "csrf")
    assert re.findall(r"<script[^>]*>", html) == [
        tag.removesuffix("</script>") for tag in (SHARED_TAG, HIST_TAG)
    ]
    assert not re.search(r"\son[a-z]+=", html)


def test_page_size_is_25() -> None:
    assert PAGE_SIZE == 25


# --- the service -------------------------------------------------------------------


async def test_service_cuts_26_to_25_and_sets_next_before(monkeypatch) -> None:
    _fake(monkeypatch, [_entry(i) for i in range(1, 27)])
    data = await HService().real.history_page(None)
    assert data is not None and len(data.entries) == 25 and data.next_before == 2
    assert [e.id for e in data.entries][0] == 26


# --- script ------------------------------------------------------------------------


async def test_script_is_served_like_the_others(monkeypatch) -> None:
    status, body, resp = await _get("/static/history.js")
    assert status == 200 and resp.content_type == "text/javascript"
    for name, value in HEADERS.items():
        assert resp.headers.get(name) == value
    assert "innerHTML" not in body and "IntersectionObserver" in body
    assert "/history/more?before=" in body and "data-next" in body


def test_script_treats_a_redirect_as_a_failure_and_keeps_the_link_current() -> None:
    """An expired session answers with a redirect to /login that fetch follows: that page
    must not be inserted as rows. On a failure the link pages on from the current
    sentinel, not from the first page's next id."""
    from pathlib import Path

    js = Path("bot/web/static/history.js").read_text(encoding="utf-8")
    assert "!resp.ok || resp.redirected" in js
    fail = js.split("function fail()")[1].split("function loadMore")[0]
    assert "data-next" in fail or "sentinel()" in fail
    assert '"/history?before=" +' in fail


async def test_routes_need_a_login() -> None:
    async with make_client(HService()) as client:
        for path in ("/history", "/history/more?before=3", "/static/history.js"):
            resp = await client.get(path, allow_redirects=False)
            assert resp.status in (302, 303) and resp.headers["Location"].startswith("/login")


async def test_history_has_get_routes_only() -> None:
    from bot.web.app import create_app
    from bot.web.auth import SessionManager

    app = create_app(
        HService(), "pw", sessions=SessionManager(secret=b"k" * 32), throttle=None, fail_delay=0
    )
    methods = {
        r.method for r in app.router.routes()
        if str(r.resource.get_info().get("path", "")).startswith("/history")
    }
    assert methods == {"GET", "HEAD"}


# --- overview ----------------------------------------------------------------------


def _tile(facts: OverviewFacts):
    return next(t for t in build_tiles(1, facts, None) if t.title == "History")


def test_tile_status() -> None:
    assert _tile(OverviewFacts(history_count=3)).status == "3 entries"
    assert _tile(OverviewFacts(history_count=1)).status == "1 entry"
    assert _tile(OverviewFacts(history_count=0)).status == "no entries yet"
    tile = _tile(OverviewFacts())  # the count could not be read: unknown, not empty
    assert tile.href == "/history" and tile.dot is None and tile.status == ""


store = _store  # the config and events fake of the Discord events page tests


async def test_gather_facts_counts_entries(monkeypatch, store) -> None:
    _fake(monkeypatch, [_entry(1), _entry(2)])
    from tests.web.test_discord_events_page import _bot as de_bot

    ctx = SimpleNamespace(db=object(), poster_intent=False)
    facts = await gather_facts(ctx, de_bot(), 3)
    assert facts.history_count == 2
