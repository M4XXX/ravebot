"""Tests for the DJ applications page of the admin page and its landing tile.

The routes run against the real AdminPageService methods; the database layer is the
in-memory Store of the announcement page tests plus small fakes for the applications.
"""
import datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import disnake
import pytest

from bot.context import BotContext
from bot.db import config as db_config
from bot.db import dj_applications as db_apps
from bot.db.dj_applications import Application
from bot.services import dj_apply_settings as settings_mod
from bot.services import roles
from bot.services.admin_registry import AdminRegistry
from bot.services.management_lineup import MANAGEMENT_CHANNEL_KEY
from bot.ui import texts
from bot.web.overview import OverviewFacts, build_tiles, gather_facts
from bot.web.service import AdminPageService
from tests.web.test_announcements_routes import GUILD_ID, SHARED_TAG, Store, _form, _session
from tests.web.test_app import XSS_SCRIPT, FakeService, make_client

CHANNEL_ID = 222222222222222222
MGMT_ID = 333333333333333333
_METHODS = {"dj_applications", "save_dj_applications", "clear_dj_decline"}


def _app(app_id: int, user_id: int, decided_by: int | None = 9) -> Application:
    return Application(
        id=app_id, guild_id=GUILD_ID, user_id=user_id, status="declined",
        review_channel_id=None, review_message_id=None, decided_by=decided_by,
        created_at=datetime.datetime(2026, 12, 1, 23, 30, tzinfo=datetime.UTC),
    )


def _channel(view: bool = True, send: bool = True) -> MagicMock:
    channel = MagicMock(spec=disnake.TextChannel)
    channel.name = "dj-apply"
    channel.permissions_for = MagicMock(
        return_value=SimpleNamespace(view_channel=view, send_messages=send)
    )
    return channel


def _bot(members: dict[int, str] | None = None, channel: Any = None) -> MagicMock:
    names = members or {}
    guild = MagicMock()
    guild.id = GUILD_ID
    guild.me = SimpleNamespace(
        guild_permissions=SimpleNamespace(manage_events=True, create_events=True)
    )
    guild.get_channel = MagicMock(
        side_effect=lambda cid: (channel if channel is not None else _channel())
        if cid == CHANNEL_ID else None
    )
    guild.get_member = MagicMock(
        side_effect=lambda uid: SimpleNamespace(display_name=names[uid]) if uid in names else None
    )
    bot = MagicMock()
    bot.guilds = [guild]
    return bot


class DjaService(FakeService):
    def __init__(self, bot=None, dj_service: Any = "default") -> None:
        super().__init__()
        registry = AdminRegistry(frozenset({1}), object())
        registry._loaded = True
        ctx = BotContext(config=MagicMock(), db=cast(Any, object()), admins=registry)
        self.dj_service = MagicMock() if dj_service == "default" else dj_service
        if self.dj_service is not None:
            self.dj_service.sync_apply_message = AsyncMock()
            self.dj_service.reconcile = AsyncMock()
            self.dj_service.clear_from_page = AsyncMock(
                return_value=texts.DJ_REVIEW_CLEARED_REPLY
            )
        ctx.dj_application_service = self.dj_service
        self.real = AdminPageService(ctx, bot or _bot())
        self.maintenance: Any = None

    def __getattr__(self, name: str):
        if name in _METHODS:
            return getattr(self.real, name)
        raise AttributeError(name)


@pytest.fixture
def store(monkeypatch) -> Store:
    s = Store()
    for name in ("get_value", "set_value", "delete_value"):
        monkeypatch.setattr(db_config, name, getattr(s, name))
    s.declined = []
    s.open_count = 0

    async def list_declined(db, guild_id):
        return s.declined

    async def count_open(db, guild_id):
        return s.open_count

    monkeypatch.setattr(db_apps, "list_declined", list_declined)
    monkeypatch.setattr(db_apps, "count_open", count_open)
    s.dj_role = SimpleNamespace(id=5)

    async def get_dj_role(db, guild):
        return s.dj_role

    monkeypatch.setattr(roles, "get_dj_role", get_dj_role)
    return s


def _ready(store: Store) -> None:
    store.config[settings_mod.CHANNEL_KEY] = str(CHANNEL_ID)
    store.config[MANAGEMENT_CHANNEL_KEY] = str(MGMT_ID)


# --- access ---------------------------------------------------------------------------

ROUTES = [
    ("GET", "/dj-applications"),
    ("POST", "/dj-applications/settings"),
    ("POST", "/dj-applications/clear"),
]


@pytest.mark.parametrize(("method", "path"), ROUTES)
async def test_requires_login(store, method, path) -> None:
    async with make_client(DjaService()) as client:
        resp = await client.request(method, path, data={"csrf": "x"}, allow_redirects=False)
    assert resp.status == 303 and resp.headers["Location"] == "/login"


@pytest.mark.parametrize(
    ("path", "fields"),
    [("/dj-applications/settings", {"enabled": "on"}), ("/dj-applications/clear", {"id": "1"})],
)
async def test_post_without_csrf_refused(store, path, fields) -> None:
    service = DjaService()
    sessions, headers, _ = await _session()
    async with make_client(service, sessions) as client:
        resp = await client.post(path, headers=headers, data=_form("wrong", **fields))
    assert resp.status == 403
    assert store.config == {}
    service.dj_service.clear_from_page.assert_not_called()


@pytest.mark.parametrize(
    ("path", "fields"),
    [("/dj-applications/settings", {"enabled": "on"}), ("/dj-applications/clear", {"id": "1"})],
)
async def test_writes_refused_in_maintenance(store, path, fields) -> None:
    service = DjaService()
    service.maintenance = lambda: texts.MAINTENANCE
    sessions, headers, csrf = await _session()
    async with make_client(service, sessions) as client:
        resp = await client.post(path, headers=headers, data=_form(csrf, **fields))
        text = await resp.text()
    assert resp.status == 503 and texts.MAINTENANCE in text
    assert store.config == {}
    service.dj_service.clear_from_page.assert_not_called()


# --- the page -------------------------------------------------------------------------


async def test_page_shows_switches_missing_settings_and_open_count(store) -> None:
    store.dj_role = None
    store.open_count = 3
    sessions, headers, _ = await _session()
    async with make_client(DjaService(), sessions) as client:
        resp = await client.get("/dj-applications", headers=headers)
        text = await resp.text()
    assert resp.status == 200
    assert "<script" not in text.lower().replace(SHARED_TAG, "")
    assert 'action="/dj-applications/settings"' in text
    for name in ("enabled", "review"):
        assert f'name="{name}"' in text
    assert "checked" in text.split('name="review"')[1].split(">")[0]  # review defaults on
    assert "checked" not in text.split('name="enabled"')[1].split(">")[0]
    assert 'name="channel"' in text
    assert "DJ role" in text and "application channel" in text and "management channel" in text
    assert "3 open" in text
    assert 'href="/"' in text


async def test_page_without_missing_settings_says_so(store) -> None:
    _ready(store)
    sessions, headers, _ = await _session()
    async with make_client(DjaService(), sessions) as client:
        text = await (await client.get("/dj-applications", headers=headers)).text()
    assert "Missing" not in text
    assert f'value="{CHANNEL_ID}"' in text
    assert "View Channel" not in text


async def test_page_shows_missing_bot_permissions_in_the_channel(store) -> None:
    _ready(store)
    sessions, headers, _ = await _session()
    bot = _bot(channel=_channel(view=False, send=False))
    async with make_client(DjaService(bot), sessions) as client:
        text = await (await client.get("/dj-applications", headers=headers)).text()
    assert "View Channel" in text and "Send Messages" in text


async def test_declined_list_has_names_decider_date_and_clear_forms(store) -> None:
    _ready(store)
    store.declined = [_app(7, 100), _app(8, 101, decided_by=None)]
    bot = _bot({100: "Alice", 9: "Boss"})
    sessions, headers, csrf = await _session()
    async with make_client(DjaService(bot), sessions) as client:
        text = await (await client.get("/dj-applications", headers=headers)).text()
    assert "Alice" in text and "Boss" in text
    assert "101" in text  # no member in the cache: the id
    assert ">Applied<" in text
    assert "02.12.2026" in text  # 23:30 UTC on the 1st is the 2nd in Berlin
    assert text.count('action="/dj-applications/clear"') == 2
    assert text.count(f'name="csrf" value="{csrf}"') >= 3
    assert 'name="id" value="7"' in text and 'name="id" value="8"' in text
    assert text.count(">Clear<") == 2


async def test_names_are_escaped(store) -> None:
    store.declined = [_app(7, 100)]
    bot = _bot({100: XSS_SCRIPT, 9: XSS_SCRIPT})
    sessions, headers, _ = await _session()
    async with make_client(DjaService(bot), sessions) as client:
        text = await (await client.get("/dj-applications", headers=headers)).text()
    assert XSS_SCRIPT not in text and "&lt;script&gt;" in text


async def test_page_is_503_while_the_bot_is_not_ready(store) -> None:
    sessions, headers, _ = await _session()
    bot = MagicMock()
    bot.guilds = []
    async with make_client(DjaService(bot), sessions) as client:
        resp = await client.get("/dj-applications", headers=headers)
    assert resp.status == 503


# --- settings -------------------------------------------------------------------------


async def _post(service, csrf_fields: dict[str, str]):
    sessions, headers, csrf = await _session()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/dj-applications/settings", headers=headers, data=_form(csrf, **csrf_fields),
            allow_redirects=False,
        )
        return resp, await resp.text()


async def test_turning_on_with_missing_settings_saves_the_rest_and_stays_off(store) -> None:
    store.dj_role = None
    service = DjaService()
    resp, text = await _post(
        service, {"enabled": "on", "review": "on", "channel": str(CHANNEL_ID)}
    )
    assert resp.status == 400
    assert "Saved. DJ applications are still off, missing:" in text
    assert "DJ role" in text and "management channel" in text
    assert "application channel" not in text.split("missing:")[1].split("</")[0]
    assert store.config.get(settings_mod.ENABLED_KEY) in (None, "false")
    assert store.config[settings_mod.CHANNEL_KEY] == str(CHANNEL_ID)
    assert store.config.get(settings_mod.REVIEW_KEY, "true") == "true"


async def test_review_switch_is_saved_when_turning_on_is_refused(store) -> None:
    store.dj_role = None
    resp, _ = await _post(DjaService(), {"enabled": "on"})
    assert resp.status == 400
    assert store.config[settings_mod.REVIEW_KEY] == "false"


async def test_saving_while_already_on_with_a_missing_setting_saves_and_warns(store) -> None:
    _ready(store)
    store.config[settings_mod.ENABLED_KEY] = "true"
    store.dj_role = None
    resp, text = await _post(DjaService(), {"enabled": "on", "channel": str(CHANNEL_ID)})
    assert resp.status == 200 and "on but missing: the DJ role" in text
    assert store.config[settings_mod.ENABLED_KEY] == "true"
    assert store.config[settings_mod.REVIEW_KEY] == "false"


async def test_management_channel_only_needed_with_review(store) -> None:
    store.config[settings_mod.CHANNEL_KEY] = str(CHANNEL_ID)
    service = DjaService()
    resp, _ = await _post(service, {"enabled": "on", "channel": str(CHANNEL_ID)})
    assert resp.status == 303  # review off, no management channel needed
    assert store.config[settings_mod.ENABLED_KEY] == "true"
    assert store.config[settings_mod.REVIEW_KEY] == "false"
    store.config[settings_mod.ENABLED_KEY] = "false"
    resp, text = await _post(DjaService(), {"enabled": "on", "review": "on",
                                           "channel": str(CHANNEL_ID)})
    assert resp.status == 400 and "management channel" in text
    assert store.config[settings_mod.ENABLED_KEY] == "false"


async def test_turning_on_with_everything_set_saves_and_syncs(store) -> None:
    _ready(store)
    service = DjaService()
    resp, _ = await _post(
        service, {"enabled": "on", "review": "on", "channel": str(CHANNEL_ID)}
    )
    assert resp.status == 303 and resp.headers["Location"].startswith("/dj-applications")
    assert store.config[settings_mod.ENABLED_KEY] == "true"
    assert store.config.get(settings_mod.REVIEW_KEY, "true") == "true"
    service.dj_service.sync_apply_message.assert_awaited_once()
    service.dj_service.reconcile.assert_awaited_once()


async def test_review_switch_round_trips_and_turning_off_works(store) -> None:
    _ready(store)
    store.config[settings_mod.ENABLED_KEY] = "true"
    service = DjaService()
    resp, _ = await _post(service, {"enabled": "on", "channel": str(CHANNEL_ID)})
    assert resp.status == 303 and store.config[settings_mod.REVIEW_KEY] == "false"
    resp, _ = await _post(service, {"enabled": "on", "review": "on", "channel": str(CHANNEL_ID)})
    assert resp.status == 303 and store.config[settings_mod.REVIEW_KEY] == "true"
    resp, _ = await _post(service, {"channel": str(CHANNEL_ID)})
    assert resp.status == 303 and store.config[settings_mod.ENABLED_KEY] == "false"


async def test_text_switch_is_shown_and_round_trips(store) -> None:
    _ready(store)
    service = DjaService()
    both = {"enabled": "on", "review": "on", "channel": str(CHANNEL_ID)}
    resp, _ = await _post(service, {**both, "text": "on"})
    assert resp.status == 303 and store.config[settings_mod.TEXT_KEY] == "true"
    sessions, headers, _ = await _session()
    async with make_client(service, sessions) as client:
        text = await (await client.get("/dj-applications", headers=headers)).text()
    assert "Require application text from DJ" in text
    assert "checked" in text.split('name="text"')[1].split(">")[0]
    resp, _ = await _post(service, both)
    assert resp.status == 303 and store.config[settings_mod.TEXT_KEY] == "false"


async def test_turning_off_works_with_missing_settings(store) -> None:
    store.config[settings_mod.ENABLED_KEY] = "true"
    store.dj_role = None
    resp, _ = await _post(DjaService(), {})
    assert resp.status == 303 and store.config[settings_mod.ENABLED_KEY] == "false"


@pytest.mark.parametrize("raw", ["abc", "123", "999999999999999999"])
async def test_bad_channel_input_is_refused(store, raw) -> None:
    _ready(store)
    resp, text = await _post(DjaService(), {"enabled": "on", "channel": raw})
    assert resp.status == 400
    assert store.config[settings_mod.CHANNEL_KEY] == str(CHANNEL_ID)
    assert settings_mod.ENABLED_KEY not in store.config


async def test_channel_without_bot_permissions_is_refused(store) -> None:
    _ready(store)
    store.config[settings_mod.CHANNEL_KEY] = "1"
    bot = _bot(channel=_channel(send=False))
    resp, text = await _post(DjaService(bot), {"channel": str(CHANNEL_ID)})
    assert resp.status == 400 and "Send Messages" in text
    assert store.config[settings_mod.CHANNEL_KEY] == "1"


async def test_empty_channel_clears_it(store) -> None:
    _ready(store)
    resp, _ = await _post(DjaService(), {"channel": ""})
    assert resp.status == 303 and settings_mod.CHANNEL_KEY not in store.config


async def test_a_failing_sync_does_not_turn_the_save_into_an_error(store) -> None:
    _ready(store)
    service = DjaService()
    service.dj_service.sync_apply_message = AsyncMock(side_effect=RuntimeError("boom"))
    service.dj_service.reconcile = AsyncMock(side_effect=RuntimeError("boom"))
    resp, _ = await _post(service, {"enabled": "on", "channel": str(CHANNEL_ID)})
    assert resp.status == 303 and store.config[settings_mod.ENABLED_KEY] == "true"
    service.dj_service.reconcile.assert_awaited_once()


# --- clear ----------------------------------------------------------------------------


async def test_clear_calls_the_service_and_shows_the_result(store) -> None:
    service = DjaService()
    sessions, headers, csrf = await _session()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/dj-applications/clear", headers=headers, data=_form(csrf, id="7"),
            allow_redirects=True,
        )
        text = await resp.text()
    assert resp.status == 200 and texts.DJ_REVIEW_CLEARED_REPLY in text
    service.dj_service.clear_from_page.assert_awaited_once_with(7)


async def test_clear_failure_shows_the_reply_as_an_error(store) -> None:
    service = DjaService()
    service.dj_service.clear_from_page = AsyncMock(return_value=texts.DJ_REVIEW_NOT_DECLINED)
    sessions, headers, csrf = await _session()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/dj-applications/clear", headers=headers, data=_form(csrf, id="7")
        )
        text = await resp.text()
    assert resp.status == 400 and texts.DJ_REVIEW_NOT_DECLINED in text


@pytest.mark.parametrize("raw", ["", "abc", "-1", "1" * 30])
async def test_clear_rejects_a_bad_id(store, raw) -> None:
    service = DjaService()
    sessions, headers, csrf = await _session()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/dj-applications/clear", headers=headers, data=_form(csrf, id=raw)
        )
    assert resp.status == 400
    service.dj_service.clear_from_page.assert_not_called()


# --- landing tile ---------------------------------------------------------------------


def _tile(**facts: Any):
    tiles = build_tiles(1, OverviewFacts(**facts), None)
    return next(t for t in tiles if t.title == "DJ applications")


def test_tile_states() -> None:
    assert _tile(dj_apply_on=False).status == "off"
    assert _tile(dj_apply_on=True, dj_apply_review=True).status == "on, review required"
    assert _tile(dj_apply_on=True, dj_apply_review=False).status == "on, instant"
    tile = _tile(dj_apply_on=True, dj_apply_review=True, dj_apply_open=2)
    assert tile.status == "on, review required, 2 open" and tile.href == "/dj-applications"
    assert _tile(dj_apply_on=False, dj_apply_open=1).status == "off, 1 open"
    assert _tile().status == ""


def test_tile_warns_when_on_with_missing_settings() -> None:
    tile = _tile(dj_apply_on=True, dj_apply_missing=["the DJ role", "the application channel"])
    assert tile.status == "on, missing: the DJ role, the application channel"
    assert tile.dot == "warn"
    tile = _tile(dj_apply_on=True, dj_apply_missing=["the DJ role"], dj_apply_open=2)
    assert tile.status == "on, missing: the DJ role, 2 open" and tile.dot == "warn"
    assert _tile(dj_apply_on=False, dj_apply_missing=["the DJ role"]).dot == "off"
    assert _tile(dj_apply_on=True).dot == "on"


async def test_gather_facts_lists_missing_settings_only_while_on(store) -> None:
    store.dj_role = None
    ctx = SimpleNamespace(db=object(), poster_intent=False)
    assert (await gather_facts(ctx, _bot(), 1)).dj_apply_missing == []
    store.config[settings_mod.ENABLED_KEY] = "true"
    facts = await gather_facts(ctx, _bot(), 1)
    assert facts.dj_apply_missing == [
        "the DJ role", "the application channel", "the DJ management channel"
    ]


async def test_gather_facts_reads_the_application_state(store) -> None:
    store.config[settings_mod.ENABLED_KEY] = "true"
    store.open_count = 4
    ctx = SimpleNamespace(db=object(), poster_intent=False)
    facts = await gather_facts(ctx, _bot(), 3)
    assert facts.dj_apply_on is True and facts.dj_apply_review is True
    assert facts.dj_apply_open == 4


async def test_overview_route_shows_the_tile(store) -> None:
    sessions, headers, _ = await _session()

    class WithFacts(DjaService):
        async def overview(self):
            return OverviewFacts(dj_apply_on=True, dj_apply_review=False, dj_apply_open=1)

    async with make_client(WithFacts(), sessions) as client:
        text = await (await client.get("/", headers=headers)).text()
    assert '<a class="tile" href="/dj-applications">' in text
    assert "on, instant, 1 open" in text


async def test_page_layout_matches_the_other_pages(store) -> None:
    _ready(store)
    sessions, headers, _ = await _session()
    async with make_client(DjaService(), sessions) as client:
        text = await (await client.get("/dj-applications", headers=headers)).text()
    # the channel field validates and clears like the announcement channel
    channel = text.split('name="channel"')[1].split(">")[0]
    assert 'data-check="digits"' in channel and "data-clear" in channel
    # the main switch sits at the top right of the tile
    head = text.split('<div class="cardhead">')[1].split("</div>")[0]
    assert "<h3>DJ applications</h3>" in head
    assert 'class="hsw"' in head and 'name="enabled"' in head
    # the review label follows its switch in the same row
    row = text.split('name="review"')[1].split("</div>")[0]
    assert '<label class="who" for="sw-review">Require admin review</label>' in row
