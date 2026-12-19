"""DJ channel lineup posts: every lineup post the bot made that still exists."""
from collections.abc import Collection
from dataclasses import dataclass

import asyncpg


@dataclass(frozen=True)
class LineupPost:
    channel_id: int
    event_id: str
    message_id: int
    snapshot: str  # the content the message shows; "" = unknown (an older post)


async def list_posts(pool: asyncpg.Pool, channel_id: int) -> list[LineupPost]:
    """The bot's lineup posts in this channel, newest first."""
    rows = await pool.fetch(
        "SELECT channel_id, event_id, message_id, snapshot FROM dj_channel_lineup_posts"
        " WHERE channel_id = $1 ORDER BY message_id DESC",
        channel_id,
    )
    return [
        LineupPost(int(r["channel_id"]), r["event_id"], int(r["message_id"]), r["snapshot"])
        for r in rows
    ]


async def add_post(
    pool: asyncpg.Pool, channel_id: int, event_id: str, message_id: int, snapshot: str
) -> None:
    await pool.execute(
        "INSERT INTO dj_channel_lineup_posts"
        " (channel_id, event_id, message_id, snapshot, updated_at)"
        " VALUES ($1, $2, $3, $4, now())",
        channel_id,
        event_id,
        message_id,
        snapshot,
    )


async def set_snapshot(pool: asyncpg.Pool, message_id: int, snapshot: str) -> None:
    """Store what an edited post shows now."""
    await pool.execute(
        "UPDATE dj_channel_lineup_posts SET snapshot = $2, updated_at = now()"
        " WHERE message_id = $1",
        message_id,
        snapshot,
    )


async def forget_posts(pool: asyncpg.Pool, message_ids: Collection[int]) -> None:
    """Drop the records of messages that no longer exist."""
    await pool.execute(
        "DELETE FROM dj_channel_lineup_posts WHERE message_id = ANY($1::bigint[])",
        list(message_ids),
    )
