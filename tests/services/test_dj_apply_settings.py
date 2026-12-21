"""Tests for bot/services/dj_apply_settings.py (in-memory config, no database)."""
import pytest

from bot.db import config
from bot.services import dj_apply_settings as s

G = 1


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


def test_constants() -> None:
    assert s.REVIEW_RIGHT == "button:dj-application-review"
    assert s.CLEAR_RIGHT == "button:dj-application-clear"
    keys = {s.ENABLED_KEY, s.CHANNEL_KEY, s.REVIEW_KEY, s.MESSAGE_KEY, s.TEXT_KEY}
    assert len(keys) == 5


async def test_defaults(store) -> None:
    assert await s.load(None, G) == s.DjApplySettings(False, None, True, None)


async def test_round_trips(store) -> None:
    await s.set_enabled(None, G, True)
    await s.set_channel(None, G, 55)
    await s.set_review(None, G, False)
    await s.set_message(None, G, 55, 99)
    assert await s.load(None, G) == s.DjApplySettings(True, 55, False, (55, 99))
    await s.set_text(None, G, True)
    assert (await s.load(None, G)).text is True
    await s.set_text(None, G, False)
    assert (await s.load(None, G)).text is False
    await s.set_enabled(None, G, False)
    await s.set_channel(None, G, None)
    await s.set_review(None, G, True)
    await s.clear_message(None, G)
    assert await s.load(None, G) == s.DjApplySettings(False, None, True, None)
    assert store == {
        (G, s.ENABLED_KEY): "false", (G, s.REVIEW_KEY): "true", (G, s.TEXT_KEY): "false",
    }


async def test_unparsable_values_load_as_none(store) -> None:
    store[(G, s.CHANNEL_KEY)] = "abc"
    store[(G, s.MESSAGE_KEY)] = "1:x"
    loaded = await s.load(None, G)
    assert loaded.channel_id is None and loaded.message is None
    store[(G, s.MESSAGE_KEY)] = "garbage"
    assert (await s.load(None, G)).message is None
