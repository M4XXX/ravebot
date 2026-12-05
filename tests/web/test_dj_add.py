"""Tests for the Discord check and the previews on the Add a DJ page."""
import dataclasses
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import disnake
import pytest
from PIL import Image

from bot.poster.data import sample_data_with_dj
from bot.poster.template import default_template
from bot.services.management_lineup import MANAGEMENT_CHANNEL_KEY
from bot.web.service import AdminPageService, DiscordCheck, UserInfo
from tests.web import test_poster_routes as poster_tests
from tests.web.test_app import make_client
from tests.web.test_poster_routes import MANAGEMENT, PosterFake, Store, _session
from tests.web.test_service import _bot, _ctx, _guild, _member

UID = 123456789012345678

@pytest.fixture
def store(monkeypatch) -> Store:
    """The in-memory poster store of the poster route tests."""
    return poster_tests.store.__wrapped__(monkeypatch)


ROUTES = [
    ("POST", "/djs/check"),
    ("POST", "/djs/preview/poster"),
    ("GET", "/static/dj-form.js"),
]


def _png(size=(40, 20)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (200, 30, 90)).save(out, format="PNG")
    return out.getvalue()


class CheckFake(PosterFake):
    def __init__(self) -> None:
        super().__init__()
        info = UserInfo(UID, "Nova", "https://cdn.discordapp.com/a.png", True)
        self.check = DiscordCheck(info, True, "dj-booking")
        self.error: Exception | None = None
        self.looked_up: list[int | str] = []
        self.name_check: DiscordCheck | None = self.check

    async def check_discord_user(self, user_id: int):
        self.looked_up.append(user_id)
        if self.error:
            raise self.error
        return self.check

    async def check_discord_name(self, name: str):
        self.looked_up.append(name)
        if self.error:
            raise self.error
        return self.name_check


def _form(csrf: str, **fields) -> aiohttp.FormData:
    form = aiohttp.FormData()
    form.add_field("csrf", csrf)
    for key, value in fields.items():
        if isinstance(value, bytes):
            form.add_field(key, value, filename="logo.png", content_type="image/png")
        else:
            form.add_field(key, value)
    return form


async def _client(service):
    sessions, headers, csrf = _session()
    return make_client(service, sessions), headers, csrf


@pytest.mark.parametrize(("method", "path"), ROUTES)
async def test_requires_login(store, method, path) -> None:
    async with make_client(CheckFake()) as client:
        resp = await client.request(method, path, data={"csrf": "x"}, allow_redirects=False)
    assert resp.status == 303 and resp.headers["Location"] == "/login"


@pytest.mark.parametrize("path", ["/djs/check", "/djs/preview/poster"])
async def test_post_needs_csrf(store, path) -> None:
    ctx, headers, _ = await _client(CheckFake())
    async with ctx as client:
        resp = await client.post(path, headers=headers, data=_form("wrong", discord_id="1"))
    assert resp.status == 403


async def _check(service, **fields):
    ctx, headers, csrf = await _client(service)
    async with ctx as client:
        resp = await client.post("/djs/check", headers=headers, data=_form(csrf, **fields))
        return resp, await resp.json()


async def test_member(store) -> None:
    service = CheckFake()
    resp, body = await _check(service, discord_id=str(UID))
    assert resp.status == 200
    assert body["state"] == "member" and body["name"] == "Nova"
    assert body["avatar"] == "https://cdn.discordapp.com/a.png"
    assert body["sees_channel"] is True and body["will_be"] == "Discord DJ"
    assert "Rave Galaxy" in body["text"] and "#dj-booking" in body["text"]
    assert service.looked_up == [UID]


async def test_member_who_cannot_see_the_channel_is_still_a_discord_dj(store) -> None:
    service = CheckFake()
    service.check = DiscordCheck(UserInfo(UID, "Nova", None, True), False, "dj-booking")
    _, body = await _check(service, discord_id=str(UID))
    assert body["state"] == "member" and body["sees_channel"] is False
    assert body["will_be"] == "Discord DJ" and "cannot see #dj-booking" in body["text"]


async def test_not_on_the_server(store) -> None:
    service = CheckFake()
    service.check = DiscordCheck(UserInfo(UID, "Nova", None, False), None, None)
    _, body = await _check(service, discord_id=str(UID))
    assert body["state"] == "not_member" and body["sees_channel"] is None
    assert body["will_be"] == "Discord DJ" and "until they join" in body["text"]


async def test_no_such_user(store) -> None:
    service = CheckFake()
    service.check = None
    _, body = await _check(service, discord_id=str(UID))
    assert body["state"] == "unknown" and body["will_be"] == "Discord DJ"
    assert "No Discord user" in body["text"]


async def test_lookup_failure_is_readable(store) -> None:
    service = CheckFake()
    service.error = RuntimeError("boom <script>")
    resp, body = await _check(service, discord_id=str(UID))
    assert resp.status == 200 and body["state"] == "unknown"
    assert "could not be checked" in body["text"] and "boom" not in body["text"]


async def test_empty_is_a_guest(store) -> None:
    service = CheckFake()
    _, body = await _check(service, discord_id="  ")
    assert body["state"] == "guest" and body["will_be"] == "Guest" and body["name"] is None
    assert service.looked_up == []


@pytest.mark.parametrize("raw", ["abc", "123", "12 34", "1" * 30])
async def test_invalid_id(store, raw) -> None:
    service = CheckFake()
    _, body = await _check(service, discord_id=raw)
    assert body["state"] == "invalid" and "17 to 20 digits" in body["text"]
    assert body["will_be"] is None and "cannot be saved" in body["text"]
    assert service.looked_up == []


async def test_check_answers_during_maintenance(store) -> None:
    service = CheckFake()
    service.paused = "A backup is being restored."
    resp, body = await _check(service, discord_id=str(UID))
    assert resp.status == 200 and body["state"] == "member"


# --- poster preview ---------------------------------------------------------------------


async def _preview(service, **fields):
    ctx, headers, csrf = await _client(service)
    async with ctx as client:
        resp = await client.post(
            "/djs/preview/poster", headers=headers, data=_form(csrf, **fields)
        )
        return resp, await resp.read()


async def test_preview_is_a_1080x1920_jpeg(store) -> None:
    resp, body = await _preview(CheckFake(), name="Luna Drift")
    assert resp.status == 200 and resp.content_type == "image/jpeg"
    assert Image.open(io.BytesIO(body)).size == (1080, 1920)


async def test_preview_with_logo_and_posters_off(store) -> None:
    resp, body = await _preview(CheckFake(), name="Luna Drift", logo=_png())
    assert resp.status == 200 and Image.open(io.BytesIO(body)).size == (1080, 1920)
    assert store.config == {}  # nothing was stored


@pytest.mark.parametrize(
    ("logo", "text"),
    [
        (b"not an image", "not a usable image"),
        (b"\x89PNG" + b"0" * (5 * 1024 * 1024), "too big"),
    ],
)
async def test_preview_bad_logo_is_400_with_the_dj_logo_text(store, logo, text) -> None:
    resp, body = await _preview(CheckFake(), name="Luna", logo=logo)
    assert resp.status == 400 and resp.content_type == "text/plain"
    assert text in body.decode()
    assert "PNG or JPEG" in body.decode()


async def test_preview_without_a_name_is_400(store) -> None:
    resp, body = await _preview(CheckFake(), name="   ")
    assert resp.status == 400 and b"name" in body


async def test_preview_answers_during_maintenance(store) -> None:
    service = CheckFake()
    service.paused = "A backup is being restored."
    resp, _ = await _preview(service, name="Luna")
    assert resp.status == 200


async def test_preview_uses_the_stored_template(store) -> None:
    store.template = "not json"  # unreadable: the default is used, still renders
    resp, _ = await _preview(CheckFake(), name="Luna")
    assert resp.status == 200


def test_sample_event_has_the_new_dj_in_slot_two() -> None:
    data = sample_data_with_dj(default_template(), "Luna Drift", None)
    assert [s.name for s in data.slots] == ["Nova Pulse", "Luna Drift", "DJ Static"]
    assert data.slots[1].logo is None and data.slots[0].logo and data.slots[2].logo
    assert data.slots[1].time > data.slots[0].time


# --- script --------------------------------------------------------------------------


async def test_script_is_served_behind_login_and_page_loads_it(store) -> None:
    ctx, headers, _ = await _client(CheckFake())
    async with ctx as client:
        resp = await client.get("/static/dj-form.js", headers=headers)
        text = await resp.text()
        page = await (await client.get("/djs/add", headers=headers)).text()
    assert resp.status == 200 and resp.content_type == "text/javascript"
    assert "innerHTML" not in text and "/djs/check" in text and "/djs/preview/poster" in text
    assert '<script src="/static/dj-form.js" defer></script>' in page


# --- the real service check ----------------------------------------------------------------


async def test_service_member_sees_channel(store) -> None:
    store.config[MANAGEMENT_CHANNEL_KEY] = str(MANAGEMENT)
    member = _member()
    guild = _guild(member)
    channel = MagicMock()
    channel.name = "dj-booking"
    channel.permissions_for = MagicMock(return_value=SimpleNamespace(view_channel=True))
    guild.get_channel = MagicMock(return_value=channel)
    result = await AdminPageService(_ctx(), _bot(guild)).check_discord_user(UID)
    assert result.info.on_server and result.sees_channel is True
    assert result.channel_name == "dj-booking"
    channel.permissions_for.assert_called_once_with(member)


async def test_service_member_cannot_see_channel(store) -> None:
    store.config[MANAGEMENT_CHANNEL_KEY] = str(MANAGEMENT)
    guild = _guild(_member())
    channel = MagicMock()
    channel.name = "dj-booking"
    channel.permissions_for = MagicMock(return_value=SimpleNamespace(view_channel=False))
    guild.get_channel = MagicMock(return_value=channel)
    result = await AdminPageService(_ctx(), _bot(guild)).check_discord_user(UID)
    assert result.sees_channel is False


async def test_service_no_channel_configured(store) -> None:
    guild = _guild(_member())
    result = await AdminPageService(_ctx(), _bot(guild)).check_discord_user(UID)
    assert result.info.on_server and result.sees_channel is None


async def test_service_not_member_and_deleted_account(store) -> None:
    user = SimpleNamespace(
        id=UID, global_name="G", name="raw", display_avatar=MagicMock()
    )
    guild = _guild(None)
    result = await AdminPageService(_ctx(), _bot(guild, user)).check_discord_user(UID)
    assert not result.info.on_server and result.sees_channel is None
    resp = MagicMock()
    resp.status = 404
    gone = disnake.NotFound(resp, "x")
    assert await AdminPageService(_ctx(), _bot(guild, None, gone)).check_discord_user(UID) is None


async def test_service_outage_raises(store) -> None:
    guild = _guild(None)
    bot = _bot(guild, None, RuntimeError("down"))
    with pytest.raises(RuntimeError):
        await AdminPageService(_ctx(), bot).check_discord_user(UID)


# --- dimmed neighbours, one lineup, lock, strict lookup ----------------------------------------


def test_dimmed_rows_are_darker_and_the_new_dj_row_is_not() -> None:
    from bot.poster.dim import render_dimmed
    from bot.poster.fonts import FontLibrary
    from bot.poster.render import lineup_layout, render
    from bot.poster.template import default_template

    template = default_template()
    data = sample_data_with_dj(template, "Luna Drift", None)
    fonts = FontLibrary()
    plain = Image.open(io.BytesIO(render(data, template, None, {}, fonts))).convert("L")
    dimmed = Image.open(io.BytesIO(render_dimmed(data, template, None, {}, fonts))).convert("L")
    element = next(e for e in template.elements if e.type == "lineup")
    rows = lineup_layout(3, element, template.lineup).rows

    def mean(image, row):
        crop = image.crop((row.x, row.y, row.x + row.w, row.y + row.h))
        return sum(crop.get_flattened_data()) / (row.w * row.h)

    assert mean(dimmed, rows[0]) < mean(plain, rows[0]) * 0.7
    assert mean(dimmed, rows[2]) < mean(plain, rows[2]) * 0.7
    assert abs(mean(dimmed, rows[1]) - mean(plain, rows[1])) < 1.5  # JPEG noise only


async def test_page_gives_the_mock_the_poster_sample_lineup(store) -> None:
    from bot.poster.data import dj_preview_lineup

    ctx, headers, _ = await _client(CheckFake())
    async with ctx as client:
        page = await (await client.get("/djs/add", headers=headers)).text()
    lineup = dj_preview_lineup()
    assert lineup["names"] == "Nova Pulse|DJ Static" and lineup["times"] == "20:00|21:00|22:00"
    for key, value in lineup.items():
        assert f'data-{key}="{value}"' in page
    data = sample_data_with_dj(default_template(), "X", None)
    assert [s.time for s in data.slots] == lineup["times"].split("|")
    assert [data.slots[0].name, data.slots[2].name] == lineup["names"].split("|")


async def test_logo_is_processed_inside_the_preview_lock(store, monkeypatch) -> None:
    from bot.web import poster_service

    service = CheckFake()
    seen: list[bool] = []
    real = poster_service.process_logo_async

    async def spy(data):
        seen.append(service.poster._preview_lock.locked())
        return await real(data)

    monkeypatch.setattr(poster_service, "process_logo_async", spy)
    resp, _ = await _preview(service, name="Luna", logo=_png())
    assert resp.status == 200 and seen == [True]


async def test_service_temporary_error_is_not_reported_as_not_member(store) -> None:
    guild = _guild(None)
    resp = MagicMock()
    resp.status = 503
    guild.fetch_member = AsyncMock(side_effect=disnake.HTTPException(resp, "down"))
    user = SimpleNamespace(id=UID, global_name="G", name="raw", display_avatar=MagicMock())
    with pytest.raises(disnake.HTTPException):
        await AdminPageService(_ctx(), _bot(guild, user)).check_discord_user(UID)


# --- preview with a saved DJ ---------------------------------------------------------------


class _Djs:
    def __init__(self, logo) -> None:
        self.logo = logo
        self.asked: list[int] = []

    async def get_dj_logo(self, dj_id: int):
        self.asked.append(dj_id)
        return self.logo


async def test_preview_with_id_uses_the_stored_logo(store, monkeypatch) -> None:
    seen = []
    real = sample_data_with_dj

    def spy(template, name, logo):
        seen.append(logo)
        return real(template, name, logo)

    monkeypatch.setattr("bot.web.poster_service.sample_data_with_dj", spy)
    service = CheckFake()
    service.djs = _Djs(_png())
    resp, body = await _preview(service, name="Luna", id="-5")
    assert resp.status == 200 and Image.open(io.BytesIO(body)).size == (1080, 1920)
    assert service.djs.asked == [-5] and seen[0]


async def test_preview_picked_file_wins_over_the_stored_logo(store) -> None:
    service = CheckFake()
    service.djs = _Djs(_png())
    resp, _ = await _preview(service, name="Luna", id="-5", logo=_png())
    assert resp.status == 200 and service.djs.asked == []


@pytest.mark.parametrize("raw", ["abc", "", "9" * 30, "-" + "9" * 30])
async def test_preview_with_a_bad_id_has_no_stored_logo(store, raw) -> None:
    service = CheckFake()
    service.djs = _Djs(_png())
    resp, _ = await _preview(service, name="Luna", id=raw)
    assert resp.status == 200 and service.djs.asked == []


# --- check by Discord user name -------------------------------------------------------------

BOTH = "Enter either a Discord user ID or a Discord user name, not both."
PENDING = (
    "No member with this name on this server. The DJ is saved as a guest and linked "
    "automatically when someone with this name joins."
)


async def test_name_found_is_a_member_with_the_id(store) -> None:
    service = CheckFake()
    resp, body = await _check(service, discord_id="", discord_name="@Luna_DJ")
    assert resp.status == 200 and service.looked_up == ["luna_dj"]
    assert body["state"] == "member" and body["will_be"] == "Discord DJ"
    assert body["discord_id"] == str(UID) and body["name"] == "Nova"
    assert body["avatar"] == "https://cdn.discordapp.com/a.png"
    assert body["sees_channel"] is True and "#dj-booking" in body["text"]


async def test_name_of_a_member_who_is_already_a_dj_will_not_be_linked(store) -> None:
    service = CheckFake()
    service.name_check = dataclasses.replace(service.check, already_dj=True)
    _, body = await _check(service, discord_name="luna_dj")
    assert body["state"] == "already_dj" and body["will_be"] is None
    assert "already a DJ" in body["text"] and body["discord_id"] == str(UID)


async def test_service_name_check_says_when_the_member_is_already_a_dj(store) -> None:
    from unittest.mock import patch

    from bot.web import service as service_mod

    member = _member()
    member.name = "luna_dj"
    guild = _guild(member)
    guild.members = [member]
    for row, expected in (({"discord_user_id": UID}, True), (None, False)):
        with patch.object(service_mod, "get_dj_row", new=AsyncMock(return_value=row)):
            found = await AdminPageService(_ctx(), _bot(guild)).check_discord_name("luna_dj")
        assert found.already_dj is expected


async def test_name_not_found_is_a_pending_guest(store) -> None:
    service = CheckFake()
    service.name_check = None
    _, body = await _check(service, discord_name="luna_dj")
    assert body["state"] == "guest_pending" and body["will_be"] == "Guest"
    assert body["text"] == PENDING and "discord_id" not in body


async def test_name_lookup_failure_is_unknown(store) -> None:
    service = CheckFake()
    service.error = RuntimeError("boom")
    _, body = await _check(service, discord_name="luna_dj")
    assert body["state"] == "unknown" and "could not be checked" in body["text"]
    assert "boom" not in body["text"]


async def test_id_and_name_together_are_invalid(store) -> None:
    service = CheckFake()
    _, body = await _check(service, discord_id=str(UID), discord_name="luna_dj")
    assert body["state"] == "invalid" and body["text"] == BOTH and body["will_be"] is None
    assert service.looked_up == []


async def test_bad_name_is_invalid(store) -> None:
    service = CheckFake()
    _, body = await _check(service, discord_name="lu na")
    assert body["state"] == "invalid" and "not a valid Discord user name" in body["text"]
    assert service.looked_up == []


async def test_empty_name_and_id_is_a_guest(store) -> None:
    service = CheckFake()
    _, body = await _check(service, discord_id=" ", discord_name=" ")
    assert body["state"] == "guest" and service.looked_up == []


async def test_service_name_check_finds_the_member(store) -> None:
    store.config[MANAGEMENT_CHANNEL_KEY] = str(MANAGEMENT)
    member = _member()
    member.name = "Luna_DJ"
    guild = _guild(member)
    guild.members = [SimpleNamespace(id=5, name="other"), member]
    guild.query_members = AsyncMock(return_value=[])
    channel = MagicMock()
    channel.name = "dj-booking"
    channel.permissions_for = MagicMock(return_value=SimpleNamespace(view_channel=False))
    guild.get_channel = MagicMock(return_value=channel)
    result = await AdminPageService(_ctx(), _bot(guild)).check_discord_name("luna_dj")
    assert result.info.user_id == UID and result.info.on_server
    assert result.info.name == "Nova" and result.sees_channel is False
    channel.permissions_for.assert_called_once_with(member)


async def test_service_name_check_not_found_and_no_server(store) -> None:
    guild = _guild(None)
    guild.members = []
    guild.query_members = AsyncMock(return_value=[])
    assert await AdminPageService(_ctx(), _bot(guild)).check_discord_name("luna_dj") is None
    with pytest.raises(RuntimeError):
        await AdminPageService(_ctx(), _bot(None)).check_discord_name("luna_dj")


async def test_script_sends_both_fields_and_excludes_them(store) -> None:
    ctx, headers, _ = await _client(CheckFake())
    async with ctx as client:
        text = await (await client.get("/static/dj-form.js", headers=headers)).text()
    assert 'name="discord_name"' in text and '"discord_name"' in text
    assert ".disabled" in text
