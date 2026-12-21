"""DJ applications: one active (open or declined) row per member and guild."""
import datetime
import json
from dataclasses import dataclass, field

import asyncpg

OPEN = "open"
APPROVED = "approved"
DECLINED = "declined"
CLOSED = "closed"  # cleared decline, left the server, already a DJ, or role handed out by hand


@dataclass(frozen=True)
class Application:
    id: int
    guild_id: int
    user_id: int
    status: str  # open, approved, declined or closed
    review_channel_id: int | None
    review_message_id: int | None
    decided_by: int | None
    created_at: datetime.datetime
    answers: dict[str, str] = field(default_factory=dict)  # question key -> text


_COLS = (
    "id, guild_id, user_id, status, review_channel_id, review_message_id, decided_by, "
    "created_at, answers"
)


def _app(row: asyncpg.Record) -> Application:
    return Application(
        id=row["id"],
        guild_id=row["guild_id"],
        user_id=row["user_id"],
        status=row["status"],
        review_channel_id=row["review_channel_id"],
        review_message_id=row["review_message_id"],
        decided_by=row["decided_by"],
        created_at=row["created_at"],
        answers=json.loads(row["answers"]),
    )


async def _one(db: asyncpg.Pool, where: str, *args: object) -> Application | None:
    row = await db.fetchrow(f"SELECT {_COLS} FROM dj_applications WHERE {where}", *args)
    return None if row is None else _app(row)


async def open_application(
    db: asyncpg.Pool, guild_id: int, user_id: int, answers: dict[str, str] | None = None
) -> tuple[Application, bool]:
    """Open an application; (existing open or declined row, False) when there is one."""
    row = await db.fetchrow(
        "INSERT INTO dj_applications (guild_id, user_id, status, answers) "
        "VALUES ($1, $2, 'open', $3::jsonb) "
        f"ON CONFLICT DO NOTHING RETURNING {_COLS}",
        guild_id,
        user_id,
        json.dumps(answers or {}),
    )
    if row is not None:
        return _app(row), True
    existing = await active_for(db, guild_id, user_id)
    if existing is None:  # cleared between the insert and the select: try once more
        return await open_application(db, guild_id, user_id, answers)
    return existing, False


async def get(db: asyncpg.Pool, application_id: int) -> Application | None:
    return await _one(db, "id = $1", application_id)


async def by_message(db: asyncpg.Pool, message_id: int) -> Application | None:
    return await _one(db, "review_message_id = $1 ORDER BY id DESC LIMIT 1", message_id)


async def active_for(db: asyncpg.Pool, guild_id: int, user_id: int) -> Application | None:
    """The open or declined application of a member."""
    return await _one(
        db,
        "guild_id = $1 AND user_id = $2 AND status IN ('open', 'declined')",
        guild_id,
        user_id,
    )


async def set_review_message(
    db: asyncpg.Pool, application_id: int, channel_id: int, message_id: int
) -> None:
    await db.execute(
        "UPDATE dj_applications SET review_channel_id = $2, review_message_id = $3, "
        "updated_at = now() WHERE id = $1",
        application_id,
        channel_id,
        message_id,
    )


async def decide(db: asyncpg.Pool, application_id: int, status: str, admin_id: int) -> bool:
    """Approve or decline an open application; False when it was no longer open."""
    if status not in (APPROVED, DECLINED):
        raise ValueError(f"Unknown decision: {status!r}")
    result = await db.execute(
        "UPDATE dj_applications SET status = $2, decided_by = $3, updated_at = now() "
        "WHERE id = $1 AND status = 'open'",
        application_id,
        status,
        admin_id,
    )
    return result == "UPDATE 1"


async def close(db: asyncpg.Pool, application_id: int, from_status: str) -> bool:
    """Close an application that is still in from_status (open or declined)."""
    if from_status not in (OPEN, DECLINED):
        raise ValueError(f"Cannot close from {from_status!r}")
    result = await db.execute(
        "UPDATE dj_applications SET status = 'closed', updated_at = now() "
        "WHERE id = $1 AND status = $2",
        application_id,
        from_status,
    )
    return result == "UPDATE 1"


async def _list(db: asyncpg.Pool, guild_id: int, status: str) -> list[Application]:
    rows = await db.fetch(
        f"SELECT {_COLS} FROM dj_applications WHERE guild_id = $1 AND status = $2 ORDER BY id",
        guild_id,
        status,
    )
    return [_app(r) for r in rows]


async def list_declined(db: asyncpg.Pool, guild_id: int) -> list[Application]:
    return await _list(db, guild_id, DECLINED)


async def list_open(db: asyncpg.Pool, guild_id: int) -> list[Application]:
    return await _list(db, guild_id, OPEN)


async def count_open(db: asyncpg.Pool, guild_id: int) -> int:
    return int(
        await db.fetchval(
            "SELECT count(*) FROM dj_applications WHERE guild_id = $1 AND status = 'open'",
            guild_id,
        )
    )
