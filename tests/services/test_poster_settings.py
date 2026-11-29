"""Tests for bot/services/poster_settings.py (in-memory fakes, no database)."""
from types import SimpleNamespace

import pytest

from bot.db import config
from bot.services import poster_settings as s
from bot.services.announcement_settings import ANNOUNCE_CHANNEL_KEY
from bot.services.management_lineup import MANAGEMENT_CHANNEL_KEY
from bot.ui import texts

G = 1
MGMT = 10
POSTERS = 20
ALL = {
    "view_channel": True,
    "read_message_history": True,
    "send_messages": True,
    "embed_links": True,
    "attach_files": True,
}
LABELS = {
    "view_channel": "View Channel",
    "read_message_history": "Read Message History",
    "send_messages": "Send Messages",
    "embed_links": "Embed Links",
    "attach_files": "Attach Files",
}


@pytest.fixture
def store(monkeypatch):
    values: dict[tuple[int, str], str] = {}

    async def get_value(db, guild_id, key):
        return values.get((guild_id, key))

    async def set_value(db, guild_id, key, value):
        values[(guild_id, key)] = value

    async def delete_value(db, guild_id, key):
        values.pop((guild_id, key), None)

    monkeypatch.setattr(config, "get_value", get_value)
    monkeypatch.setattr(config, "set_value", set_value)
    monkeypatch.setattr(config, "delete_value", delete_value)
    return values


class Channel:
    def __init__(self, name, **denied):
        self.name = name
        self.perms = SimpleNamespace(**(ALL | denied))

    def permissions_for(self, member):
        return self.perms


def _guild(channels):
    return SimpleNamespace(id=G, me=object(), get_channel=channels.get)


def _settings(channel_id=POSTERS, intent=True):
    return s.PosterSettings(True, channel_id, True, True, intent)


def _channels(mgmt=None, posters=None):
    return {MGMT: mgmt or Channel("mgmt"), POSTERS: posters or Channel("posters")}


async def test_defaults(store):
    assert await s.load(None, G, True) == s.PosterSettings(False, None, True, True, True)
    assert (await s.load(None, G, False)).intent is False


def test_config_keys():
    assert s.POSTER_ENABLED_KEY == "poster_enabled"
    assert s.POSTER_CHANNEL_KEY == "poster_channel"
    assert s.POSTER_GENERAL_KEY == "announcement_general_poster"
    assert s.POSTER_START_KEY == "announcement_start_poster"


async def test_set_enabled(store):
    await s.set_enabled(None, G, True)
    assert (await s.load(None, G, True)).enabled is True
    await s.set_enabled(None, G, False)
    assert (await s.load(None, G, True)).enabled is False


async def test_set_channel(store):
    await s.set_channel(None, G, POSTERS)
    assert (await s.load(None, G, True)).channel_id == POSTERS
    await s.set_channel(None, G, None)
    assert (await s.load(None, G, True)).channel_id is None
    assert (G, s.POSTER_CHANNEL_KEY) not in store


async def test_bad_channel_value_is_unset(store):
    store[(G, s.POSTER_CHANNEL_KEY)] = "x"
    assert (await s.load(None, G, True)).channel_id is None


async def test_set_kind(store):
    await s.set_kind(None, G, "general", False)
    settings = await s.load(None, G, True)
    assert (settings.general, settings.start) == (False, True)
    await s.set_kind(None, G, "general", True)
    await s.set_kind(None, G, "start", False)
    settings = await s.load(None, G, True)
    assert (settings.general, settings.start) == (True, False)


async def test_set_kind_rejects_unknown_kind(store):
    with pytest.raises(ValueError):
        await s.set_kind(None, G, "other", True)
    assert store == {}


async def test_nothing_missing(store):
    store[(G, MANAGEMENT_CHANNEL_KEY)] = str(MGMT)
    assert await s.missing_requirements(None, _guild(_channels()), _settings()) == []


@pytest.mark.parametrize("value", [None, "x", "999"])
async def test_missing_management_channel(store, value):
    if value is not None:
        store[(G, MANAGEMENT_CHANNEL_KEY)] = value
    missing = await s.missing_requirements(None, _guild(_channels()), _settings())
    assert missing == [texts.POSTER_MISSING_MANAGEMENT_CHANNEL]


@pytest.mark.parametrize("channel_id", [None, 999])
async def test_missing_poster_channel(store, channel_id):
    store[(G, MANAGEMENT_CHANNEL_KEY)] = str(MGMT)
    missing = await s.missing_requirements(
        None, _guild(_channels()), _settings(channel_id=channel_id)
    )
    assert missing == [texts.POSTER_MISSING_CHANNEL]


async def test_missing_intent(store):
    store[(G, MANAGEMENT_CHANNEL_KEY)] = str(MGMT)
    missing = await s.missing_requirements(None, _guild(_channels()), _settings(intent=False))
    assert missing == [texts.POSTER_MISSING_INTENT]


@pytest.mark.parametrize("permission", ["view_channel", "read_message_history"])
async def test_missing_poster_channel_permission(store, permission):
    store[(G, MANAGEMENT_CHANNEL_KEY)] = str(MGMT)
    channels = _channels(posters=Channel("posters", **{permission: False}))
    missing = await s.missing_requirements(None, _guild(channels), _settings())
    assert missing == [texts.poster_missing_permission(LABELS[permission], "posters")]


@pytest.mark.parametrize(
    "permission", ["view_channel", "send_messages", "embed_links", "attach_files"]
)
async def test_missing_management_channel_permission(store, permission):
    store[(G, MANAGEMENT_CHANNEL_KEY)] = str(MGMT)
    channels = _channels(mgmt=Channel("mgmt", **{permission: False}))
    missing = await s.missing_requirements(None, _guild(channels), _settings())
    assert missing == [texts.poster_missing_permission(LABELS[permission], "mgmt")]


async def test_only_the_relevant_permissions_are_checked_per_channel(store):
    store[(G, MANAGEMENT_CHANNEL_KEY)] = str(MGMT)
    channels = _channels(
        mgmt=Channel("mgmt", read_message_history=False),
        posters=Channel("posters", send_messages=False, attach_files=False),
    )
    assert await s.missing_requirements(None, _guild(channels), _settings()) == []


async def test_everything_missing_is_listed(store):
    missing = await s.missing_requirements(
        None, _guild({}), _settings(channel_id=None, intent=False)
    )
    assert missing == [
        texts.POSTER_MISSING_MANAGEMENT_CHANNEL,
        texts.POSTER_MISSING_CHANNEL,
        texts.POSTER_MISSING_INTENT,
    ]


def test_requirement_texts():
    assert texts.poster_missing_permission("Attach Files", "mgmt") == (
        "I am missing the permission Attach Files in #mgmt."
    )
    for text in (
        texts.POSTER_MISSING_MANAGEMENT_CHANNEL,
        texts.POSTER_MISSING_CHANNEL,
        texts.POSTER_MISSING_INTENT,
    ):
        assert text.endswith(".") and text.count(". ") == 0


# --- the announcement channel ------------------------------------------------------------

ANN = 30


def _with_announcements(store, mgmt_id=MGMT, announcement=ANN):
    store[(G, MANAGEMENT_CHANNEL_KEY)] = str(mgmt_id)
    store[(G, ANNOUNCE_CHANNEL_KEY)] = str(announcement)


@pytest.mark.parametrize("permission", ["send_messages", "attach_files"])
async def test_missing_announcement_channel_permission(store, permission):
    _with_announcements(store)
    channels = _channels() | {ANN: Channel("news", **{permission: False})}
    missing = await s.missing_requirements(None, _guild(channels), _settings())
    assert missing == [texts.poster_missing_permission(LABELS[permission], "news")]


async def test_announcement_channel_needs_nothing_else(store):
    _with_announcements(store)
    denied = {"view_channel": True, "read_message_history": False, "embed_links": False}
    channels = _channels() | {ANN: Channel("news", **denied)}
    assert await s.missing_requirements(None, _guild(channels), _settings()) == []


@pytest.mark.parametrize("value", ["999", "junk"])
async def test_an_unknown_announcement_channel_is_not_required(store, value):
    _with_announcements(store, announcement=value)
    assert await s.missing_requirements(None, _guild(_channels()), _settings()) == []


async def test_one_channel_for_both_names_a_permission_once(store):
    _with_announcements(store, announcement=MGMT)
    channels = _channels(mgmt=Channel("mgmt", attach_files=False))
    missing = await s.missing_requirements(None, _guild(channels), _settings())
    assert missing == [texts.poster_missing_permission("Attach Files", "mgmt")]


@pytest.mark.parametrize(
    "denied,readable",
    [({}, True), ({"view_channel": False}, False), ({"read_message_history": False}, False)],
)
def test_can_read_images(denied, readable):
    assert s.can_read_images(Channel("posters", **denied), object()) is readable
