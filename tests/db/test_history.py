"""Tests for bot/db/history.py (SQL shape)."""
import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.db import history


@pytest.mark.asyncio
async def test_insert_is_parameterized_and_returns_id() -> None:
    pool = MagicMock()
    pool.fetchval = AsyncMock(return_value=5)
    new_id = await history.insert(
        pool, guild_id=1, actor_kind="admin", actor_id=2, actor_name="A", area="x",
        action="y", summary="s", old_value=None, new_value="n", count=3,
    )
    assert new_id == 5
    sql = pool.fetchval.await_args.args[0]
    assert "INSERT INTO admin_history" in sql and "RETURNING id" in sql
    assert pool.fetchval.await_args.args[1:] == (1, "admin", 2, "A", "x", "y", "s", None, "n", 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("given,used", [(0, 1), (-5, 1), (25, 25), (500, 100)])
async def test_list_page_clamps_limit(given: int, used: int) -> None:
    pool = MagicMock()
    pool.fetch = AsyncMock(return_value=[])
    assert await history.list_page(pool, 1, None, given) == []
    sql = pool.fetch.await_args.args[0]
    assert "ORDER BY id DESC" in sql and "id < $2" in sql
    assert pool.fetch.await_args.args[1:] == (1, None, used)


@pytest.mark.asyncio
async def test_delete_older_than_parses_count() -> None:
    pool = MagicMock()
    pool.execute = AsyncMock(return_value="DELETE 4")
    cutoff = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    assert await history.delete_older_than(pool, cutoff) == 4
    assert pool.execute.await_args.args[1] == cutoff
    assert "at < $1" in pool.execute.await_args.args[0]


@pytest.mark.asyncio
async def test_latest_none_when_empty() -> None:
    pool = MagicMock()
    pool.fetchrow = AsyncMock(return_value=None)
    assert await history.latest(pool, 1) is None
