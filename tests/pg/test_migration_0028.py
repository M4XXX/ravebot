"""Migration 0028 against real Postgres: discord_name, its unique index, up and down."""
import asyncpg
import pytest

from bot.db.djs import get_dj_row, insert_dj
from tests.pg import URL, run_alembic

_DJ = dict(
    dj_name="Nova", vrchat_name=None, logo_url=None,
    stream_url_primary="https://twitch.tv/n", stream_url_backup=None, active_booking=False,
)


async def _columns(conn) -> set[str]:
    rows = await conn.fetch(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'djs'"
    )
    return {r["column_name"] for r in rows}


async def test_0028_name_is_stored_and_unique_ignoring_case(pool) -> None:
    await insert_dj(pool, discord_user_id=-1, discord_name="luna_dj", **_DJ)
    row = await get_dj_row(pool, -1)
    assert row is not None and row["discord_name"] == "luna_dj"
    with pytest.raises(asyncpg.UniqueViolationError) as exc:
        await insert_dj(pool, discord_user_id=-2, discord_name="LUNA_DJ", **{**_DJ, "dj_name": "B"})
    assert exc.value.constraint_name == "ux_djs_discord_name"
    # Many DJs without a name are fine.
    await insert_dj(pool, discord_user_id=-3, **{**_DJ, "dj_name": "C"})
    await insert_dj(pool, discord_user_id=-4, **{**_DJ, "dj_name": "D"})


async def test_0028_downgrade_drops_the_column(pool) -> None:
    await pool.close()
    try:
        run_alembic("downgrade", "0027")
        conn = await asyncpg.connect(URL)
        try:
            assert "discord_name" not in await _columns(conn)
            assert await conn.fetchval("SELECT to_regclass('ux_djs_discord_name')") is None
        finally:
            await conn.close()
    finally:
        run_alembic("upgrade", "head")
    conn = await asyncpg.connect(URL)
    try:
        assert "discord_name" in await _columns(conn)
    finally:
        await conn.close()
