"""Discord scheduled events repository.

Keyed by the Notion page id of the Events row. Stored in Postgres so a restart
neither duplicates nor loses the link to the Discord event.
"""
from dataclasses import dataclass

import asyncpg

CLAIMED = "claimed"
CREATED = "created"
GONE = "gone"


@dataclass(frozen=True)
class DiscordEventRow:
    event_id: str
    discord_event_id: int | None
    state: str
    digest: str
    poster_id: int | None
    cover_font: str | None = None  # font of the cover; None: no cover, or an old one
    cover_title: str | None = None  # title on the cover; None: no cover, or an old one


async def list_rows(pool: asyncpg.Pool) -> list[DiscordEventRow]:
    rows = await pool.fetch(
        "SELECT event_id, discord_event_id, state, digest, poster_id, cover_font, "
        "cover_title "
        "FROM discord_events"
    )
    return [
        DiscordEventRow(
            r["event_id"], r["discord_event_id"], r["state"], r["digest"], r["poster_id"],
            r["cover_font"], r["cover_title"],
        )
        for r in rows
    ]


async def claim(pool: asyncpg.Pool, event_id: str) -> bool:
    """Reserve the event; True only when this call inserted the row."""
    result = await pool.execute(
        """
        INSERT INTO discord_events (event_id, state)
        VALUES ($1, 'claimed')
        ON CONFLICT (event_id) DO NOTHING
        """,
        event_id,
    )
    return result == "INSERT 0 1"


async def set_created(
    pool: asyncpg.Pool,
    event_id: str,
    discord_event_id: int,
    digest: str,
    poster_id: int | None,
    cover_font: str | None = None,
    cover_title: str | None = None,
) -> None:
    """Record the created (or adopted) Discord event. An upsert, so a row that vanished
    meanwhile (a restore, a manual delete) does not lose the link."""
    await pool.execute(
        """
        INSERT INTO discord_events (event_id, discord_event_id, state, digest, poster_id,
            cover_font, cover_title)
        VALUES ($1, $2, 'created', $3, $4, $5, $6)
        ON CONFLICT (event_id) DO UPDATE SET state = 'created',
            discord_event_id = EXCLUDED.discord_event_id,
            digest = EXCLUDED.digest, poster_id = EXCLUDED.poster_id,
            cover_font = EXCLUDED.cover_font, cover_title = EXCLUDED.cover_title
        """,
        event_id,
        discord_event_id,
        digest,
        poster_id,
        cover_font,
        cover_title,
    )


async def set_edited(
    pool: asyncpg.Pool,
    event_id: str,
    digest: str,
    poster_id: int | None,
    cover_font: str | None = None,
    cover_title: str | None = None,
) -> None:
    await pool.execute(
        "UPDATE discord_events SET digest = $2, poster_id = $3, cover_font = $4, "
        "cover_title = $5 "
        "WHERE event_id = $1",
        event_id,
        digest,
        poster_id,
        cover_font,
        cover_title,
    )


async def set_state(pool: asyncpg.Pool, event_id: str, state: str) -> None:
    await pool.execute(
        "UPDATE discord_events SET state = $2 WHERE event_id = $1", event_id, state
    )


async def delete_row(pool: asyncpg.Pool, event_id: str) -> None:
    await pool.execute("DELETE FROM discord_events WHERE event_id = $1", event_id)
