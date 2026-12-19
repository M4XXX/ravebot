"""Tests for bot/services/discord_event_settings.py (in-memory fakes, no database)."""
from types import SimpleNamespace

import pytest

from bot.db import config
from bot.services import announcement_template as at
from bot.services import discord_event_settings as s

G = 1


@pytest.fixture
def values(monkeypatch):
    store: dict[tuple[int, str], str] = {}

    async def get_value(db, guild_id, key):
        return store.get((guild_id, key))

    async def set_value(db, guild_id, key, value):
        store[(guild_id, key)] = value

    async def delete_value(db, guild_id, key):
        store.pop((guild_id, key), None)

    monkeypatch.setattr(config, "get_value", get_value)
    monkeypatch.setattr(config, "set_value", set_value)
    monkeypatch.setattr(config, "delete_value", delete_value)
    return store


async def test_defaults(values):
    loaded = await s.load(None, G)
    assert loaded == s.DiscordEventSettings(False, at.DEFAULT_TEMPLATES[at.DISCORD_EVENT])


async def test_round_trip(values):
    await s.set_enabled(None, G, True)
    check = await s.save_template(None, G, "Hello {title}")
    assert check.ok
    loaded = await s.load(None, G)
    assert loaded.enabled is True
    assert loaded.template == "Hello {title}"
    await s.set_enabled(None, G, False)
    assert (await s.load(None, G)).enabled is False


@pytest.mark.parametrize("text", ["Hi {nope}", "x" * 2001])
async def test_invalid_template_not_stored(values, text):
    check = await s.save_template(None, G, text)
    assert not check.ok
    assert (G, s.TEMPLATE_KEY) not in values


async def test_empty_text_resets(values):
    await s.save_template(None, G, "Hello {title}")
    check = await s.save_template(None, G, "   ")
    assert check.ok
    assert (G, s.TEMPLATE_KEY) not in values
    assert (await s.load(None, G)).template == at.DEFAULT_TEMPLATES[at.DISCORD_EVENT]


def _guild(manage=False, create=False):
    perms = SimpleNamespace(manage_events=manage, create_events=create)
    return SimpleNamespace(me=SimpleNamespace(guild_permissions=perms))


@pytest.mark.parametrize(
    ("guild", "expected"),
    [
        (_guild(create=True), True),
        (_guild(manage=True), True),
        (_guild(), False),
        (None, False),
        (SimpleNamespace(me=None), False),
    ],
)
def test_can_manage_events(guild, expected):
    assert s.can_manage_events(guild) is expected


async def test_cover_font_round_trip(values):
    await s.set_cover_font(None, G, "orbitron")
    assert (await s.load(None, G)).cover_font == "orbitron"
    await s.set_cover_font(None, G, "")
    assert (await s.load(None, G)).cover_font == "" and values == {}
