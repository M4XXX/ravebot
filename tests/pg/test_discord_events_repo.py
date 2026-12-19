"""Real-SQL checks of bot/db/discord_events.py set_created (an upsert)."""
from bot.db import discord_events as de


async def test_set_created_inserts_a_missing_row(pool) -> None:
    await de.set_created(pool, "E1", 55, "abc", 3, "orbitron")
    assert await de.list_rows(pool) == [
        de.DiscordEventRow("E1", 55, de.CREATED, "abc", 3, "orbitron")
    ]


async def test_set_created_updates_a_claimed_row(pool) -> None:
    assert await de.claim(pool, "E1")
    await de.set_created(pool, "E1", 56, "def", None)
    assert await de.list_rows(pool) == [de.DiscordEventRow("E1", 56, de.CREATED, "def", None)]


async def test_set_edited_stores_the_cover_font(pool) -> None:
    await de.set_created(pool, "E1", 55, "abc", 3)
    await de.set_edited(pool, "E1", "def", 4, "audiowide")
    assert await de.list_rows(pool) == [
        de.DiscordEventRow("E1", 55, de.CREATED, "def", 4, "audiowide")
    ]
