"""Tests for bot/db/discord_events.py."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.db import discord_events as de


def test_state_constants() -> None:
    assert (de.CLAIMED, de.CREATED, de.GONE) == ("claimed", "created", "gone")


@pytest.mark.asyncio
async def test_list_rows_maps_records() -> None:
    pool = MagicMock()
    pool.fetch = AsyncMock(
        return_value=[
            {"event_id": "e1", "discord_event_id": 5, "state": "created",
             "digest": "d", "poster_id": 3},
            {"event_id": "e2", "discord_event_id": None, "state": "claimed",
             "digest": "", "poster_id": None},
        ]
    )
    rows = await de.list_rows(pool)
    assert rows == [
        de.DiscordEventRow("e1", 5, "created", "d", 3),
        de.DiscordEventRow("e2", None, "claimed", "", None),
    ]
    (sql,) = pool.fetch.await_args.args
    assert "FROM discord_events" in sql


@pytest.mark.asyncio
@pytest.mark.parametrize(("tag", "expected"), [("INSERT 0 1", True), ("INSERT 0 0", False)])
async def test_claim(tag: str, expected: bool) -> None:
    pool = MagicMock()
    pool.execute = AsyncMock(return_value=tag)
    assert await de.claim(pool, "e1") is expected
    sql, event_id = pool.execute.await_args.args
    assert "INSERT INTO discord_events" in sql
    assert "'claimed'" in sql or "DEFAULT" in sql or "state" in sql
    assert "ON CONFLICT (event_id) DO NOTHING" in sql
    assert event_id == "e1"


@pytest.mark.asyncio
async def test_set_created() -> None:
    pool = MagicMock()
    pool.execute = AsyncMock()
    await de.set_created(pool, "e1", 99, "dg", 4)
    sql, *args = pool.execute.await_args.args
    assert "UPDATE discord_events" in sql and "state = 'created'" in sql
    assert "discord_event_id = $2" in sql and "digest = $3" in sql and "poster_id = $4" in sql
    assert args == ["e1", 99, "dg", 4]


@pytest.mark.asyncio
async def test_set_edited() -> None:
    pool = MagicMock()
    pool.execute = AsyncMock()
    await de.set_edited(pool, "e1", "dg", None)
    sql, *args = pool.execute.await_args.args
    assert "UPDATE discord_events" in sql and "digest = $2" in sql and "poster_id = $3" in sql
    assert "state" not in sql
    assert args == ["e1", "dg", None]


@pytest.mark.asyncio
async def test_set_state() -> None:
    pool = MagicMock()
    pool.execute = AsyncMock()
    await de.set_state(pool, "e1", de.GONE)
    sql, *args = pool.execute.await_args.args
    assert "UPDATE discord_events SET state = $2 WHERE event_id = $1" in " ".join(sql.split())
    assert args == ["e1", "gone"]


@pytest.mark.asyncio
async def test_delete_row() -> None:
    pool = MagicMock()
    pool.execute = AsyncMock()
    await de.delete_row(pool, "e1")
    sql, event_id = pool.execute.await_args.args
    assert "DELETE FROM discord_events WHERE event_id = $1" in sql
    assert event_id == "e1"
