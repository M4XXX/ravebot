"""Tests for bot/db/admin_rights.py."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.db.test_bookings import _make_conn, _make_pool


@pytest.mark.asyncio
async def test_load_defaults() -> None:
    from bot.db.admin_rights import load_defaults

    pool = MagicMock()
    pool.fetch = AsyncMock(
        return_value=[
            {"right_key": "setup", "allowed": False},
            {"right_key": "dj add", "allowed": True},
        ]
    )
    assert await load_defaults(pool) == {"setup": False, "dj add": True}
    assert "FROM admin_right_defaults" in pool.fetch.await_args.args[0]


@pytest.mark.asyncio
async def test_save_defaults_replaces_in_one_transaction() -> None:
    from bot.db.admin_rights import save_defaults

    conn = _make_conn(None)
    pool = _make_pool(conn)
    await save_defaults(pool, {"setup": False, "dj add": True})
    conn.transaction.assert_called_once()
    sql = [c.args[0] for c in conn.execute.await_args_list]
    assert sql[0] == "DELETE FROM admin_right_defaults"
    assert "INSERT INTO admin_right_defaults" in sql[1]
    assert conn.execute.await_args_list[1].args[1:] == (["setup", "dj add"], [False, True])


@pytest.mark.asyncio
async def test_load_and_mark_announced() -> None:
    from bot.db.admin_rights import load_announced, mark_announced

    pool = MagicMock()
    pool.fetch = AsyncMock(return_value=[{"right_key": "setup"}])
    pool.execute = AsyncMock()
    assert await load_announced(pool) == {"setup"}
    await mark_announced(pool, ["dj add"])
    sql, keys = pool.execute.await_args.args
    assert "INSERT INTO admin_right_announced" in sql and "ON CONFLICT DO NOTHING" in sql
    assert keys == ["dj add"]


@pytest.mark.asyncio
async def test_load_custom_groups_by_admin() -> None:
    from bot.db.admin_rights import load_custom

    pool = MagicMock()
    pool.fetch = AsyncMock(
        return_value=[
            {"discord_user_id": 1, "right_key": "setup", "allowed": False},
            {"discord_user_id": 1, "right_key": "dj add", "allowed": True},
            {"discord_user_id": 2, "right_key": "setup", "allowed": True},
        ]
    )
    assert await load_custom(pool) == {1: {"setup": False, "dj add": True}, 2: {"setup": True}}
    assert "FROM admin_rights" in pool.fetch.await_args.args[0]


@pytest.mark.asyncio
async def test_save_custom_replaces_for_an_existing_admin() -> None:
    from bot.db.admin_rights import save_custom

    conn = _make_conn({"?column?": 1})
    pool = _make_pool(conn)
    assert await save_custom(pool, 7, {"setup": False}) is True
    conn.transaction.assert_called_once()
    assert "FROM web_admins" in conn.fetchrow.await_args.args[0]
    assert "FOR SHARE" in conn.fetchrow.await_args.args[0]
    sql = [c.args[0] for c in conn.execute.await_args_list]
    assert sql[0] == "DELETE FROM admin_rights WHERE discord_user_id = $1"
    assert "INSERT INTO admin_rights" in sql[1]
    assert conn.execute.await_args_list[1].args[1:] == (7, ["setup"], [False])


@pytest.mark.asyncio
async def test_save_custom_writes_nothing_for_a_removed_admin() -> None:
    from bot.db.admin_rights import save_custom

    conn = _make_conn(None)
    pool = _make_pool(conn)
    assert await save_custom(pool, 7, {"setup": False}) is False
    conn.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_clear_custom() -> None:
    from bot.db.admin_rights import clear_custom

    pool = MagicMock()
    pool.execute = AsyncMock()
    await clear_custom(pool, 7)
    sql, user_id = pool.execute.await_args.args
    assert sql == "DELETE FROM admin_rights WHERE discord_user_id = $1" and user_id == 7
