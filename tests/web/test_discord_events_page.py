"""Tests for the Discord events page of the admin page and its overview line and tile.

The routes run against the real AdminPageService methods; the database layer (config
values, events) is the in-memory fake of the announcement page tests.
"""
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

from bot.context import BotContext
from bot.db import config as db_config
from bot.db import events as db_events
from bot.db import posters as db_posters
from bot.db.posters import AssetInfo
from bot.poster.template import default_template, to_json
from bot.services import discord_event_settings as de_settings
from bot.services.admin_registry import AdminRegistry
from bot.services.announcement_template import DEFAULT_TEMPLATES, DISCORD_EVENT
from bot.ui import texts
from bot.web.overview import OverviewFacts, Permission, build_tiles, gather_facts
from bot.web.service import ActionResult, AdminPageService
from tests.web.test_announcements_routes import (
    GUILD_ID,
    SHARED_TAG,
    Store,
    _event,
    _form,
    _session,
)
from tests.web.test_app import HEADERS, XSS_IMG, XSS_SCRIPT, FakeService, make_client

DE_TAG = '<script src="/static/discord-events.js" defer></script>'
ENABLED_KEY = de_settings.ENABLED_KEY
TEMPLATE_KEY = de_settings.TEMPLATE_KEY
_METHODS = {
    "discord_events",
    "save_discord_events_enabled",
    "check_discord_event_template",
    "save_discord_event_template",
    "preview_discord_event",
    "save_discord_event_font",
}


def _bot(manage: bool = False, create: bool = True, with_guild: bool = True) -> MagicMock:
    guild = MagicMock()
    guild.id = GUILD_ID
    guild.name = "Rave Galaxy"
    guild.me = SimpleNamespace(
        guild_permissions=SimpleNamespace(manage_events=manage, create_events=create)
    )
    guild.get_channel = MagicMock(return_value=None)
    bot = MagicMock()
    bot.guilds = [guild] if with_guild else []
    return bot


class DeService(FakeService):
    """The test_app FakeService (dashboard) plus the real Discord events methods."""

    def __init__(self, bot=None) -> None:
        super().__init__()
        registry = AdminRegistry(frozenset({1}), object())
        registry._loaded = True
        ctx = BotContext(config=MagicMock(), db=cast(Any, object()), admins=registry)
        self.real = AdminPageService(ctx, bot or _bot())
        self.maintenance: Any = None  # a test sets a callable returning the refusal text

    def __getattr__(self, name: str):
        if name in _METHODS:
            return getattr(self.real, name)
        raise AttributeError(name)


@pytest.fixture
def store(monkeypatch) -> Store:
    s = Store()
    for name in ("get_value", "set_value", "delete_value"):
        monkeypatch.setattr(db_config, name, getattr(s, name))
    monkeypatch.setattr(db_events, "list_events", s.list_events)
    return s


def _textarea(text: str) -> str:
    part = text.split('action="/discord-events/template/save"')[1]
    return part.split("<textarea")[1].split(">", 1)[1].split("</textarea>")[0]


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# --- access ------------------------------------------------------------------------

ROUTES = [
    ("GET", "/discord-events"),
    ("POST", "/discord-events/settings"),
    ("POST", "/discord-events/template/check"),
    ("POST", "/discord-events/template/save"),
    ("POST", "/discord-events/preview"),
    ("POST", "/discord-events/font"),
]


@pytest.mark.parametrize(("method", "path"), ROUTES)
async def test_requires_login(store, method, path) -> None:
    async with make_client(DeService()) as client:
        resp = await client.request(method, path, data={"csrf": "x"}, allow_redirects=False)
    assert resp.status == 303 and resp.headers["Location"] == "/login"
    assert store.config == {}


@pytest.mark.parametrize(
    ("path", "fields"),
    [
        ("/discord-events/settings", {"enabled": "on"}),
        ("/discord-events/template/check", {"text": "Hi {title}"}),
        ("/discord-events/template/save", {"text": "Hi {title}"}),
        ("/discord-events/preview", {"text": "Hi {title}"}),
        ("/discord-events/font", {"font": "orbitron"}),
    ],
)
async def test_post_without_csrf_refused(store, path, fields) -> None:
    sessions, headers, _ = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.post(path, headers=headers, data=_form("wrong", **fields))
    assert resp.status == 403 and store.config == {}


@pytest.mark.parametrize(
    ("path", "fields"),
    [
        ("/discord-events/settings", {"enabled": "on"}),
        ("/discord-events/template/save", {"text": "Hi {title}"}),
    ],
)
async def test_writes_refused_in_maintenance(store, path, fields) -> None:
    service = DeService()
    service.maintenance = lambda: texts.MAINTENANCE
    sessions, headers, csrf = await _session()
    async with make_client(service, sessions) as client:
        resp = await client.post(path, headers=headers, data=_form(csrf, **fields))
        text = await resp.text()
    assert resp.status == 503 and texts.MAINTENANCE in text
    assert store.config == {}


# --- the page ----------------------------------------------------------------------


async def test_page_shows_state_permission_and_the_template_editor(store) -> None:
    sessions, headers, _ = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.get("/discord-events", headers=headers)
        text = await resp.text()
    assert resp.status == 200
    for name, value in HEADERS.items():
        assert resp.headers.get(name) == value
    assert "<script" not in text.lower().replace(SHARED_TAG, "").replace(DE_TAG, "")
    assert 'action="/discord-events/settings"' in text
    box = text.split('name="enabled"')[1].split(">")[0]
    assert "checked" not in box
    assert "Discord events are off." in text
    assert '<span class="y">✓</span>' in text and "Create Events" in text
    assert 'formaction="/discord-events/template/check"' in text
    assert _textarea(text) == "\n" + _esc(DEFAULT_TEMPLATES[DISCORD_EVENT])
    for name in ("{title}", "{date}", "{lineup}", "{booked}"):
        assert name in text
    assert "{now_playing}" not in text and "{status}" not in text
    assert "Check and preview" in text and "Reset to default" in text
    assert "the default template" in text
    assert 'href="/"' in text  # back to the overview


async def test_page_shows_the_missing_permission_with_a_hint(store) -> None:
    store.config[ENABLED_KEY] = "true"
    sessions, headers, _ = await _session()
    bot = _bot(manage=False, create=False)
    async with make_client(DeService(bot), sessions) as client:
        text = await (await client.get("/discord-events", headers=headers)).text()
    box = text.split('name="enabled"')[1].split(">")[0]
    assert "checked" in box and "Discord events are on." in text
    assert '<span class="n">✗</span>' in text
    assert "&quot;Create Events&quot; or &quot;Manage Events&quot;" in text
    assert "role" in text


async def test_page_not_ready_without_a_server(store) -> None:
    sessions, headers, _ = await _session()
    async with make_client(DeService(_bot(with_guild=False)), sessions) as client:
        resp = await client.get("/discord-events", headers=headers)
    assert resp.status == 503


# --- the switch --------------------------------------------------------------------


async def test_enabling_and_disabling_persist(store) -> None:
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.post(
            "/discord-events/settings", headers=headers, allow_redirects=False,
            data=_form(csrf, enabled="on"),
        )
        assert resp.status == 303
        assert resp.headers["Location"] == "/discord-events?done=settings-saved"
        assert store.config[ENABLED_KEY] == "true"
        page = await (await client.get(resp.headers["Location"], headers=headers)).text()
        assert "The Discord events setting is saved." in page
        assert "checked" in page.split('name="enabled"')[1].split(">")[0]

        resp = await client.post(
            "/discord-events/settings", headers=headers, allow_redirects=False,
            data=_form(csrf),
        )
        assert resp.status == 303
    assert store.config[ENABLED_KEY] == "false"


async def test_switch_sits_in_the_header_row_without_a_save_button(store) -> None:
    sessions, headers, _ = await _session()
    async with make_client(DeService(), sessions) as client:
        text = await (await client.get("/discord-events", headers=headers)).text()
    head = text.split('class="cardhead"')[1].split("</div>")[0]
    assert "<h3>Discord events</h3>" in head and 'role="switch"' in head
    assert 'aria-label="Create a Discord event for every fully booked event"' in head
    form = text.split('action="/discord-events/settings"')[1].split("</form>")[0]
    assert 'class="btn" type="submit"' in form.split("<noscript>")[1].split("</noscript>")[0]
    assert "<noscript>" in form and form.count('type="submit"') == 1
    assert 'role="status"' in text.split('class="cardhead"')[1].split("</section>")[0]
    assert "When an event is fully booked" in text
    assert DE_TAG in text


async def test_script_is_served(store) -> None:
    sessions, headers, _ = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.get("/static/discord-events.js", headers=headers)
        body = await resp.text()
    assert resp.status == 200 and resp.content_type == "text/javascript"
    assert "innerHTML" not in body and "textContent" in body


async def test_json_answer_on_save(store) -> None:
    sessions, headers, csrf = await _session()
    headers = {**headers, "Accept": "application/json"}
    async with make_client(DeService(), sessions) as client:
        resp = await client.post(
            "/discord-events/settings", headers=headers, data=_form(csrf, enabled="on"),
            allow_redirects=False,
        )
        data = await resp.json()
    assert resp.status == 200 and data["ok"] is True and data["message"]
    assert store.config[ENABLED_KEY] == "true"


async def test_json_answer_in_maintenance(store) -> None:
    service = DeService()
    service.maintenance = lambda: texts.MAINTENANCE
    sessions, headers, csrf = await _session()
    headers = {**headers, "Accept": "application/json"}
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/discord-events/settings", headers=headers, data=_form(csrf, enabled="on")
        )
        data = await resp.json()
    assert resp.status == 503
    assert data == {"ok": False, "message": texts.MAINTENANCE}
    assert store.config == {}


async def test_json_answer_on_save_failure(store, monkeypatch) -> None:
    async def fail(self, raw):
        return ActionResult(False, "Could not save.")

    monkeypatch.setattr(AdminPageService, "save_discord_events_enabled", fail)
    sessions, headers, csrf = await _session()
    headers = {**headers, "Accept": "application/json"}
    async with make_client(DeService(), sessions) as client:
        resp = await client.post(
            "/discord-events/settings", headers=headers, data=_form(csrf, enabled="on")
        )
        data = await resp.json()
    assert resp.status == 200 and data == {"ok": False, "message": "Could not save."}


# --- template check and save -------------------------------------------------------


async def test_check_shows_preview_and_the_1000_limit(store) -> None:
    store.events = [_event("Moon & <Party>")]
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.post(
            "/discord-events/template/check", headers=headers,
            data=_form(csrf, text="Hello {title}\n{lineup}"),
        )
        text = await resp.text()
    assert resp.status == 200
    assert "The template is valid" in text
    preview = text.split('<pre class="pv">')[1].split("</pre>")[0]
    assert preview.startswith("Hello Moon &amp; &lt;") and "DJ 1" in preview
    assert " / 1000 characters" in text and " / 2000" not in text
    assert _textarea(text) == "\nHello {title}\n{lineup}"
    assert TEMPLATE_KEY not in store.config  # a check never saves


async def test_check_warns_when_the_preview_is_over_1000(store) -> None:
    store.events = [_event("X" * 1100)]
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        text = await (await client.post(
            "/discord-events/template/check", headers=headers,
            data=_form(csrf, text="{title}"),
        )).text()
    assert "1100 / 1000 characters (100 over, will be shortened)" in text
    assert "so it will be shortened" in text
    assert "The template is valid" in text


async def test_save_stores_a_valid_template(store) -> None:
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.post(
            "/discord-events/template/save", headers=headers, allow_redirects=False,
            data=_form(csrf, text="Party {title}\r\n{lineup}"),
        )
        assert resp.status == 303
        assert resp.headers["Location"] == "/discord-events?done=template-saved"
        page = await (await client.get(resp.headers["Location"], headers=headers)).text()
    assert store.config[TEMPLATE_KEY] == "Party {title}\n{lineup}"
    assert "The Discord event template is saved." in page
    assert _textarea(page) == "\nParty {title}\n{lineup}" and "a custom template" in page


async def test_save_refuses_an_invalid_template_without_storing(store) -> None:
    store.config[TEMPLATE_KEY] = "Old {title}"
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.post(
            "/discord-events/template/save", headers=headers,
            data=_form(csrf, text="New {now_playing}"),
        )
        text = await resp.text()
    assert resp.status == 400
    assert "The template was not saved" in text and "{now_playing}" in text
    assert _textarea(text) == "\nNew {now_playing}"
    assert store.config[TEMPLATE_KEY] == "Old {title}"


async def test_empty_text_resets_to_the_default(store) -> None:
    store.config[TEMPLATE_KEY] = "Old {title}"
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.post(
            "/discord-events/template/save", headers=headers, allow_redirects=False,
            data=_form(csrf, text=""),
        )
        assert resp.status == 303
        assert resp.headers["Location"] == "/discord-events?done=template-reset"
        page = await (await client.get(resp.headers["Location"], headers=headers)).text()
    assert TEMPLATE_KEY not in store.config
    assert "The Discord event template is back to the default." in page
    assert _textarea(page) == "\n" + _esc(DEFAULT_TEMPLATES[DISCORD_EVENT])


async def test_save_of_a_long_template_keeps_the_warning_on_the_page(store) -> None:
    store.events = [_event("X" * 1100)]
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.post(
            "/discord-events/template/save", headers=headers, allow_redirects=False,
            data=_form(csrf, text="{title}"),
        )
        text = await resp.text()
    assert resp.status == 200 and store.config[TEMPLATE_KEY] == "{title}"
    assert "The Discord event template is saved." in text and "will be shortened" in text


async def test_save_without_text_field_is_refused(store) -> None:
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.post(
            "/discord-events/template/save", headers=headers, data=_form(csrf),
        )
    assert resp.status == 400 and TEMPLATE_KEY not in store.config


async def test_a_6000_character_template_passes_the_body_limit(store) -> None:
    template = "{title}\n" + "ä" * 5992  # 6000 characters, about 54 KB url-encoded
    assert len(template) == 6000
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        check = await client.post(
            "/discord-events/template/check", headers=headers, data=_form(csrf, text=template),
        )
        save = await client.post(
            "/discord-events/template/save", headers=headers, allow_redirects=False,
            data=_form(csrf, text=template),
        )
        check_text = await check.text()
    assert check.status == 200 and "Too long" in check_text
    assert save.status == 400  # refused by the check (over 2000 filled), not by the body limit
    assert TEMPLATE_KEY not in store.config


async def test_xss_in_template_and_event_is_escaped(store) -> None:
    store.events = [_event(XSS_IMG)]
    store.config[TEMPLATE_KEY] = f"{XSS_SCRIPT} {XSS_IMG} {{title}}"
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        bodies = [
            await (await client.get("/discord-events", headers=headers)).text(),
            await (await client.post(
                "/discord-events/template/check", headers=headers,
                data=_form(csrf, text=f"{XSS_SCRIPT}\n{XSS_IMG}\n{{title}}"),
            )).text(),
        ]
    for body in bodies:
        assert "<script" not in body.lower().replace(SHARED_TAG, "").replace(DE_TAG, "")
        assert "<img" not in body.lower() and XSS_IMG not in body


# --- overview ----------------------------------------------------------------------


def _facts(on: bool | None) -> OverviewFacts:
    return OverviewFacts(djs=1, discord_events_on=on)


def test_overview_tile_shows_on_and_off() -> None:
    for on, status, dot in ((True, "On", "on"), (False, "Off", "off")):
        tiles = {t.title: t for t in build_tiles(1, _facts(on), None)}
        tile = tiles["Discord events"]
        assert (tile.href, tile.status, tile.dot) == ("/discord-events", status, dot)
    titles = [t.title for t in build_tiles(1, _facts(True), None)]
    assert titles.index("Discord events") == titles.index("Announcements") + 1


@pytest.mark.parametrize("enabled", ["true", "false"])
@pytest.mark.parametrize(("manage", "create", "ok"), [(False, True, True), (False, False, False)])
async def test_overview_lists_the_permission_line_on_or_off(
    store, enabled, manage, create, ok
) -> None:
    store.config[ENABLED_KEY] = enabled
    ctx = SimpleNamespace(db=object(), poster_intent=False)
    facts = await gather_facts(ctx, _bot(manage=manage, create=create), 3)
    assert Permission("Create Events", "Discord events", ok, ()) in facts.permissions
    assert facts.discord_events_on is (enabled == "true")


async def test_overview_route_shows_the_tile(store) -> None:
    sessions, headers, _ = await _session()

    class WithFacts(DeService):
        async def overview(self):
            return OverviewFacts(
                discord_events_on=True,
                permissions=[Permission("Create Events", "Discord events", True, ())],
            )

    async with make_client(WithFacts(), sessions) as client:
        text = await (await client.get("/", headers=headers)).text()
    assert '<a class="tile" href="/discord-events">' in text
    assert "Create Events <small>· Discord events</small>" in text



def test_check_panel_over_the_message_limit_does_not_say_shortened() -> None:
    from bot.services.announcement_template import TemplateCheck
    from bot.web.pages import _ann_check_panel

    check = TemplateCheck(False, ["Too long"], [], 2100, "x")
    text = _ann_check_panel(check, None, 1000)
    assert "2100 / 1000 characters (1100 over)" in text
    assert "will be shortened" not in text
    check = TemplateCheck(True, [], [], 1500, "x")
    assert "(500 over, will be shortened)" in _ann_check_panel(check, None, 1000)


# --- live preview and state text ---------------------------------------------------


async def test_preview_route_answers_json(store) -> None:
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.post(
            "/discord-events/preview", headers=headers,
            data=_form(csrf, text="Hi {title} at {location}"),
        )
        data = await resp.json()
    assert resp.status == 200
    assert set(data) == {"ok", "problems", "name", "when", "location", "description",
                         "description_html"}
    assert data["ok"] is True and data["name"] in data["description"]
    assert store.config == {}


async def test_preview_route_reports_problems(store) -> None:
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.post(
            "/discord-events/preview", headers=headers, data=_form(csrf, text="{nope}"),
        )
        data = await resp.json()
    assert data["ok"] is False and "{nope}" in data["problems"][0]


async def test_preview_route_answers_during_maintenance(store) -> None:
    service = DeService()
    service.maintenance = lambda: texts.MAINTENANCE
    sessions, headers, csrf = await _session()
    async with make_client(service, sessions) as client:
        resp = await client.post(
            "/discord-events/preview", headers=headers, data=_form(csrf, text="Hi {title}"),
        )
    assert resp.status == 200


async def test_preview_route_without_text_is_refused(store) -> None:
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.post("/discord-events/preview", headers=headers, data=_form(csrf))
    assert resp.status == 400


async def test_preview_route_takes_a_6000_character_body(store) -> None:
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.post(
            "/discord-events/preview", headers=headers,
            data=_form(csrf, text="{title}\n" + "ä" * 5992),
        )
        data = await resp.json()
    assert resp.status == 200 and data["ok"] is False


async def test_page_has_the_preview_card(store) -> None:
    sessions, headers, _ = await _session()
    async with make_client(DeService(), sessions) as client:
        text = await (await client.get("/discord-events", headers=headers)).text()
    card = text.split("<section class=\"card\" data-de-preview")[1]
    assert 'class="dc"' in card
    assert (
        "Preview with the next upcoming event, or sample data when there is none. "
        "Nothing is sent to Discord." in card
    )
    for hook in ("data-de-pv-name", "data-de-pv-when", "data-de-pv-location",
                 "data-de-pv-description", "data-de-pv-problems"):
        assert hook in card
    assert 'data-de-preview-url="/discord-events/preview"' in text
    assert "<script>" not in text.replace(DE_TAG, "")


async def test_state_text_has_a_hook_the_script_updates(store) -> None:
    sessions, headers, _ = await _session()
    async with make_client(DeService(), sessions) as client:
        text = await (await client.get("/discord-events", headers=headers)).text()
        js = await (await client.get("/static/discord-events.js", headers=headers)).text()
    assert '<p class="kv" data-de-state>Discord events are off.</p>' in text
    assert "data-de-state" in js and "focus()" in js
    assert "innerHTML" not in js


async def test_script_shows_preview_unavailable_text_when_the_first_fetch_fails(store) -> None:
    sessions, headers, _ = await _session()
    async with make_client(DeService(), sessions) as client:
        js = await (await client.get("/static/discord-events.js", headers=headers)).text()
    assert '"Preview unavailable"' in js
    assert "innerHTML" not in js


# --- event picture font --------------------------------------------------------------

FONT_KEY = de_settings.COVER_FONT_KEY


@pytest.fixture
def poster_fonts(monkeypatch) -> None:
    """The poster title uses Audiowide; one font is uploaded."""
    base = default_template()
    raw = to_json(replace(base, elements=tuple(
        replace(e, font="audiowide") if e.type == "title" else e for e in base.elements
    )))

    async def get_template(db, guild_id):
        return raw

    async def list_assets(db, guild_id):
        return [AssetInfo(5, guild_id, "font", "My <b>font</b>")]

    monkeypatch.setattr(db_posters, "get_template", get_template)
    monkeypatch.setattr(db_posters, "list_assets", list_assets)


async def _font_post(**fields):
    sessions, headers, csrf = await _session()
    async with make_client(DeService(), sessions) as client:
        resp = await client.post("/discord-events/font", headers=headers,
                                 data=_form(csrf, **fields), allow_redirects=False)
        page = await (await client.get("/discord-events", headers=headers)).text()
        return resp, page


async def test_font_card_shows_the_poster_title_font(store, poster_fonts) -> None:
    sessions, headers, _ = await _session()
    async with make_client(DeService(), sessions) as client:
        page = await (await client.get("/discord-events", headers=headers)).text()
    assert "In use: poster title font (Audiowide)." in page
    assert '<option value="" selected>Poster title font (Audiowide)</option>' in page
    assert "My &lt;b&gt;font&lt;/b&gt;" in page and "My <b>" not in page
    assert "Reset to poster font" not in page


async def test_font_choose_and_reset(store, poster_fonts) -> None:
    resp, page = await _font_post(font="upload:5")
    assert resp.status == 303 and resp.headers["Location"].endswith("done=font-saved")
    assert "upload:5" in store.config.values()
    assert '<option value="upload:5" selected>' in page and "Reset to poster font" in page
    resp, page = await _font_post(font="")
    assert resp.headers["Location"].endswith("done=font-reset")
    assert "upload:5" not in store.config.values()
    assert "In use: poster title font (Audiowide)." in page


@pytest.mark.parametrize("fields", [{"font": "upload:9"}, {"font": "noto_sans"}, {}])
async def test_unknown_font_is_refused(store, poster_fonts, fields) -> None:
    resp, _ = await _font_post(**fields)
    assert resp.status == 400 and store.config == {}


async def test_removed_font_falls_back_on_the_page(store, poster_fonts) -> None:
    await _font_post(font="orbitron")
    for key in store.config:
        store.config[key] = "upload:9"
    sessions, headers, _ = await _session()
    async with make_client(DeService(), sessions) as client:
        page = await (await client.get("/discord-events", headers=headers)).text()
    assert "The chosen font was removed" in page and "Reset to poster font" in page


async def test_font_change_is_described_for_the_history(store, poster_fonts) -> None:
    service = DeService().real
    result = await service.save_discord_event_font("orbitron")
    assert result.change is not None
    assert (result.change.old, result.change.new) == ("poster title font (Audiowide)", "Orbitron")
    assert (await service.save_discord_event_font("orbitron")).change is None
