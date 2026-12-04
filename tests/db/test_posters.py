"""Tests for bot/db/posters.py (the real-SQL checks are in tests/pg/test_posters_repo.py)."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.db import posters


def _row(**extra):  # noqa: ANN003, ANN202
    return {"id": 3, "guild_id": 5, "kind": "font", "name": "one.ttf", **extra}


@pytest.mark.asyncio
async def test_list_assets_does_not_read_the_data() -> None:
    pool = MagicMock()
    pool.fetch = AsyncMock(return_value=[_row()])
    assets = await posters.list_assets(pool, 5)
    sql, *args = pool.fetch.await_args.args
    assert "SELECT id, guild_id, kind, name FROM poster_assets" in sql
    assert "data" not in sql and args == [5]
    assert assets == [posters.AssetInfo(3, 5, "font", "one.ttf")]


@pytest.mark.asyncio
async def test_load_assets_reads_the_data() -> None:
    pool = MagicMock()
    pool.fetch = AsyncMock(return_value=[_row(data=b"x")])
    assets = await posters.load_assets(pool, 5)
    sql, *args = pool.fetch.await_args.args
    assert "SELECT id, guild_id, kind, name, data FROM poster_assets" in sql
    assert "ORDER BY id" in sql and args == [5]
    assert assets == [posters.Asset(3, 5, "font", "one.ttf", b"x")]


@pytest.mark.asyncio
async def test_get_image_asset_reads_only_logo_qr_or_image_of_the_guild() -> None:
    pool = MagicMock()
    pool.fetchval = AsyncMock(return_value=b"png")
    assert await posters.get_image_asset(pool, 5, 3) == b"png"
    sql, *args = pool.fetchval.await_args.args
    assert "SELECT data FROM poster_assets" in sql
    assert "guild_id = $1 AND id = $2 AND kind IN ('club_logo', 'qr', 'image')" in sql
    assert args == [5, 3]
