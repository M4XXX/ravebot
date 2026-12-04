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


# --- presets ---------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_presets_orders_by_name_and_is_scoped() -> None:
    pool = MagicMock()
    pool.fetch = AsyncMock(
        return_value=[{"id": 2, "guild_id": 5, "name": "Alpha", "template": "{}"}]
    )
    presets = await posters.list_presets(pool, 5)
    sql, *args = pool.fetch.await_args.args
    assert "FROM poster_presets WHERE guild_id = $1" in sql
    assert "ORDER BY lower(name), id" in sql and args == [5]
    assert presets == [posters.PosterPreset(2, 5, "Alpha", "{}")]


@pytest.mark.asyncio
async def test_create_preset_returns_the_id() -> None:
    pool = MagicMock()
    pool.fetchval = AsyncMock(return_value=9)
    assert await posters.create_preset(pool, 5, "Mine", "{}") == 9
    sql, *args = pool.fetchval.await_args.args
    assert "INSERT INTO poster_presets (guild_id, name, template)" in sql
    assert "RETURNING id" in sql and args == [5, "Mine", "{}"]


@pytest.mark.asyncio
async def test_update_preset_is_scoped_and_reports_a_hit() -> None:
    pool = MagicMock()
    pool.execute = AsyncMock(return_value="UPDATE 1")
    assert await posters.update_preset(pool, 5, 9, "{}") is True
    sql, *args = pool.execute.await_args.args
    assert "UPDATE poster_presets SET template = $3, updated_at = now()" in sql
    assert "WHERE guild_id = $1 AND id = $2" in sql and args == [5, 9, "{}"]
    pool.execute = AsyncMock(return_value="UPDATE 0")
    assert await posters.update_preset(pool, 5, 9, "{}") is False


@pytest.mark.asyncio
async def test_delete_preset_is_scoped_and_reports_a_hit() -> None:
    pool = MagicMock()
    pool.execute = AsyncMock(return_value="DELETE 1")
    assert await posters.delete_preset(pool, 5, 9) is True
    sql, *args = pool.execute.await_args.args
    assert "DELETE FROM poster_presets WHERE guild_id = $1 AND id = $2" in sql
    assert args == [5, 9]
    pool.execute = AsyncMock(return_value="DELETE 0")
    assert await posters.delete_preset(pool, 5, 9) is False


@pytest.mark.asyncio
async def test_get_template_preset_defaults_to_empty() -> None:
    pool = MagicMock()
    pool.fetchrow = AsyncMock(return_value=None)
    assert await posters.get_template_preset(pool, 5) == ("", "")
    sql, *args = pool.fetchrow.await_args.args
    assert "SELECT preset_ref, preset_name FROM poster_templates WHERE guild_id = $1" in sql
    assert args == [5]
    pool.fetchrow = AsyncMock(return_value={"preset_ref": "custom:3", "preset_name": "Mine"})
    assert await posters.get_template_preset(pool, 5) == ("custom:3", "Mine")


@pytest.mark.asyncio
async def test_save_template_passes_the_preset_ref_and_name() -> None:
    pool = MagicMock()
    pool.execute = AsyncMock()
    await posters.save_template(pool, 5, "{}", "builtin:standard", "Standard")
    sql, *args = pool.execute.await_args.args
    assert "preset_ref" in sql and "preset_name" in sql
    assert "preset_ref = EXCLUDED.preset_ref" in sql
    assert "preset_name = EXCLUDED.preset_name" in sql
    assert args == [5, "{}", "builtin:standard", "Standard"]
    await posters.save_template(pool, 5, "{}")
    assert pool.execute.await_args.args[2:] == ("{}", "", "")


def test_poster_presets_are_not_mirrored() -> None:
    from bot.sync.botdata import BOTDATA_TABLES

    assert "poster_presets" not in BOTDATA_TABLES
