"""Tests for the Poster page of the admin page (routes, settings, escaping).

The routes run against the real PosterPageService; the database layer (config values,
templates, assets, events) is an in-memory fake.
"""
import asyncio
import html
import io
import json
import re
import urllib.parse
from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import aiohttp
import asyncpg
import disnake
import pytest
from PIL import Image

from bot.context import BotContext
from bot.db import config as db_config
from bot.db import events as db_events
from bot.db import posters as db_posters
from bot.db.posters import AssetInfo
from bot.poster import presets as pr
from bot.poster.fonts import FONT_DIR
from bot.poster.template import (
    MAX_LOGO_SCALE,
    MIN_LOGO_SCALE,
    RATIOS,
    Element,
    Template,
    TemplateError,
    default_template,
    from_json,
    to_json,
)
from bot.services import poster_settings
from bot.services.announcement_settings import ANNOUNCE_CHANNEL_KEY
from bot.services.management_lineup import MANAGEMENT_CHANNEL_KEY
from bot.services.posters import PosterService
from bot.ui import texts
from bot.web import poster_service as web_poster_service
from bot.web.app import MAX_TEMPLATE, SECURITY_HEADERS
from bot.web.auth import SessionManager
from bot.web.poster_service import (
    CHANNEL_FORMAT,
    NO_TEXT_CHANNEL,
    SETTINGS_SAVED,
    PosterPageService,
    PresetError,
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
        self.files: dict[int, bytes] = {}
        self.latest = None
        self.copy: bytes | None = None
        self.presets: list[db_posters.PosterPreset] = []
        self.preset_ref = ""
        self.preset_name = ""
        self.fail_presets = False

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

    async def save_template(self, db, guild_id, raw, preset_ref="", preset_name=""):
        self.template = raw
        self.preset_ref = preset_ref
        self.preset_name = preset_name

    async def get_template_preset(self, db, guild_id):
        return self.preset_ref, self.preset_name

    async def list_presets(self, db, guild_id):
        return sorted(self.presets, key=lambda p: (p.name.lower(), p.id))

    async def create_preset(self, db, guild_id, name, template):
        if self.fail_presets:
            raise RuntimeError("db down")
        if any(p.name.lower() == name.lower() for p in self.presets):
            raise asyncpg.UniqueViolationError("duplicate")
        preset_id = max([p.id for p in self.presets], default=0) + 1
        self.presets.append(db_posters.PosterPreset(preset_id, guild_id, name, template))
        return preset_id

    async def update_preset(self, db, guild_id, preset_id, template):
        for i, p in enumerate(self.presets):
            if p.id == preset_id:
                self.presets[i] = replace(p, template=template)
                return True
        return False

    async def delete_preset(self, db, guild_id, preset_id):
        before = len(self.presets)
        self.presets = [p for p in self.presets if p.id != preset_id]
        return len(self.presets) != before

    async def load_assets(self, db, guild_id):
        return [
            db_posters.Asset(**vars(info), data=self.files[info.id]) for info in self.assets
        ]

    async def put_asset(self, db, guild_id, kind, name, data):
        same = [a for a in self.assets if a.kind == kind and kind not in ("font", "image")]
        if same:
            self.assets.remove(same[0])
            asset_id = same[0].id
        else:
            asset_id = max([a.id for a in self.assets], default=0) + 1
        self.assets.append(AssetInfo(asset_id, guild_id, kind, name))
        self.files[asset_id] = data
        return asset_id

    async def delete_asset(self, db, guild_id, asset_id):
        self.assets = [a for a in self.assets if a.id != asset_id]

    async def get_image_asset(self, db, guild_id, asset_id):
        for a in self.assets:
            if a.id == asset_id and a.kind in ("club_logo", "qr", "image"):
                return self.files[asset_id]
        return None

    async def latest_poster(self, db, event_id):
        return self.latest

    async def get_background_copy(self, db, poster_id):
        return self.copy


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


class FakeBackgrounds:
    def __init__(self) -> None:
        self.image: bytes | None = None
        self.asked: list[tuple[int, int]] = []

    async def newest(self, guild_id, channel_id):
        self.asked.append((guild_id, channel_id))
        return self.image


class PosterFake(FakeService):
    """The test_app FakeService (dashboard) plus the real poster page service."""

    def __init__(self, bot=None, intent: bool = True) -> None:
        super().__init__()
        ctx = BotContext(config=MagicMock(), db=object(), poster_intent=intent)
        self.backgrounds = FakeBackgrounds()
        ctx.poster_service = PosterService(ctx, bot or _bot(), self.backgrounds)
        self.changed = 0
        ctx.poster_service.notify_changed = self._changed
        self.poster = PosterPageService(ctx, bot or _bot())
        self.paused: str | None = None

    def _changed(self) -> None:
        self.changed += 1

    def maintenance(self):
        return self.paused


@pytest.fixture
def store(monkeypatch) -> Store:
    s = Store()
    for name in ("get_value", "set_value", "delete_value"):
        monkeypatch.setattr(db_config, name, getattr(s, name))
    for name in (
        "get_template", "list_assets", "save_template", "load_assets", "latest_poster",
        "get_background_copy",
        "put_asset", "delete_asset", "get_image_asset", "get_template_preset", "list_presets",
        "create_preset", "update_preset", "delete_preset",
    ):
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


ROUTES = [
    ("GET", "/poster"),
    ("POST", "/poster/settings"),
    ("POST", "/poster/assets/add"),
    ("POST", "/poster/assets/remove"),
    ("GET", "/poster/assets/image?id=1"),
    ("POST", "/poster/preview"),
    ("POST", "/poster/template/save"),
    ("POST", "/poster/template/reset"),
    ("POST", "/poster/presets/save"),
    ("POST", "/poster/presets/update"),
    ("POST", "/poster/presets/delete"),
    ("GET", "/static/poster-editor.js"),
]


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
    _assert_no_inline_code(text)
    for name, value in HEADERS.items():
        if name != "Content-Security-Policy":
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


async def test_settings_card_is_three_rows(store) -> None:
    store.config[CHANNEL] = str(IMAGES)
    store.config[MANAGEMENT_CHANNEL_KEY] = str(MANAGEMENT)
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        ready = await (await client.get("/poster", headers=headers)).text()
    head, channel, foot = (
        ready.index(f'class="{c}"') for c in ("pc-head", "pc-channel", "pc-foot")
    )
    assert head < channel < foot
    assert head < ready.index("All requirements are met.") < channel
    assert '<span class="pill ok">' in ready
    assert "problems-box" not in ready
    async with make_client(PosterFake(intent=False), sessions) as client:
        broken = await (await client.get("/poster", headers=headers)).text()
    head, channel = broken.index('class="pc-head"'), broken.index('class="pc-channel"')
    foot = broken.index('class="pc-foot"')
    problem = broken.index(texts.POSTER_MISSING_INTENT.split(":")[0])
    # The problems sit in row 2, to the right of the channel input, not in the head row.
    assert head < channel < broken.index('id="f-channel"') < problem < foot
    side = broken.split('class="pc-side"')[1].split('class="pc-foot"')[0]
    assert "Posters stay inactive until this is fixed:" in side
    assert "Current image channel" in side and 'class="pc-problems' in side
    assert '<span class="pill err">' in broken and "All requirements are met." not in broken


async def test_settings_card_keeps_typed_values_after_refusal(store) -> None:
    store.config[poster_settings.POSTER_START_KEY] = "true"
    sessions, headers, csrf = _session()
    async with make_client(PosterFake(intent=False), sessions) as client:
        resp = await client.post(
            "/poster/settings", headers=headers, data=_form(csrf, channel="abc", start="on"),
        )
        text = await resp.text()
    assert resp.status == 400 and CHANNEL_FORMAT in text
    assert 'name="channel" value="abc"' in text
    enabled = text.split('name="enabled"')[1].split(">")[0]
    general = text.split('name="general"')[1].split(">")[0]
    start = text.split('name="start"')[1].split(">")[0]
    assert "checked" not in enabled and "checked" not in general and "checked" in start
    assert texts.POSTER_MISSING_MANAGEMENT_CHANNEL in text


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


# --- preview, save, reset -----------------------------------------------------------------

TEMPLATE = to_json(default_template())


async def _post(service, path, sessions, headers, csrf, **fields):
    async with make_client(service, sessions) as client:
        resp = await client.post(path, headers=headers, data=_form(csrf, **fields))
        return resp, await resp.read()


async def test_preview_default_is_a_1080x1920_jpeg(store) -> None:
    sessions, headers, csrf = _session()
    service = PosterFake()
    resp, body = await _post(
        service, "/poster/preview", sessions, headers, csrf, template=TEMPLATE
    )
    assert resp.status == 200 and resp.content_type == "image/jpeg"
    image = Image.open(io.BytesIO(body))
    assert image.format == "JPEG" and image.size == (1080, 1920)
    assert service.backgrounds.asked == []  # no image channel set


@pytest.mark.parametrize("count", ["1", "2", "20", "100"])
async def test_preview_counts_work(store, count) -> None:
    sessions, headers, csrf = _session()
    resp, body = await _post(
        PosterFake(), "/poster/preview", sessions, headers, csrf, template=TEMPLATE, count=count
    )
    assert resp.status == 200 and Image.open(io.BytesIO(body)).size == (1080, 1920)


@pytest.mark.parametrize("count", ["0", "101", "x", "-1"])
async def test_preview_bad_counts_refused(store, count) -> None:
    sessions, headers, csrf = _session()
    resp, _ = await _post(
        PosterFake(), "/poster/preview", sessions, headers, csrf, template=TEMPLATE, count=count
    )
    assert resp.status == 400


async def test_preview_uses_newest_collected_image(store) -> None:
    store.config[CHANNEL] = str(IMAGES)
    service = PosterFake()
    buffer = io.BytesIO()
    Image.new("RGB", (1080, 1920), (255, 0, 0)).save(buffer, "JPEG")
    service.backgrounds.image = buffer.getvalue()
    sessions, headers, csrf = _session()
    resp, body = await _post(
        service, "/poster/preview", sessions, headers, csrf, template=TEMPLATE, count="1"
    )
    assert resp.status == 200 and service.backgrounds.asked == [(GUILD_ID, IMAGES)]
    pixel = Image.open(io.BytesIO(body)).convert("RGB").getpixel((2, 2))
    assert pixel[0] > pixel[1] + 50  # reddish: the image is the background


async def test_preview_invalid_template_is_400_and_stores_nothing(store) -> None:
    store.template = "stored"
    sessions, headers, csrf = _session()
    for raw in ("not json", "{}"):
        resp, body = await _post(
            PosterFake(), "/poster/preview", sessions, headers, csrf, template=raw
        )
        assert resp.status == 400 and resp.content_type == "text/plain" and body
    assert store.template == "stored"


async def test_preview_unknown_event_refused(store) -> None:
    sessions, headers, csrf = _session()
    resp, _ = await _post(
        PosterFake(), "/poster/preview", sessions, headers, csrf, template=TEMPLATE, event="nope"
    )
    assert resp.status == 400


@pytest.mark.parametrize(
    "path",
    [
        "/poster/preview", "/poster/template/save", "/poster/template/reset",
        "/poster/presets/save", "/poster/presets/update",
    ],
)
async def test_oversized_body_is_413(store, path) -> None:
    store.template = "stored"
    sessions, headers, csrf = _session()
    resp, _ = await _post(
        PosterFake(), path, sessions, headers, csrf, template="x" * (65 * 1024)
    )
    assert resp.status == 413 and store.template == "stored"


async def test_concurrent_previews_do_not_overlap(store, monkeypatch) -> None:
    import time

    running = 0
    peak = 0

    def slow_render(*args):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        time.sleep(0.05)
        running -= 1
        return b"jpeg"

    monkeypatch.setattr(web_poster_service, "render", slow_render)
    service = PosterFake()
    results = await asyncio.gather(
        *(service.poster.preview(TEMPLATE, "1", "") for _ in range(4))
    )
    assert results == [b"jpeg"] * 4 and peak == 1


async def test_save_asks_first_and_names_the_count(store, monkeypatch) -> None:
    service = PosterFake()

    async def affected(template):
        return 3

    monkeypatch.setattr(service.poster._ctx.poster_service, "affected_events", affected)
    sessions, headers, csrf = _session()
    resp, body = await _post(
        service, "/poster/template/save", sessions, headers, csrf, template=TEMPLATE
    )
    text = body.decode()
    assert resp.status == 200 and "3 upcoming events" in text
    assert 'name="confirm" value="1"' in text and 'name="template"' in text
    assert 'action="/poster/template/save"' in text
    lowered = text.lower().replace('<script src="/static/admin-forms.js" defer></script>', "")
    assert "<script" not in lowered and " onclick" not in lowered
    assert store.template is None and service.changed == 0


async def test_save_with_confirm_stores_and_notifies(store) -> None:
    service = PosterFake()
    sessions, headers, csrf = _session()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/poster/template/save", headers=headers, allow_redirects=False,
            data=_form(csrf, template=TEMPLATE, confirm="1"),
        )
        assert resp.status == 303 and resp.headers["Location"] == "/poster?done=template-saved"
        page = await (await client.get("/poster?done=template-saved", headers=headers)).text()
    assert store.template == TEMPLATE and service.changed == 1
    assert web_poster_service.TEMPLATE_SAVED in page


async def test_save_invalid_template_is_400_and_unchanged(store) -> None:
    store.template = "stored"
    service = PosterFake()
    sessions, headers, csrf = _session()
    for fields in ({"template": "nope", "confirm": "1"}, {"template": "nope"}, {"confirm": "1"}):
        resp, _ = await _post(
            service, "/poster/template/save", sessions, headers, csrf, **fields
        )
        assert resp.status == 400
    assert store.template == "stored" and service.changed == 0


async def test_reset_asks_then_stores_default(store) -> None:
    store.template = "custom"
    service = PosterFake()
    sessions, headers, csrf = _session()
    resp, body = await _post(service, "/poster/template/reset", sessions, headers, csrf)
    assert resp.status == 200 and "upcoming" in body.decode() and store.template == "custom"
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/poster/template/reset", headers=headers, allow_redirects=False,
            data=_form(csrf, confirm="1"),
        )
    assert resp.status == 303 and resp.headers["Location"] == "/poster?done=template-reset"
    assert store.template == TEMPLATE and service.changed == 1


async def test_template_writes_refused_during_maintenance(store) -> None:
    service = PosterFake()
    service.paused = "A backup is being restored."
    sessions, headers, csrf = _session()
    resp, _ = await _post(
        service, "/poster/template/save", sessions, headers, csrf,
        template=TEMPLATE, confirm="1",
    )
    assert resp.status == 503 and store.template is None


async def test_csp_allows_the_editor_script_on_every_page(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        poster = (await client.get("/poster", headers=headers)).headers
        home = (await client.get("/", headers=headers)).headers
        other = (await client.get("/announcements", headers=headers)).headers
    csp = poster["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "connect-src 'self'" in csp
    assert "img-src 'self' blob: https://cdn.discordapp.com" in csp
    assert "default-src 'none'" in csp and "form-action 'self'" in csp
    assert home["Content-Security-Policy"] == HEADERS["Content-Security-Policy"]
    assert other["Content-Security-Policy"] == HEADERS["Content-Security-Policy"]


async def test_preview_refused_during_maintenance(store) -> None:
    service = PosterFake()
    service.paused = "A backup is being restored."
    sessions, headers, csrf = _session()
    resp, body = await _post(
        service, "/poster/preview", sessions, headers, csrf, template=TEMPLATE
    )
    assert resp.status == 503 and b"A backup is being restored." in body


# --- uploads ---------------------------------------------------------------------------------

FONT_FILE = FONT_DIR / "orbitron.ttf"


def _png(size=(40, 20)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, "PNG")
    return out.getvalue()


async def _upload(service, sessions, headers, csrf, kind, data, name="file.png", path="add"):
    form = _form(csrf, kind=kind)
    form.add_field("file", data, filename=name, content_type="application/octet-stream")
    async with make_client(service, sessions) as client:
        resp = await client.post(f"/poster/assets/{path}", headers=headers, data=form)
        return resp, await resp.text()


async def test_logo_upload_replaces_the_old_one(store) -> None:
    sessions, headers, csrf = _session()
    service = PosterFake()
    for size in ((40, 20), (20, 40)):
        resp, text = await _upload(service, sessions, headers, csrf, "club_logo", _png(size))
        assert resp.status == 200 and web_poster_service.ASSET_SAVED in text
    logos = [a for a in store.assets if a.kind == "club_logo"]
    assert len(logos) == 1
    assert Image.open(io.BytesIO(store.files[logos[0].id])).size == (20, 40)
    assert service.changed == 2


async def test_qr_upload_is_stored(store) -> None:
    sessions, headers, csrf = _session()
    resp, _ = await _upload(PosterFake(), sessions, headers, csrf, "qr", _png())
    assert resp.status == 200 and [a.kind for a in store.assets] == ["qr"]


@pytest.mark.parametrize("kind", ["club_logo", "qr"])
async def test_non_image_refused(store, kind) -> None:
    sessions, headers, csrf = _session()
    resp, text = await _upload(PosterFake(), sessions, headers, csrf, kind, b"not an image")
    assert resp.status == 400 and store.assets == []
    assert "PNG or JPEG" in text


async def test_font_upload_is_added_and_listed(store) -> None:
    sessions, headers, csrf = _session()
    resp, text = await _upload(
        PosterFake(), sessions, headers, csrf, "font", FONT_FILE.read_bytes(), "Orb.ttf"
    )
    assert resp.status == 200 and [a.kind for a in store.assets] == ["font"]
    assert "Orb.ttf" in text and "licence" in text.lower()


async def test_text_file_named_ttf_refused(store) -> None:
    sessions, headers, csrf = _session()
    resp, text = await _upload(
        PosterFake(), sessions, headers, csrf, "font", b"hello world", "x.ttf"
    )
    assert resp.status == 400 and store.assets == []
    assert web_poster_service.FONT_INVALID in text


async def test_six_megabyte_font_refused(store) -> None:
    sessions, headers, csrf = _session()
    big = FONT_FILE.read_bytes().ljust(6_000_000, b"\0")
    resp, text = await _upload(PosterFake(), sessions, headers, csrf, "font", big, "big.ttf")
    assert resp.status == 400 and store.assets == []
    assert web_poster_service.FONT_TOO_BIG in text


async def test_eleventh_font_refused(store) -> None:
    store.assets = [AssetInfo(n, GUILD_ID, "font", f"f{n}.ttf") for n in range(1, 11)]
    store.files = {n: b"x" for n in range(1, 11)}
    sessions, headers, csrf = _session()
    resp, text = await _upload(
        PosterFake(), sessions, headers, csrf, "font", FONT_FILE.read_bytes(), "e.ttf"
    )
    assert resp.status == 400 and len(store.assets) == 10
    assert web_poster_service.FONT_LIMIT in text


async def test_unknown_kind_and_missing_file_refused(store) -> None:
    sessions, headers, csrf = _session()
    resp, _ = await _upload(PosterFake(), sessions, headers, csrf, "other", _png())
    assert resp.status == 400
    async with make_client(PosterFake(), sessions) as client:
        resp = await client.post(
            "/poster/assets/add", headers=headers, data=_form(csrf, kind="qr")
        )
    assert resp.status == 400 and store.assets == []


async def test_upload_refused_during_maintenance(store) -> None:
    sessions, headers, csrf = _session()
    service = PosterFake()
    service.paused = "Import running."
    resp, _ = await _upload(service, sessions, headers, csrf, "qr", _png())
    assert resp.status == 503 and store.assets == []
    store.assets = [AssetInfo(1, GUILD_ID, "qr", "q.png")]
    resp, _ = await _post(
        service, "/poster/assets/remove", sessions, headers, csrf, id="1"
    )
    assert resp.status == 503 and len(store.assets) == 1


async def test_remove_asset(store) -> None:
    store.assets = [AssetInfo(1, GUILD_ID, "font", "a.ttf"), AssetInfo(2, GUILD_ID, "qr", "q.png")]
    sessions, headers, csrf = _session()
    service = PosterFake()
    resp, _ = await _post(service, "/poster/assets/remove", sessions, headers, csrf, id="1")
    assert resp.status == 200 and [a.id for a in store.assets] == [2]
    assert service.changed == 1
    resp, _ = await _post(service, "/poster/assets/remove", sessions, headers, csrf, id="abc")
    assert resp.status == 400 and len(store.assets) == 1


async def test_preview_with_removed_font_in_template_still_renders(store) -> None:
    template = TEMPLATE.replace('"michroma"', '"upload:99"')
    assert "upload:99" in template
    sessions, headers, csrf = _session()
    resp, body = await _post(
        PosterFake(), "/poster/preview", sessions, headers, csrf, template=template
    )
    assert resp.status == 200 and Image.open(io.BytesIO(body)).size == (1080, 1920)


async def test_preview_uses_an_uploaded_font(store) -> None:
    store.assets = [AssetInfo(5, GUILD_ID, "font", "o.ttf")]
    store.files = {5: FONT_FILE.read_bytes()}
    template = TEMPLATE.replace('"michroma"', '"upload:5"')
    sessions, headers, csrf = _session()
    service = PosterFake()
    resp, body = await _post(service, "/poster/preview", sessions, headers, csrf, template=template)
    assert resp.status == 200
    _, _, fonts = await service.poster._ctx.poster_service.preview_inputs(
        from_json(template), None
    )
    assert "upload:5" in fonts.ids()


async def test_oversized_upload_is_413(store) -> None:
    sessions, headers, csrf = _session()
    resp, _ = await _upload(
        PosterFake(), sessions, headers, csrf, "font", b"\0" * (7 * 1024 * 1024), "x.ttf"
    )
    assert resp.status == 413


_SCRIPT_TAG = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.IGNORECASE | re.DOTALL)
_HANDLER = re.compile(r"<[^>]*\son[a-z]+\s*=", re.IGNORECASE)


def _assert_no_inline_code(page: str) -> None:
    """Only JSON data blocks and the editor file: no inline code, no on* attributes."""
    tags = _SCRIPT_TAG.findall(page)
    assert page.lower().count("<script") == len(tags)
    for attributes, body in tags:
        if 'type="application/json"' in attributes:
            continue
        assert attributes.strip() in (
            'src="/static/poster-editor.js" defer', 'src="/static/admin-forms.js" defer'
        ) and body == ""
    assert _HANDLER.search(page) is None
    assert "javascript:" not in page.lower()


def _embedded_template(page: str) -> str:
    start = page.index('<script type="application/json" id="poster-template">')
    body = page[start:].split(">", 1)[1]
    return body.split("</script>", 1)[0]


async def test_editor_script_is_served_as_javascript(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        resp = await client.get("/static/poster-editor.js", headers=headers)
        body = await resp.text()
    assert resp.status == 200 and resp.content_type == "text/javascript"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert "poster-template" in body and "innerHTML" not in body


async def test_editor_script_has_no_dangerous_dom_calls(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        body = await (await client.get("/static/poster-editor.js", headers=headers)).text()
    for call in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert call not in body, call


async def test_editor_script_has_the_preset_actions(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        body = await (await client.get("/static/poster-editor.js", headers=headers)).text()
    for text in ("canonical", "loadPreset", "isModified", "drawPresetBar", "postPreset",
                 "/poster/presets/save", "/poster/presets/update", "/poster/presets/delete",
                 "window.confirm", "window.prompt", "MAX_PRESET_NAME", "MAX_PRESETS",
                 "Replace your unsaved changes with this preset?"):
        assert text in body, text


async def test_page_embeds_the_template_safely(store) -> None:
    hostile = "</script><script>alert(1)</script><!--"
    template = json.loads(TEMPLATE)
    template["elements"][0]["text"] = hostile
    store.template = json.dumps(template)
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    embedded = _embedded_template(page)
    assert "<" not in embedded
    assert from_json(embedded).elements[0].text == hostile
    _assert_no_inline_code(page)


async def test_page_has_the_editor_and_its_forms(store) -> None:
    store.assets = [AssetInfo(5, GUILD_ID, "font", "My <b>Font</b>.ttf")]
    sessions, headers, csrf = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    _assert_no_inline_code(page)
    assert '<script src="/static/poster-editor.js" defer></script>' in page
    assert from_json(_embedded_template(page)) == default_template()
    save = page.split('action="/poster/template/save"')[1].split("</form>")[0]
    assert 'type="hidden" name="template"' in save and f'value="{csrf}"' in save
    reset = page.split('action="/poster/template/reset"')[1].split("</form>")[0]
    assert f'value="{csrf}"' in reset
    fonts = page.split('id="poster-fonts">')[1].split("</script>")[0]
    assert "<" not in fonts
    assert {"id": "upload:5", "name": "My <b>Font</b>.ttf"} in json.loads(fonts)
    for element_id in ("pe-canvas", "pe-elements", "pe-props", "pe-count"):
        assert f'id="{element_id}"' in page


async def test_page_has_the_full_screen_controls(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    _assert_no_inline_code(page)
    # The whole editor block (bar, list, canvas, settings) is what goes full screen.
    wrap = page.split('id="pe-wrap"')[1]
    assert wrap.index('id="pe-fs"') < wrap.index('id="pe-editor"')
    assert '\u26f6 Full screen</button>' in page
    assert '<button class="btn g" type="button" id="pe-fs">' in page  # full size, not "sm"
    bar = page.split('id="pe-fs-bar"')[1].split("</div>")[0]
    assert "Real preview" not in page and "pe-preview" not in page  # the preview is live
    # Save in the bar submits the existing save form (template written by its handler).
    assert '<button class="btn sm" type="submit" form="pe-save">Save</button>' in bar
    assert 'id="pe-fs-exit"' in bar and "\u2715 Exit full screen" in bar
    assert ".ed-wrap.fs-over{position:fixed;inset:0" in page
    assert "body.pe-lock .card{backdrop-filter:none}" in page


async def test_editor_script_handles_full_screen(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        body = await (await client.get("/static/poster-editor.js", headers=headers)).text()
    for part in ("requestFullscreen", "fullscreenchange", "exitFullscreen", '"Escape"',
                 '"resize"', "pe-fs-exit"):
        assert part in body, part


def _edited_template() -> str:
    template = json.loads(TEMPLATE)
    template["elements"][0]["x"] = 7
    template["elements"][0]["text"] = "</script><b>edited</b>"
    return json.dumps(template)


async def test_refused_save_keeps_the_edited_layout(store) -> None:
    service = PosterFake()
    service.paused = "A backup is being restored."
    sessions, headers, csrf = _session()
    edited = _edited_template()
    resp, body = await _post(
        service, "/poster/template/save", sessions, headers, csrf, template=edited, confirm="1"
    )
    page = body.decode()
    assert resp.status == 503 and store.template is None
    embedded = _embedded_template(page)
    assert "<" not in embedded and from_json(embedded) == from_json(edited)
    _assert_no_inline_code(page)


async def test_failed_store_keeps_the_edited_layout(store, monkeypatch) -> None:
    async def broken(db, guild_id, raw):
        raise RuntimeError("db down")

    monkeypatch.setattr(db_posters, "save_template", broken)
    sessions, headers, csrf = _session()
    edited = _edited_template()
    resp, body = await _post(
        PosterFake(), "/poster/template/save", sessions, headers, csrf,
        template=edited, confirm="1",
    )
    assert resp.status == 500
    assert from_json(_embedded_template(body.decode())) == from_json(edited)


async def test_invalid_save_shows_the_stored_layout(store) -> None:
    sessions, headers, csrf = _session()
    resp, body = await _post(
        PosterFake(), "/poster/template/save", sessions, headers, csrf,
        template="{broken", confirm="1",
    )
    assert resp.status == 400
    assert from_json(_embedded_template(body.decode())) == default_template()


async def test_asset_add_and_remove_redirect_with_a_fixed_text(store) -> None:
    sessions, headers, csrf = _session()
    form = _form(csrf, kind="qr")
    form.add_field("file", _png(), filename="q.png", content_type="image/png")
    async with make_client(PosterFake(), sessions) as client:
        added = await client.post(
            "/poster/assets/add", headers=headers, data=form, allow_redirects=False
        )
        removed = await client.post(
            "/poster/assets/remove", headers=headers, allow_redirects=False,
            data=_form(csrf, id=str(store.assets[0].id)),
        )
        page = await (await client.get("/poster?done=asset-removed", headers=headers)).text()
    assert added.status == 303 and added.headers["Location"] == "/poster?done=asset-saved"
    assert removed.status == 303 and removed.headers["Location"] == "/poster?done=asset-removed"
    assert store.assets == [] and web_poster_service.ASSET_REMOVED in page


async def test_every_poster_page_gets_the_poster_csp(store, monkeypatch) -> None:
    """Each route that renders the Poster page (with the editor) sends the page policy."""
    edited = _edited_template()
    service = PosterFake()
    sessions, headers, csrf = _session()
    async def broken(db, guild_id, raw):
        raise RuntimeError("db down")

    cases = [
        ("GET", "/poster", {}, None),
        ("POST", "/poster/settings", {"channel": "nope"}, None),
        ("POST", "/poster/settings", {}, "paused"),
        ("POST", "/poster/assets/add", {"kind": "other"}, None),
        ("POST", "/poster/assets/add", {"kind": "qr"}, "paused"),
        ("POST", "/poster/assets/remove", {"id": "abc"}, None),
        ("POST", "/poster/assets/remove", {"id": "1"}, "paused"),
        ("POST", "/poster/template/save", {"template": "{x", "confirm": "1"}, None),
        ("POST", "/poster/template/save", {"confirm": "1"}, None),
        ("POST", "/poster/template/save", {"template": edited, "confirm": "1"}, "paused"),
        ("POST", "/poster/template/save", {"template": edited, "confirm": "1"}, "broken"),
        ("POST", "/poster/template/save", {"template": edited, "back": "1"}, None),
        ("POST", "/poster/template/reset", {"confirm": "1"}, "paused"),
        ("POST", "/poster/template/reset", {"confirm": "1"}, "broken"),
    ]
    async with make_client(service, sessions) as client:
        for method, path, fields, mode in cases:
            service.paused = "Import running." if mode == "paused" else None
            if mode == "broken":
                monkeypatch.setattr(db_posters, "save_template", broken)
            else:
                monkeypatch.setattr(db_posters, "save_template", store.save_template)
            if method == "GET":
                resp = await client.get(path, headers=headers)
            else:
                resp = await client.post(
                    path, headers=headers, data=_form(csrf, **fields), allow_redirects=False
                )
            body = await resp.text()
            assert "poster-editor.js" in body, (path, fields, mode, resp.status)
            csp = SECURITY_HEADERS["Content-Security-Policy"]
            assert resp.headers["Content-Security-Policy"] == csp, (path, fields, mode)


async def test_cancel_on_the_confirmation_keeps_the_edits(store) -> None:
    edited = _edited_template()
    sessions, headers, csrf = _session()
    service = PosterFake()
    resp, body = await _post(
        service, "/poster/template/save", sessions, headers, csrf, template=edited
    )
    confirm = body.decode()
    assert '<a class="btn g" href="/poster">' not in confirm
    cancel = confirm.split('name="back" value="1"')[0].rsplit("<form", 1)[1]
    assert 'action="/poster/template/save"' in cancel and f'value="{csrf}"' in cancel
    resp, body = await _post(
        service, "/poster/template/save", sessions, headers, csrf, template=edited, back="1"
    )
    page = body.decode()
    assert resp.status == 200 and store.template is None and service.changed == 0
    assert from_json(_embedded_template(page)) == from_json(edited)
    assert 'data-edited="1"' in page
    _assert_no_inline_code(page)
    resp, body = await _post(
        service, "/poster/template/save", sessions, headers, csrf, template="{x", back="1"
    )
    page = body.decode()
    assert resp.status == 200 and 'data-edited="1"' not in page
    assert from_json(_embedded_template(page)) == default_template()


async def test_cancel_of_a_reset_keeps_the_edits(store) -> None:
    edited = _edited_template()
    sessions, headers, csrf = _session()
    service = PosterFake()
    resp, body = await _post(
        service, "/poster/template/reset", sessions, headers, csrf, template=edited
    )
    confirm = body.decode()
    confirm_form = confirm.split('action="/poster/template/reset"')[1].split("</form>")[0]
    assert 'name="template"' not in confirm_form  # Confirm resets to the default
    cancel = confirm.split('name="back" value="1"')[1].split("</form>")[0]
    stored = cancel.split('name="template" value="')[1].split('"')[0]
    assert from_json(html.unescape(stored)) == from_json(edited)


async def test_plain_page_is_not_marked_edited(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    assert "data-edited" not in page and 'id="pe-editor"' in page


async def test_refused_save_marks_the_page_edited(store) -> None:
    service = PosterFake()
    service.paused = "Import running."
    sessions, headers, csrf = _session()
    _, body = await _post(
        service, "/poster/template/save", sessions, headers, csrf,
        template=_edited_template(), confirm="1",
    )
    assert 'data-edited="1"' in body.decode()


def _frost_template(**element_changes) -> dict:
    template = json.loads(TEMPLATE)
    template["lineup"]["detail_above"] = True
    for element in template["elements"]:
        if element["type"] == "qr":
            element.update(frost=True, frost_blur=20, frost_tone=-40)
            element.update(element_changes)
    return template


async def test_page_embeds_the_frost_and_detail_keys(store) -> None:
    store.template = json.dumps(_frost_template())
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    _assert_no_inline_code(page)
    embedded = json.loads(_embedded_template(page))
    qr = next(e for e in embedded["elements"] if e["type"] == "qr")
    assert (qr["frost"], qr["frost_blur"], qr["frost_tone"]) == (True, 20, -40)
    assert embedded["lineup"]["detail_above"] is True
    for element_id in ("pe-font-all", "pe-font-all-apply"):
        assert f'id="{element_id}"' in page


async def test_preview_with_frost_and_detail_above_is_a_jpeg(store) -> None:
    sessions, headers, csrf = _session()
    resp, body = await _post(
        PosterFake(), "/poster/preview", sessions, headers, csrf,
        template=json.dumps(_frost_template()),
    )
    assert resp.status == 200 and resp.content_type == "image/jpeg"
    assert Image.open(io.BytesIO(body)).size == (1080, 1920)


async def test_preview_out_of_range_blur_names_the_element(store) -> None:
    sessions, headers, csrf = _session()
    resp, body = await _post(
        PosterFake(), "/poster/preview", sessions, headers, csrf,
        template=json.dumps(_frost_template(frost_blur=41)),
    )
    assert resp.status == 400 and resp.content_type == "text/plain"
    assert b"qr" in body


async def test_assets_have_one_card_each_without_a_type_picker(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    assert 'id="f-kind"' not in page and "Logo, QR code and fonts" not in page
    grid = page.split('<div class="agrid">')[1]
    cards = grid.split('<section class="card">')[1:]
    assert [c.split("<h3>")[1].split("</h3>")[0] for c in cards] == [
        "Club logo", "QR code", "Images", "Fonts"
    ]
    for card, kind, check in zip(
        cards, ("club_logo", "qr", "image", "font"), ("image",) * 3 + ("font",), strict=True
    ):
        assert f'<input type="hidden" name="kind" value="{kind}">' in card
        assert f'data-file="{check}"' in card and 'action="/poster/assets/add"' in card
    assert "licence" in cards[3] and "licence" not in cards[0] + cards[1] + cards[2]


def test_confirm_page_has_cancel_left_and_confirm_right() -> None:
    from bot.web.poster_page import render_template_confirm

    page = render_template_confirm("tok", "save", 2, "{}", back_json="{}")
    row = page.split('<div class="actions">')[1]
    assert row.index("Confirm</button>") < row.index('<form class="cancel"')


async def test_logo_and_qr_cards_show_the_image_and_fonts_their_name(store) -> None:
    store.assets = [
        AssetInfo(1, GUILD_ID, "club_logo", "club<b>.png"),
        AssetInfo(2, GUILD_ID, "qr", "qr.png"),
        AssetInfo(3, GUILD_ID, "font", "Orb.ttf"),
    ]
    store.files = {1: b"\x89PNG-logo", 2: b"\x89PNG-qr", 3: b"font-bytes"}
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
        logo = await client.get("/poster/assets/image?id=1", headers=headers)
        assert logo.status == 200 and logo.headers["Content-Type"] == "image/png"
        assert logo.headers["Cache-Control"] == "no-store"
        assert await logo.read() == b"\x89PNG-logo"
        for bad in ("3", "9", "x", "", "99999999999"):  # a font, unknown, not a number
            resp = await client.get(f"/poster/assets/image?id={bad}", headers=headers)
            assert resp.status == 404, bad
    cards = page.split('<div class="agrid">')[1].split('<section class="card">')[1:]
    assert ('<img class="athumb" src="/poster/assets/image?id=1" '
            'alt="Club logo: club&lt;b&gt;.png"') in cards[0]
    assert 'src="/poster/assets/image?id=2"' in cards[1] and "<span>qr.png</span>" not in page
    assert "<span>Orb.ttf</span>" in cards[3] and "athumb" not in cards[3]


# --- image uploads ---------------------------------------------------------------------------


def _image_assets(store, n: int) -> None:
    store.assets = [AssetInfo(i, GUILD_ID, "image", f"i{i}.png") for i in range(1, n + 1)]
    store.files = {i: b"x" for i in range(1, n + 1)}


async def test_image_upload_is_named_and_added(store) -> None:
    sessions, headers, csrf = _session()
    service = PosterFake()
    form = _form(csrf, kind="image", name=" Mascot ")
    form.add_field("file", _png(), filename="m.png", content_type="application/octet-stream")
    async with make_client(service, sessions) as client:
        resp = await client.post("/poster/assets/add", headers=headers, data=form)
        assert resp.status == 200
    assert [(a.kind, a.name) for a in store.assets] == [("image", "Mascot")]
    assert Image.open(io.BytesIO(store.files[1])).format == "PNG"
    assert service.changed == 1
    await _upload(service, sessions, headers, csrf, "image", _png(), "other.png")
    assert [a.name for a in store.assets] == ["Mascot", "other.png"]


async def test_twenty_first_image_refused(store) -> None:
    _image_assets(store, 20)
    sessions, headers, csrf = _session()
    resp, text = await _upload(PosterFake(), sessions, headers, csrf, "image", _png())
    assert resp.status == 400 and len(store.assets) == 20
    assert web_poster_service.IMAGE_LIMIT in text


async def test_bad_images_refused(store) -> None:
    sessions, headers, csrf = _session()
    for data in (b"not an image", b"\0" * 6_000_000):
        resp, text = await _upload(PosterFake(), sessions, headers, csrf, "image", data)
        assert resp.status == 400 and store.assets == []
        assert web_poster_service.IMAGE_INVALID in text


async def test_images_card_lists_thumbnails_and_embeds_the_data(store) -> None:
    store.assets = [
        AssetInfo(1, GUILD_ID, "image", "<b>Mascot"),
        AssetInfo(2, GUILD_ID, "font", "Orb.ttf"),
        AssetInfo(3, GUILD_ID, "image", "Two"),
    ]
    store.files = {1: b"\x89PNG-1", 2: b"f", 3: b"\x89PNG-3"}
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
        ok = await client.get("/poster/assets/image?id=1", headers=headers)
        assert ok.status == 200 and await ok.read() == b"\x89PNG-1"
        assert ok.headers["Cache-Control"] == "no-store"
        assert (await client.get("/poster/assets/image?id=2", headers=headers)).status == 404
    cards = page.split('<div class="agrid">')[1].split('<section class="card">')[1:]
    assert [c.split("</h3>")[0] for c in cards] == [
        "<h3>Club logo", "<h3>QR code", "<h3>Images", "<h3>Fonts"
    ]
    images = cards[2]
    assert 'name="name"' in images and 'maxlength="100"' in images
    for n in (1, 3):
        assert f'src="/poster/assets/image?id={n}"' in images
    assert "&lt;b&gt;Mascot" in images and "<b>Mascot" not in page
    assert "<span>&lt;b&gt;Mascot</span>" in images and "<span>Two</span>" in images
    assert "PNG or JPEG, max. 5 MB, at most 20 images." in images
    block = page.split('id="poster-images">')[1].split("</script>")[0]
    assert "<" not in block
    assert json.loads(block) == [{"id": 1, "name": "<b>Mascot"}, {"id": 3, "name": "Two"}]


def _used_template() -> str:
    t = default_template()
    title = replace(next(e for e in t.elements if e.id == "title"), source="image", asset=1)
    rest = tuple(e for e in t.elements if e.id != "title")
    box = Element("image1", "image", 700, 80, 300, 300, asset=1)
    return to_json(replace(t, elements=(title, *rest, box)))


async def test_remove_used_image_names_the_parts(store) -> None:
    _image_assets(store, 2)
    store.template = _used_template()
    before = store.template
    sessions, headers, csrf = _session()
    service = PosterFake()
    resp, body = await _post(service, "/poster/assets/remove", sessions, headers, csrf, id="1")
    assert resp.status == 200 and [a.id for a in store.assets] == [2]
    assert "Removed. It was used by: Title, image box image1." in body.decode()
    assert store.template == before and service.changed == 1
    resp, _ = await _post(service, "/poster/assets/remove", sessions, headers, csrf, id="2")
    assert resp.status == 200 and str(resp.url).endswith("?done=asset-removed")


async def test_preview_with_removed_image_renders(store) -> None:
    sessions, headers, csrf = _session()
    resp, body = await _post(
        PosterFake(), "/poster/preview", sessions, headers, csrf, template=_used_template()
    )
    assert resp.status == 200 and Image.open(io.BytesIO(body)).size == (1080, 1920)


# --- shapes and effects in the editor --------------------------------------------------------


def _shape_template(**line_changes) -> dict:
    template = json.loads(TEMPLATE)
    line = {"id": "line1", "type": "line", "x": 32, "y": 900, "w": 1016, "h": 20,
            "color": "#FFFFFF", "thickness": 4}
    line.update(line_changes)
    frame = {"id": "frame1", "type": "frame", "x": 32, "y": 1000, "w": 1016, "h": 300,
             "thickness": 4, "radius": 20}
    template["elements"] += [line, frame]
    for element in template["elements"]:
        if element["type"] == "title":
            element.update(glow=12, glow_color="#FF00FF", shadow=True, shadow_x=6, shadow_y=6,
                           shadow_blur=8, shadow_opacity=80, gradient=True,
                           gradient_color="#00FFFF", gradient_angle=45)
    return template


async def test_page_has_the_shape_buttons(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    assert 'id="pe-add-line"' in page and 'id="pe-add-frame"' in page


async def test_editor_script_has_the_shape_and_effect_panels(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        body = await (await client.get("/static/poster-editor.js", headers=headers)).text()
    for name in ("shapeFields", "effectFields", "pe-add-line", "pe-add-frame"):
        assert name in body, name


async def test_preview_with_shapes_and_effects_is_a_jpeg(store) -> None:
    sessions, headers, csrf = _session()
    resp, body = await _post(
        PosterFake(), "/poster/preview", sessions, headers, csrf,
        template=json.dumps(_shape_template()),
    )
    assert resp.status == 200 and resp.content_type == "image/jpeg"
    assert Image.open(io.BytesIO(body)).size == (1080, 1920)


async def test_preview_with_a_zero_thickness_shape_is_400_and_stores_nothing(store) -> None:
    store.template = "stored"
    sessions, headers, csrf = _session()
    resp, body = await _post(
        PosterFake(), "/poster/preview", sessions, headers, csrf,
        template=json.dumps(_shape_template(thickness=0)),
    )
    assert resp.status == 400 and resp.content_type == "text/plain" and body
    assert store.template == "stored"


# --- lineup parts and time colours in the editor ---------------------------------------------


def _parts_template(parts=None) -> dict:
    template = json.loads(TEMPLATE)
    if parts is None:
        parts = [
            {"kind": "time", "x": 0, "w": 18, "enabled": True, "align": "left", "color": "",
             "place": "column"},
            {"kind": "name", "x": 20, "w": 55, "enabled": True, "align": "left", "color": "",
             "place": "column"},
            {"kind": "genre", "x": 20, "w": 55, "enabled": True, "align": "left", "color": "",
             "place": "below"},
            {"kind": "logo", "x": 80, "w": 20, "enabled": True, "align": "center", "color": "",
             "place": "column"},
        ]
    template["lineup"].update(parts=parts, time_colors=["#FF0000", "#00FF00"], time_run=2,
                              genre_follows_time=True)
    return template


async def test_editor_script_has_the_lineup_part_panel(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        body = await (await client.get("/static/poster-editor.js", headers=headers)).text()
    for name in ("lineupPartFields", "PART_KINDS", "MAX_TIME_COLORS", "Use separate columns",
                 "Back to simple layout"):
        assert name in body, name


async def test_preview_with_lineup_parts_is_a_jpeg(store) -> None:
    sessions, headers, csrf = _session()
    resp, body = await _post(
        PosterFake(), "/poster/preview", sessions, headers, csrf,
        template=json.dumps(_parts_template()),
    )
    assert resp.status == 200 and resp.content_type == "image/jpeg"
    assert Image.open(io.BytesIO(body)).size == (1080, 1920)


async def test_preview_with_a_duplicate_part_kind_is_400(store) -> None:
    template = _parts_template()
    template["lineup"]["parts"][3]["kind"] = "time"
    sessions, headers, csrf = _session()
    resp, body = await _post(
        PosterFake(), "/poster/preview", sessions, headers, csrf,
        template=json.dumps(template),
    )
    assert resp.status == 400 and body


async def test_editor_script_resets_parts_extras_and_caps_frame_thickness(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        body = await (await client.get("/static/poster-editor.js", headers=headers)).text()
    assert "style.time_run = 1;" in body and "style.genre_follows_time = false;" in body
    assert "function capThickness" in body
    assert "Math.floor(Math.min(element.w, element.h) / 2)" in body


def test_card_css_puts_only_the_switch_on_the_right() -> None:
    from bot.web.poster_page import _CARD_CSS

    assert ".pcard .pc-head .pill{margin-right:auto}" in _CARD_CSS
    assert "h3{margin:0;margin-right:auto}" not in _CARD_CSS


# --- image elements and the image title in the editor ----------------------------------------


async def test_page_has_the_image_button_and_the_script_the_panels(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
        body = await (await client.get("/static/poster-editor.js", headers=headers)).text()
    assert 'id="pe-add-image"' in page
    for name in ("addImage", "imageFields", "titleSourceFields", "poster-images"):
        assert name in body, name


def _image_mode_template() -> str:
    t = default_template()
    title = replace(next(e for e in t.elements if e.id == "title"), source="image", asset=0)
    rest = tuple(e for e in t.elements if e.id != "title")
    boxes = (
        Element("image1", "image", 340, 760, 400, 400),
        Element("image2", "image", 0, 0, 50, 50, asset=7),
    )
    return to_json(replace(t, elements=(title, *rest, *boxes)))


async def test_preview_with_image_title_and_image_elements_is_a_jpeg(store) -> None:
    sessions, headers, csrf = _session()
    resp, body = await _post(
        PosterFake(), "/poster/preview", sessions, headers, csrf, template=_image_mode_template()
    )
    assert resp.status == 200 and resp.content_type == "image/jpeg"
    assert Image.open(io.BytesIO(body)).size == (1080, 1920)


async def test_preview_image_source_on_a_date_is_refused(store) -> None:
    template = json.loads(TEMPLATE)
    for element in template["elements"]:
        if element["type"] == "date":
            element["source"] = "image"
    sessions, headers, csrf = _session()
    resp, _ = await _post(
        PosterFake(), "/poster/preview", sessions, headers, csrf, template=json.dumps(template)
    )
    assert resp.status == 400


async def test_largest_template_fits_the_body_limit(store) -> None:
    t = default_template()
    longest = "\u00e4" * 200
    extra = []
    for n in range(1, 11):
        extra.append(Element(f"text{n}", "text", 32, 900, 1016, 80, text=longest))
        extra.append(Element(f"line{n}", "line", 32, 900, 1016, 20))
        extra.append(Element(f"frame{n}", "frame", 32, 1000, 1016, 300))
        extra.append(Element(f"image{n}", "image", 340, 760, 400, 400, asset=2**31 - 1))
    big = replace(t, elements=(*t.elements, *extra))
    raw = json.dumps(asdict(big))
    assert from_json(raw) is not None
    encoded = urllib.parse.urlencode({"template": raw, "csrf": "x" * 64})
    assert len(encoded) < MAX_TEMPLATE
    sessions, headers, csrf = _session()
    resp, body = await _post(
        PosterFake(), "/poster/template/save", sessions, headers, csrf, template=raw
    )
    assert resp.status == 200 and 'name="confirm" value="1"' in body.decode()


# --- presets (service level) ----------------------------------------------------


def _t(text: str = "Hello") -> Template:
    return replace(default_template(), elements=tuple(
        replace(e, text=text) if e.id == "footer" else e for e in default_template().elements
    ))


def _preset(store: Store, name: str, template: Template | None = None) -> int:
    pid = max([p.id for p in store.presets], default=0) + 1
    raw = to_json(template or _t(name))
    store.presets.append(db_posters.PosterPreset(pid, GUILD_ID, name, raw))
    return pid


async def test_page_data_presets_builtins_then_custom_by_name(store) -> None:
    _preset(store, "beta")
    _preset(store, "Alpha")
    store.presets.append(db_posters.PosterPreset(9, GUILD_ID, "Broken", "not json"))
    data = await PosterFake().poster.page_data()
    assert data is not None
    keys = [p["ref"] for p in data.presets]
    assert keys[:5] == [f"builtin:{b.key}" for b in pr.BUILTIN_PRESETS]
    assert [p["name"] for p in data.presets[5:]] == ["Alpha", "beta"]
    assert [p["builtin"] for p in data.presets] == [True] * 5 + [False] * 2
    assert data.presets[5]["template"] == asdict(_t("Alpha"))
    assert data.based_on == {"ref": "", "name": "", "removed": False}


async def test_save_preset_stores_without_images_and_leaves_template(store) -> None:
    store.template = "stored"
    service = PosterFake()
    t = default_template()
    t = replace(t, elements=tuple(
        replace(e, asset=3) if e.id == "title" else e for e in t.elements
    ))
    ref = await service.poster.save_preset("  Mine  ", to_json(t))
    assert ref == "custom:1"
    assert store.presets[0].name == "Mine"
    assert store.presets[0].template == to_json(pr.without_images(t))
    assert store.template == "stored" and service.changed == 0


@pytest.mark.parametrize("name,message", [
    ("", pr.PRESET_NAME_LENGTH),
    ("x" * 41, pr.PRESET_NAME_LENGTH),
    ("a\nb", pr.PRESET_NAME_CONTROL),
    ("STANDARD", pr.PRESET_NAME_BUILTIN),
    ("MINE", pr.PRESET_NAME_TAKEN),
])
async def test_save_preset_refuses_bad_names(store, name, message) -> None:
    store.template = "stored"
    _preset(store, "Mine")
    service = PosterFake()
    with pytest.raises(PresetError, match=re.escape(message)):
        await service.poster.save_preset(name, to_json(default_template()))
    assert len(store.presets) == 1 and store.template == "stored" and service.changed == 0


async def test_save_preset_limit_and_invalid_json(store) -> None:
    store.template = "stored"
    for i in range(pr.MAX_PRESETS):
        _preset(store, f"P{i}")
    service = PosterFake()
    with pytest.raises(PresetError, match=re.escape(pr.PRESET_LIMIT)):
        await service.poster.save_preset("New", to_json(default_template()))
    store.presets.pop()
    with pytest.raises(TemplateError):
        await service.poster.save_preset("New", "{nope")
    assert len(store.presets) == pr.MAX_PRESETS - 1
    assert store.template == "stored" and service.changed == 0


async def test_save_preset_race_and_database_error(store, monkeypatch) -> None:
    service = PosterFake()
    store.presets.append(db_posters.PosterPreset(1, GUILD_ID, "Race", to_json(_t())))

    async def stale(db, guild_id):
        return []

    with monkeypatch.context() as m:
        m.setattr(db_posters, "list_presets", stale)
        with pytest.raises(PresetError, match=re.escape(pr.PRESET_NAME_TAKEN)):
            await service.poster.save_preset("race", to_json(_t()))
    store.fail_presets = True
    with pytest.raises(PresetError, match="could not be saved"):
        await service.poster.save_preset("Other", to_json(_t()))


async def test_update_preset_overwrites_and_keeps_name(store) -> None:
    pid = _preset(store, "Mine")
    store.template = "stored"
    service = PosterFake()
    t = default_template()
    t = replace(t, elements=tuple(
        replace(e, asset=4) if e.id == "title" else e for e in t.elements
    ))
    assert await service.poster.update_preset(f"custom:{pid}", to_json(t)) == f"custom:{pid}"
    assert store.presets[0].name == "Mine"
    assert store.presets[0].template == to_json(pr.without_images(t))
    assert store.template == "stored" and service.changed == 0


@pytest.mark.parametrize("ref", ["builtin:standard", "custom:abc", "custom:99", "", "custom:-1"])
async def test_update_and_delete_unknown_refs(store, ref) -> None:
    _preset(store, "Mine")
    service = PosterFake()
    with pytest.raises(PresetError, match=re.escape(pr.PRESET_UNKNOWN)):
        await service.poster.update_preset(ref, to_json(default_template()))
    with pytest.raises(PresetError, match=re.escape(pr.PRESET_UNKNOWN)):
        await service.poster.delete_preset(ref)
    assert len(store.presets) == 1 and service.changed == 0


async def test_update_preset_invalid_json(store) -> None:
    pid = _preset(store, "Mine")
    with pytest.raises(TemplateError):
        await PosterFake().poster.update_preset(f"custom:{pid}", "{nope")


async def test_delete_preset_keeps_stored_base_name(store) -> None:
    pid = _preset(store, "Mine")
    store.preset_ref, store.preset_name = f"custom:{pid}", "Mine"
    service = PosterFake()
    await service.poster.delete_preset(f"custom:{pid}")
    assert store.presets == [] and store.preset_name == "Mine" and service.changed == 0
    data = await service.poster.page_data()
    assert data is not None
    assert data.based_on == {"ref": f"custom:{pid}", "name": "Mine", "removed": True}


async def test_store_template_stores_the_base(store) -> None:
    service = PosterFake()
    _preset(store, "x")
    _preset(store, "y")
    _preset(store, "Mine")
    await service.poster.store_template(default_template(), "custom:3")
    assert (store.preset_ref, store.preset_name) == ("custom:3", "Mine")
    await service.poster.store_template(default_template(), "builtin:framed-boxes")
    assert (store.preset_ref, store.preset_name) == ("builtin:framed-boxes", "Framed boxes")
    for ref in ("custom:999", "builtin:nope", "x", "custom:z", ""):
        await service.poster.store_template(default_template(), ref)
        assert (store.preset_ref, store.preset_name) == ("", "")
    await service.poster.store_template(default_template())
    assert store.template == to_json(default_template()) and service.changed == 8


async def test_based_on_shows_current_name_and_affected_ignores_base(store) -> None:
    pid = _preset(store, "Mine")
    service = PosterFake()
    t = _t()
    await service.poster.store_template(t, f"custom:{pid}")
    store.presets[0] = replace(store.presets[0], name="Renamed")
    data = await service.poster.page_data()
    assert data is not None
    assert data.based_on == {"ref": f"custom:{pid}", "name": "Renamed", "removed": False}
    await service.poster.store_template(t, "builtin:standard")
    assert await service.poster.affected(t) == 0
    data = await service.poster.page_data()
    assert data is not None and data.based_on["name"] == "Standard"
    assert [p["name"] for p in await service.poster.custom_presets()] == ["Renamed"]


# --- presets (routes and markup) ------------------------------------------------


def _block(page: str, block_id: str):
    start = page.index(f'<script type="application/json" id="{block_id}">')
    raw = page[start:].split(">", 1)[1].split("</script>", 1)[0]
    assert "<" not in raw
    return json.loads(raw)


async def test_save_preset_returns_json_with_the_entry(store) -> None:
    service = PosterFake()
    sessions, headers, csrf = _session()
    resp, body = await _post(
        service, "/poster/presets/save", sessions, headers, csrf,
        name="Mine", template=to_json(_t()),
    )
    data = json.loads(body)
    assert resp.status == 200 and resp.content_type == "application/json"
    assert data["selected"] == "custom:1"
    assert [p["ref"] for p in data["presets"]] == ["custom:1"]
    entry = data["presets"][0]
    assert entry["name"] == "Mine" and entry["builtin"] is False
    assert entry["template"] == json.loads(json.dumps(asdict(pr.without_images(_t()))))
    assert store.template is None and service.changed == 0


async def test_save_preset_refusals_are_400_text(store) -> None:
    service = PosterFake()
    sessions, headers, csrf = _session()
    resp, body = await _post(
        service, "/poster/presets/save", sessions, headers, csrf,
        name="Standard", template=to_json(_t()),
    )
    assert resp.status == 400 and resp.content_type == "text/plain"
    assert body.decode() == pr.PRESET_NAME_BUILTIN
    resp, body = await _post(
        service, "/poster/presets/save", sessions, headers, csrf, name="Ok", template="{x"
    )
    assert resp.status == 400 and resp.content_type == "text/plain"
    resp, _ = await _post(
        service, "/poster/presets/save", sessions, headers, csrf, name="Ok"
    )
    assert resp.status == 400
    assert store.presets == [] and store.template is None and service.changed == 0


async def test_preset_routes_are_503_during_maintenance(store) -> None:
    service = PosterFake()
    service.paused = "Maintenance."
    sessions, headers, csrf = _session()
    _preset(store, "Mine")
    for path, fields in (
        ("save", {"name": "N", "template": to_json(_t())}),
        ("update", {"preset": "custom:1", "template": to_json(_t())}),
        ("delete", {"preset": "custom:1"}),
    ):
        resp, _ = await _post(service, f"/poster/presets/{path}", sessions, headers, csrf, **fields)
        assert resp.status == 503, path
    assert len(store.presets) == 1


async def test_update_and_delete_preset(store) -> None:
    service = PosterFake()
    pid = _preset(store, "Mine")
    sessions, headers, csrf = _session()
    resp, body = await _post(
        service, "/poster/presets/update", sessions, headers, csrf,
        preset=f"custom:{pid}", template=to_json(_t("New")),
    )
    data = json.loads(body)
    assert resp.status == 200 and data["selected"] == f"custom:{pid}"
    expected = json.loads(json.dumps(asdict(pr.without_images(_t("New")))))
    assert data["presets"][0]["template"] == expected
    resp, body = await _post(
        service, "/poster/presets/delete", sessions, headers, csrf, preset=f"custom:{pid}"
    )
    data = json.loads(body)
    assert resp.status == 200 and data["presets"] == [] and data["selected"] == ""
    assert store.template is None and service.changed == 0


@pytest.mark.parametrize("ref", ["builtin:standard", "custom:99", "custom:x", "", "custom:-1"])
async def test_update_and_delete_hostile_refs_are_400(store, ref) -> None:
    service = PosterFake()
    sessions, headers, csrf = _session()
    resp, body = await _post(
        service, "/poster/presets/update", sessions, headers, csrf,
        preset=ref, template=to_json(_t()),
    )
    assert resp.status == 400 and body.decode() == pr.PRESET_UNKNOWN
    resp, body = await _post(
        service, "/poster/presets/delete", sessions, headers, csrf, preset=ref
    )
    assert resp.status == 400 and body.decode() == pr.PRESET_UNKNOWN


async def test_page_embeds_presets_and_base_safely(store) -> None:
    _preset(store, "</script><b>x</b>")
    service = PosterFake()
    sessions, headers, csrf = _session()
    async with make_client(service, sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    presets = _block(page, "poster-presets")
    assert [p["builtin"] for p in presets] == [True] * 5 + [False]
    assert presets[5]["name"] == "</script><b>x</b>"
    assert _block(page, "poster-based-on") == {"ref": "", "name": "", "removed": False}
    _assert_no_inline_code(page)


async def test_page_has_the_preset_markup_above_the_properties(store) -> None:
    service = PosterFake()
    sessions, headers, csrf = _session()
    async with make_client(service, sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    ids = ["pe-preset", "pe-based-on", "pe-modified", "pe-preset-reset", "pe-preset-save",
           "pe-preset-update", "pe-preset-delete"]
    for element_id in ids:
        assert f'id="{element_id}"' in page, element_id
        assert page.index(f'id="{element_id}"') < page.index('id="pe-props"'), element_id
    assert '<select class="in" id="pe-preset"' in page
    save = page.split('id="pe-save"')[1].split("</form>")[0]
    assert 'name="preset"' in save


async def test_save_template_carries_the_preset_ref(store) -> None:
    service = PosterFake()
    sessions, headers, csrf = _session()
    resp, body = await _post(
        service, "/poster/template/save", sessions, headers, csrf,
        template=TEMPLATE, preset="builtin:logo-column",
    )
    confirm = body.decode()
    assert confirm.count('name="preset" value="builtin:logo-column"') == 2
    assert store.template is None and service.changed == 0
    resp, body = await _post(
        service, "/poster/template/save", sessions, headers, csrf,
        template=TEMPLATE, preset="builtin:logo-column", confirm="1",
    )
    assert store.preset_ref == "builtin:logo-column"
    assert store.preset_name == "Logo column" and service.changed == 1


async def test_cancel_keeps_the_base(store) -> None:
    service = PosterFake()
    pid = _preset(store, "Mine")
    sessions, headers, csrf = _session()
    for ref, expected in (
        ("builtin:logo-column", {"ref": "builtin:logo-column", "name": "Logo column",
                                 "removed": False}),
        (f"custom:{pid}", {"ref": f"custom:{pid}", "name": "Mine", "removed": False}),
        ("custom:77", {"ref": "", "name": "", "removed": False}),
    ):
        resp, body = await _post(
            service, "/poster/template/save", sessions, headers, csrf,
            template=_edited_template(), preset=ref, back="1",
        )
        page = body.decode()
        assert _block(page, "poster-based-on") == expected, ref
        assert 'data-edited="1"' in page
    assert store.template is None and service.changed == 0


async def test_reset_stores_no_base(store) -> None:
    service = PosterFake()
    sessions, headers, csrf = _session()
    await _post(
        service, "/poster/template/reset", sessions, headers, csrf,
        confirm="1", preset="builtin:logo-column",
    )
    assert store.preset_ref == ""


async def test_page_shows_a_removed_base(store) -> None:
    store.preset_ref, store.preset_name = "custom:5", "Gone"
    service = PosterFake()
    sessions, headers, csrf = _session()
    async with make_client(service, sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    assert _block(page, "poster-based-on") == {"ref": "custom:5", "name": "Gone", "removed": True}


async def test_cancel_of_a_reset_keeps_the_base(store) -> None:
    service = PosterFake()
    sessions, headers, csrf = _session()
    _, body = await _post(
        service, "/poster/template/reset", sessions, headers, csrf,
        template=_edited_template(), preset="builtin:logo-column",
    )
    confirm = body.decode()
    confirm_form = confirm.split('action="/poster/template/reset"')[1].split("</form>")[0]
    assert 'name="preset" value=""' in confirm_form  # Confirm stores no base
    cancel = confirm.split('name="back" value="1"')[1].split("</form>")[0]
    assert 'name="preset" value="builtin:logo-column"' in cancel
    _, page = await _post(
        service, "/poster/template/save", sessions, headers, csrf,
        back="1", template=_edited_template(), preset="builtin:logo-column",
    )
    assert _block(page.decode(), "poster-based-on")["ref"] == "builtin:logo-column"


async def test_reset_form_has_a_preset_field(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
        script = await (await client.get("/static/poster-editor.js", headers=headers)).text()
    reset_form = page.split('id="pe-reset"')[1].split("</form>")[0]
    assert 'name="preset"' in reset_form
    assert ": dirty ? null : canonical(template)" in script
    assert "Overwrite the preset" in script
    assert '"Based on: " + base.name + " (removed)"' in script
    assert '"Image (" + element.id + ")"' in script
    assert 'element.type !== "title" && element.asset !== 0' in script


async def test_enabled_is_a_toggle_switch(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        off = await (await client.get("/poster", headers=headers)).text()
        store.config[ENABLED] = "true"
        on = await (await client.get("/poster", headers=headers)).text()
    for page, checked in ((off, False), (on, True)):
        label = page.split('<label class="tgl">')[1].split("</label>")[0]
        box = label.split("<input")[1].split(">")[0]
        assert 'type="checkbox"' in box and 'role="switch"' in box and 'name="enabled"' in box
        assert 'aria-label="Event posters"' in box
        assert (" checked" in box) is checked
        assert 'class="tgl-track"' in label and "Event posters on" not in page


async def test_template_card_has_presets_left_and_a_footer(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    card = page.split("<h3>Template</h3>")[1].split("</section>")[0]
    left = card.split('class="ed-col"')[1]
    assert left.index("<h4>Presets</h4>") < left.index('id="pe-preset"')
    assert left.index('id="pe-preset-delete"') < left.index("<h4>Elements</h4>")
    right = card.split('class="ed-col"')[2]
    assert "pe-preset" not in right
    foot = card.split('class="ed-foot"')[1]
    assert foot.index('id="pe-reset"') < foot.index('id="pe-save"')
    assert foot.count("</form>") == 2
    assert foot.index(">Reset to default template</button>") < foot.index(
        ">Save template for all posters</button>"
    )
    assert 'id="pe-save"' not in card.split('class="ed-foot"')[0]
    assert 'id="pe-reset"' not in card.split('class="ed-foot"')[0]


async def test_upload_buttons_say_save(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    grid = page.split('class="agrid"')[1]
    assert grid.count('type="submit">Save</button>') == 4 and ">Upload<" not in page


async def test_dark_form_controls_in_the_shared_css(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    assert ":root{color-scheme:dark}" in page
    assert "accent-color:" in page and "option{" in page


async def test_preview_controls_sit_under_the_canvas(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        page = await (await client.get("/poster", headers=headers)).text()
    card = page.split("<h3>Template</h3>")[1].split("</section>")[0]
    mid = card.split('class="ed-mid"')[1].split('class="ed-col"')[0]
    ids = ["pe-canvas", "pe-status", "pe-minus", "pe-count", "pe-plus", "pe-event"]
    positions = [mid.index(f'id="{i}"') for i in ids]
    assert positions == sorted(positions)
    assert "<h4>Preview</h4>" in mid
    right = card.split('class="ed-col"')[2]
    assert "pe-count" not in right and "pe-event" not in right and "Preview" not in right


async def test_editor_offers_the_poster_formats_and_logo_size(store) -> None:
    sessions, headers, _ = _session()
    async with make_client(PosterFake(), sessions) as client:
        script = await (await client.get("/static/poster-editor.js", headers=headers)).text()
        page = await (await client.get("/poster", headers=headers)).text()
    formats = ", ".join(f'"{ratio}": {height}' for ratio, height in RATIOS.items())
    assert f"var RATIOS = {{ {formats} }};" in script
    assert f"MIN_LOGO_SCALE = {MIN_LOGO_SCALE};" in script
    assert f"MAX_LOGO_SCALE = {MAX_LOGO_SCALE};" in script
    assert "Balance logo sizes" in script
    assert "Largest logo width (%)" in script
    assert '<option value="9:16">9:16 (default)</option>' in page
    assert all(f'<option value="{ratio}">' in page for ratio in RATIOS)
