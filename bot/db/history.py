"""Admin history: a log of the changes admins and the owner made."""
import datetime
from dataclasses import dataclass

import asyncpg


@dataclass(frozen=True)
class Entry:
    id: int
    at: datetime.datetime
    actor_kind: str  # admin or owner
    actor_id: int | None
    actor_name: str
    area: str
    action: str
    summary: str
    old_value: str | None
    new_value: str | None
    count: int | None


_COLS = (
    "id, at, actor_kind, actor_id, actor_name, area, action, summary, old_value, new_value, count"
)


def _entry(row: asyncpg.Record) -> Entry:
    return Entry(
        id=row["id"],
        at=row["at"],
        actor_kind=row["actor_kind"],
        actor_id=row["actor_id"],
        actor_name=row["actor_name"],
        area=row["area"],
        action=row["action"],
        summary=row["summary"],
        old_value=row["old_value"],
        new_value=row["new_value"],
        count=row["count"],
    )


async def insert(
    db: asyncpg.Pool,
    *,
    guild_id: int,
    actor_kind: str,
    actor_id: int | None,
    actor_name: str,
    area: str,
    action: str,
    summary: str,
    old_value: str | None,
    new_value: str | None,
    count: int | None,
) -> int:
    return await db.fetchval(
        "INSERT INTO admin_history (guild_id, actor_kind, actor_id, actor_name, area, action, "
        "summary, old_value, new_value, count) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) RETURNING id",
        guild_id,
        actor_kind,
        actor_id,
        actor_name,
        area,
        action,
        summary,
        old_value,
        new_value,
        count,
    )


async def list_page(
    db: asyncpg.Pool, guild_id: int, before_id: int | None, limit: int = 25
) -> list[Entry]:
    """Newest first; with before_id only entries older than that id."""
    limit = max(1, min(100, limit))
    rows = await db.fetch(
        f"SELECT {_COLS} FROM admin_history "
        "WHERE guild_id = $1 AND ($2::bigint IS NULL OR id < $2) "
        "ORDER BY id DESC LIMIT $3",
        guild_id,
        before_id,
        limit,
    )
    return [_entry(r) for r in rows]


async def delete_older_than(db: asyncpg.Pool, cutoff: datetime.datetime) -> int:
    tag = await db.execute("DELETE FROM admin_history WHERE at < $1", cutoff)
    return int(tag.rsplit(" ", 1)[-1])


async def count(db: asyncpg.Pool, guild_id: int) -> int:
    return await db.fetchval("SELECT count(*) FROM admin_history WHERE guild_id = $1", guild_id)


async def latest(db: asyncpg.Pool, guild_id: int) -> Entry | None:
    row = await db.fetchrow(
        f"SELECT {_COLS} FROM admin_history WHERE guild_id = $1 ORDER BY id DESC LIMIT 1",
        guild_id,
    )
    return None if row is None else _entry(row)
