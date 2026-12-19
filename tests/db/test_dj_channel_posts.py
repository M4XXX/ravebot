"""Tests for bot/db/dj_channel_posts.py (SQL against a real database: tests/pg)."""
from unittest.mock import AsyncMock, MagicMock

from bot.db.dj_channel_posts import LineupPost, add_post, forget_posts, list_posts, set_snapshot


async def test_list_posts_maps_rows() -> None:
    pool = MagicMock()
    pool.fetch = AsyncMock(return_value=[
        {"channel_id": 5, "event_id": "ev-1", "message_id": 99, "snapshot": "s"}
    ])
    assert await list_posts(pool, 5) == [LineupPost(5, "ev-1", 99, "s")]
    assert "ORDER BY message_id DESC" in pool.fetch.await_args.args[0]


async def test_writes_pass_their_values() -> None:
    pool = MagicMock()
    pool.execute = AsyncMock()
    await add_post(pool, 5, "ev-1", 99, "s")
    await set_snapshot(pool, 99, "t")
    await forget_posts(pool, {99})
    assert [c.args[1:] for c in pool.execute.await_args_list] == [
        (5, "ev-1", 99, "s"), (99, "t"), ([99],)
    ]
