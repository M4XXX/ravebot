"""Tests for the Poster page of the admin page (routes, settings, escaping).

The routes run against the real PosterPageService; the database layer (config values,
templates, assets, events) is an in-memory fake.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import aiohttp
import disnake
import pytest

from bot.context import BotContext
from bot.db import config as db_config
from bot.db import events as db_events
from bot.db import posters as db_posters
from bot.db.posters import AssetInfo
from bot.services import poster_settings
from bot.services.announcement_settings import ANNOUNCE_CHANNEL_KEY
from bot.services.management_lineup import MANAGEMENT_CHANNEL_KEY
from bot.ui import texts
from bot.web.auth import SessionManager
from bot.web.poster_service import (
    CHANNEL_FORMAT,
    NO_TEXT_CHANNEL,
    SETTINGS_SAVED,
    PosterPageService,
)
from tests.web.test_app import HEADERS, FakeService, _auth, make_client

GUILD_ID = 999999999999999999
IMAGES = 444444444444444444
OTHER = 555555555555555555
VOICE = 666666666666666666
BLIND = 777777777777777777
MANAGEMENT = 888888888888888888
ENABLED = poster_settings.POSTER_ENABLED_KEY
CHANNEL = poster_settings.POSTER_CHANNEL_KEY


class Store:
    """In-memory stand-in for the config table, the poster template and assets, events."""

    def __init__(self) -> None:
        self.config: dict[str, str] = {}
        self.template: str | None = None
        self.assets: list[AssetInfo] = []

    async def get_value(self, db, guild_id, key):
        return self.config.get(key)

    async def set_value(self, db, guild_id, key, value):
        self.config[key] = value

    async def delete_value(self, db, guild_id, key):
        self.config.pop(key, None)

    async def get_template(self, db, guild_id):
        return self.template

    async def list_assets(self, db, guild_id):
        return list(self.assets)

    async def list_events(self, db, include_past=False):
        return []


def _text_channel(channel_id: int, name: str, ok: bool = True, history: bool = True):
    channel = MagicMock(spec=disnake.TextChannel)
    channel.id = channel_id
    channel.name = name
    perms = SimpleNamespace(
        view_channel=ok, send_messages=ok, embed_links=ok, attach_files=ok,
        read_message_history=ok and history,
    )
    channel.permissions_for = MagicMock(return_value=perms)
    return channel


def _bot() -> MagicMock:
    channels = {
        IMAGES: _text_channel(IMAGES, "images"),
        OTHER: _text_channel(OTHER, "other"),
        BLIND: _text_channel(BLIND, "blind", ok=False),
        MANAGEMENT: _text_channel(MANAGEMENT, "management"),
        VOICE: MagicMock(spec=disnake.VoiceChannel),
    }
    guild = MagicMock()
    guild.id = GUILD_ID
    guild.me = object()
    guild.get_channel = MagicMock(side_effect=channels.get)
    bot = MagicMock()
    bot.guilds = [guild]
    return bot


class PosterFake(FakeService):
    """The test_app FakeService (dashboard) plus the real poster page service."""

    def __init__(self, bot=None, intent: bool = True) -> None:
        super().__init__()
        ctx = BotContext(config=MagicMock(), db=object(), poster_intent=intent)
        self.poster = PosterPageService(ctx, bot or _bot())
        self.paused: str | None = None

    def maintenance(self):
        return self.paused


@pytest.fixture
def store(monkeypatch) -> Store:
    s = Store()
    for name in ("get_value", "set_value", "delete_value"):
        monkeypatch.setattr(db_config, name, getattr(s, name))
    for name in ("get_template", "list_assets"):
        monkeypatch.setattr(db_posters, name, getattr(s, name))
    monkeypatch.setattr(db_events, "list_events", s.list_events)
    return s


def _form(csrf: str, **fields: str) -> aiohttp.FormData:
    form = aiohttp.FormData()
    form.add_field("csrf", csrf)
    for key, value in fields.items():
        form.add_field(key, value)
    return form


def _session():
    sessions = SessionManager(secret=b"k" * 32)
    headers, csrf = _auth(sessions)
    return sessions, headers, csrf


ROUTES = [("GET", "/poster"), ("POST", "/poster/settings")]


@pytest.mark.parametrize(("method", "path"), ROUTES)
async def test_requires_login(store, method, path) -> None:
    async with make_client(PosterFake()) as client:
        resp = await client.request(method, path, data={"csrf": "x"}, allow_redirects=False)
    assert resp.status == 303 and resp.headers["Location"] == "/login"
    assert store.config == {}


async def test_post_without_csrf_refused(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        resp = await client.post(
            "/poster/settings", headers=headers, data=_form("wrong", enabled="on")
        )
    assert resp.status == 403 and store.config == {}


async def test_dashboard_links_to_the_page(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        dash = await (await client.get("/", headers=headers)).text()
    assert 'href="/poster"' in dash
    assert dash.index('href="/announcements"') < dash.index('href="/poster"')


async def test_page_shows_switches_channel_and_missing_requirements(store) -> None:
    store.config[CHANNEL] = str(IMAGES)
    store.config[poster_settings.POSTER_START_KEY] = "false"
    sessions, headers, _ = _session()
    async with make_client(PosterFake(intent=False), sessions) as client:
        resp = await client.get("/poster", headers=headers)
        text = await resp.text()
    assert resp.status == 200
    assert f'name="channel" value="{IMAGES}"' in text and "#images" in text
    enabled = text.split('name="enabled"')[1].split(">")[0]
    general = text.split('name="general"')[1].split(">")[0]
    start = text.split('name="start"')[1].split(">")[0]
    assert "checked" not in enabled and "checked" in general and "checked" not in start
    assert texts.POSTER_MISSING_MANAGEMENT_CHANNEL in text
    assert texts.POSTER_MISSING_INTENT.split(":")[0] in text
    assert 'action="/poster/settings"' in text
    lowered = text.lower()
    assert "<script" not in lowered and " onclick" not in lowered
    for name, value in HEADERS.items():
        assert resp.headers.get(name) == value


async def test_page_with_all_requirements_met(store) -> None:
    store.config[CHANNEL] = str(IMAGES)
    store.config[MANAGEMENT_CHANNEL_KEY] = str(MANAGEMENT)
    store.config[ENABLED] = "true"
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        text = await (await client.get("/poster", headers=headers)).text()
    assert "All requirements are met." in text
    assert "checked" in text.split('name="enabled"')[1].split(">")[0]


async def test_not_ready_without_a_server(store) -> None:
    bot = MagicMock()
    bot.guilds = []
    sessions, headers, _ = _session()
    async with make_client(PosterFake(bot), sessions) as client:
        resp = await client.get("/poster", headers=headers)
    assert resp.status == 503


async def test_page_data_lists_template_fonts_and_assets(store) -> None:
    store.assets = [
        AssetInfo(5, GUILD_ID, "font", "my.ttf"), AssetInfo(6, GUILD_ID, "qr", "qr.png")
    ]
    store.template = "not json"
    data = await PosterFake().poster.page_data()
    assert data is not None
    assert data.font_ids[:4] == ["michroma", "orbitron", "audiowide", "russo_one"]
    assert data.font_ids[-1] == "upload:5" and len(data.font_ids) == 5
    assert '"elements"' in data.template_json  # unreadable template: the default is shown
    assert [a.id for a in data.assets] == [5, 6] and data.events == []


async def test_settings_saved(store) -> None:
    sessions, headers, csrf = _session()
    async with make_client(PosterFake(), sessions) as client:
        resp = await client.post(
            "/poster/settings", headers=headers, allow_redirects=False,
            data=_form(csrf, enabled="on", channel=str(IMAGES), start="on"),
        )
        assert resp.status == 303 and resp.headers["Location"] == "/poster?done=settings-saved"
        page = await (await client.get("/poster?done=settings-saved", headers=headers)).text()
    assert SETTINGS_SAVED in page
    assert store.config[ENABLED] == "true" and store.config[CHANNEL] == str(IMAGES)
    assert store.config[poster_settings.POSTER_GENERAL_KEY] == "false"
    assert poster_settings.POSTER_START_KEY not in store.config  # unchanged (default on)


async def test_empty_channel_clears_and_absent_channel_keeps(store) -> None:
    store.config[CHANNEL] = str(IMAGES)
    sessions, headers, csrf = _session()
    service = PosterFake()
    async with make_client(service, sessions) as client:
        await client.post("/poster/settings", headers=headers, data=_form(csrf, general="on"))
        assert store.config[CHANNEL] == str(IMAGES)
        await client.post(
            "/poster/settings", headers=headers, data=_form(csrf, channel="", general="on")
        )
    assert CHANNEL not in store.config


@pytest.mark.parametrize(
    ("channel", "message"),
    [
        ("abc", CHANNEL_FORMAT),
        (str(VOICE), NO_TEXT_CHANNEL),
        ("123456789012345678", NO_TEXT_CHANNEL),
        (str(BLIND), "View Channel, Read Message History"),
    ],
)
async def test_bad_channel_refused_and_nothing_saved(store, channel, message) -> None:
    sessions, headers, csrf = _session()
    async with make_client(PosterFake(), sessions) as client:
        resp = await client.post(
            "/poster/settings", headers=headers,
            data=_form(csrf, enabled="on", channel=channel),
        )
        text = await resp.text()
    assert resp.status == 400 and message in text
    assert f'name="channel" value="{channel}"' in text  # typed value kept
    assert store.config == {}


async def test_maintenance_refuses_with_503(store) -> None:
    service = PosterFake()
    service.paused = "A backup is being restored."
    sessions, headers, csrf = _session()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/poster/settings", headers=headers, data=_form(csrf, enabled="on")
        )
        text = await resp.text()
    assert resp.status == 503 and "A backup is being restored." in text
    assert store.config == {}


async def test_announcement_channel_is_checked_for_requirements(store) -> None:
    store.config[ANNOUNCE_CHANNEL_KEY] = str(BLIND)
    store.config[CHANNEL] = str(IMAGES)
    data = await PosterFake().poster.page_data()
    assert data is not None
    assert any("Send Messages" in line and "#blind" in line for line in data.missing)
