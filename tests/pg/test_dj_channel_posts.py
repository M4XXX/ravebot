"""DJ channel lineup posts and migration 0034 against real Postgres."""
import asyncpg

from bot.db.dj_channel_posts import LineupPost, add_post, forget_posts, list_posts, set_snapshot
from tests.pg import URL, run_alembic


async def test_posts_round_trip(pool) -> None:
    await add_post(pool, 5, "a", 10, "s1")
    await add_post(pool, 5, "b", 20, "s2")
    await add_post(pool, 6, "a", 30, "s3")
    await set_snapshot(pool, 10, "new")
    assert await list_posts(pool, 5) == [
        LineupPost(5, "b", 20, "s2"), LineupPost(5, "a", 10, "new")
    ]
    await forget_posts(pool, [20, 99])
    assert await list_posts(pool, 5) == [LineupPost(5, "a", 10, "new")]
    assert len(await list_posts(pool, 6)) == 1


async def test_migration_0034_keeps_the_last_post_per_channel(pool) -> None:
    for channel, message in ((5, 10), (5, 20), (6, 30)):
        await add_post(pool, channel, "a", message, "s")
    run_alembic("downgrade", "0033")
    try:
        conn = await asyncpg.connect(URL)
        rows = await conn.fetch(
            "SELECT channel_id, message_id FROM dj_channel_lineup_posts ORDER BY channel_id"
        )
        await conn.close()
        assert [tuple(r) for r in rows] == [(5, 20), (6, 30)]
    finally:
        run_alembic("upgrade", "head")
    assert await list_posts(pool, 5) == [LineupPost(5, "a", 20, "")]
