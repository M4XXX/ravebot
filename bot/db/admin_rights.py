"""admin_rights repository: default rights and the custom right sets of single admins."""
from collections.abc import Mapping

import asyncpg


async def load_defaults(db: asyncpg.Pool) -> dict[str, bool]:
    rows = await db.fetch("SELECT right_key, allowed FROM admin_right_defaults")
    return {row["right_key"]: row["allowed"] for row in rows}


async def save_defaults(db: asyncpg.Pool, values: Mapping[str, bool]) -> None:
    """Replace the whole default set in one transaction."""
    async with db.acquire() as conn, conn.transaction():
        await conn.execute("DELETE FROM admin_right_defaults")
        await conn.execute(
            "INSERT INTO admin_right_defaults (right_key, allowed) "
            "SELECT * FROM unnest($1::text[], $2::boolean[])",
            list(values), list(values.values()),
        )


async def load_announced(db: asyncpg.Pool) -> set[str]:
    rows = await db.fetch("SELECT right_key FROM admin_right_announced")
    return {row["right_key"] for row in rows}


async def mark_announced(db: asyncpg.Pool, keys: list[str]) -> None:
    await db.execute(
        "INSERT INTO admin_right_announced (right_key) "
        "SELECT unnest($1::text[]) ON CONFLICT DO NOTHING",
        keys,
    )


async def load_custom(db: asyncpg.Pool) -> dict[int, dict[str, bool]]:
    rows = await db.fetch("SELECT discord_user_id, right_key, allowed FROM admin_rights")
    result: dict[int, dict[str, bool]] = {}
    for row in rows:
        result.setdefault(row["discord_user_id"], {})[row["right_key"]] = row["allowed"]
    return result


async def save_custom(db: asyncpg.Pool, user_id: int, values: Mapping[str, bool]) -> bool:
    """Replace one admin's custom set in one transaction.

    False, with nothing written, when the admin is no longer in web_admins.
    """
    async with db.acquire() as conn, conn.transaction():
        exists = await conn.fetchrow(
            "SELECT 1 FROM web_admins WHERE discord_user_id = $1 FOR SHARE", user_id
        )
        if exists is None:
            return False
        await conn.execute("DELETE FROM admin_rights WHERE discord_user_id = $1", user_id)
        await conn.execute(
            "INSERT INTO admin_rights (discord_user_id, right_key, allowed) "
            "SELECT $1, k, v FROM unnest($2::text[], $3::boolean[]) AS t(k, v)",
            user_id, list(values), list(values.values()),
        )
        return True


async def clear_custom(db: asyncpg.Pool, user_id: int) -> None:
    await db.execute("DELETE FROM admin_rights WHERE discord_user_id = $1", user_id)
