"""DJ repository — implemented across Story 2.x.

Handles: FR2, FR6, FR7, FR42 — DJ CRUD.
All queries are ownership-scoped via WHERE discord_user_id = $1.

[Source: architecture.md#Repository Pattern]
[Source: architecture.md#DJ Data Isolation: Ownership-Scoped Queries]
"""
from collections.abc import Callable, Sequence

import asyncpg

from bot.services.dj_validation import clean_text


async def get_dj_by_discord_id(
    pool: asyncpg.Pool,
    discord_user_id: int,
) -> asyncpg.Record | None:
    """Return the djs row for this Discord user, or None if not found.

    Ownership-scoped: only returns data for the requesting user's ID.
    Used in on_member_update to check for duplicate onboarding triggers.

    [Source: architecture.md#DJ Data Isolation: Ownership-Scoped Queries]
    [Source: epics.md#Story 2.1 AC1, AC4]
    """
    return await pool.fetchrow(
        "SELECT * FROM djs WHERE discord_user_id = $1",
        discord_user_id,
    )


async def insert_dj(
    pool: asyncpg.Pool,
    *,
    discord_user_id: int,
    dj_name: str,
    vrchat_name: str | None,
    logo_url: str | None,
    stream_url_primary: str | None,
    stream_url_backup: str | None,
    logo_image: bytes | None = None,
    active_booking: bool = True,
    discord_name: str | None = None,
) -> None:
    """Insert a new DJ profile row with onboarding completed.

    Sets active_booking=true, onboarding_complete=true, onboarding_step=0.
    Called when the DJ confirms the onboarding conversation.
    Role assignment and Notion sync deferred to Story 2.3.

    Ownership-scoped: discord_user_id is the PK — insert is safe.

    [Source: architecture.md#Repository Pattern]
    [Source: epics.md#Story 2.2 AC2]
    [Source: architecture.md#DJ Data Isolation: Ownership-Scoped Queries]
    """
    await pool.execute(
        """
        INSERT INTO djs (
            discord_user_id, dj_name, vrchat_name, logo_url,
            stream_url_primary, stream_url_backup,
            logo_image, logo_synced,
            active_booking, discord_name, onboarding_complete, onboarding_step
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, true, 0)
        """,
        discord_user_id,
        dj_name,
        vrchat_name,
        logo_url,
        stream_url_primary,
        stream_url_backup,
        logo_image,
        logo_image is None,
        active_booking,
        discord_name,
    )


async def get_active_booking_djs(pool: asyncpg.Pool) -> list[dict]:
    """Return all DJs with active_booking=true, sorted by last_contacted_at ASC NULLS FIRST.

    NULLS FIRST gives highest priority to DJs never previously contacted.
    Used by OutreachService.contact_next_dj() for fair cross-sequence DJ selection.

    [Source: epics.md#Story 5.2 AC1 — 'prioritising those not recently contacted
    across all sequences']
    """
    rows = await pool.fetch(
        """
        SELECT discord_user_id, dj_name, last_contacted_at
        FROM djs
        WHERE active_booking = true AND discord_user_id > 0
        ORDER BY last_contacted_at ASC NULLS FIRST
        """,
    )
    return [dict(row) for row in rows]


async def update_last_contacted_at(pool: asyncpg.Pool, discord_user_id: int) -> None:
    """Record when a DJ was last contacted (globally, across all sequences).

    Called after a successful outreach DM send. Used for cross-sequence DJ
    prioritisation in get_active_booking_djs() ordering.

    [Source: epics.md#Story 5.2 AC1]
    """
    await pool.execute(
        "UPDATE djs SET last_contacted_at = NOW() WHERE discord_user_id = $1",
        discord_user_id,
    )


async def get_all_djs(pool: asyncpg.Pool) -> list[dict]:
    """Return all registered DJ rows ordered alphabetically by dj_name.

    Used by AdminCog /list all djs to show the full DJ pool with active status.
    Returns empty list if no DJs are registered.

    [Source: epics.md#Story 6.5 AC3, AC4 — FR39]
    [Source: architecture.md#Repository Pattern]
    """
    rows = await pool.fetch(
        "SELECT discord_user_id, dj_name, active_booking FROM djs ORDER BY dj_name ASC"
    )
    return [dict(row) for row in rows]


async def update_active_booking(
    pool: asyncpg.Pool,
    *,
    discord_user_id: int,
    active_booking: bool,
) -> bool:
    """Set active_booking status for a DJ. Returns True if the row was found and updated.

    Returns False if no DJ row exists (DJ never completed onboarding).
    Called by FallbackMenuView go_active and go_inactive handlers (Story 2.4).

    Ownership-scoped: WHERE discord_user_id = $2.
    [Source: architecture.md#DJ Data Isolation: Ownership-Scoped Queries]
    [Source: epics.md#Story 2.4 AC3, AC4]
    """
    result = await pool.execute(
        "UPDATE djs SET active_booking = $1 WHERE discord_user_id = $2",
        active_booking,
        discord_user_id,
    )
    return result == "UPDATE 1"


_UPDATABLE_FIELDS = frozenset(
    {
        "dj_name",
        "vrchat_name",
        "stream_url_primary",
        "stream_url_backup",
        "logo_image",
        "logo_url",
        "logo_synced",
        "discord_name",
    }
)


def _update_sql(user_id: int, fields: dict[str, object]) -> tuple[str, list[object]]:
    unknown = set(fields) - _UPDATABLE_FIELDS
    if unknown:
        raise ValueError(f"Unknown dj fields: {sorted(unknown)}")
    assignments: list[str] = []
    params: list[object] = []
    for name, value in fields.items():
        params.append(value)
        assignments.append(f"{name} = ${len(params)}")
    if "logo_image" in fields:
        if "logo_url" not in fields:
            assignments.append("logo_url = NULL")
        if "logo_synced" not in fields:
            assignments.append("logo_synced = false")
    params.append(user_id)
    sql = f"UPDATE djs SET {', '.join(assignments)} WHERE discord_user_id = ${len(params)}"
    return sql, params


async def update_dj_fields(pool: asyncpg.Pool, user_id: int, **fields: object) -> bool:
    """Update allowlisted djs columns. Returns True if the row was updated.

    Changing logo_image also clears logo_url and marks the logo unsynced unless
    the caller passes logo_synced explicitly. Unknown keys raise ValueError.
    """
    sql, params = _update_sql(user_id, fields)  # unknown keys raise
    if not fields:
        return False
    result = await pool.execute(sql, *params)
    return result == "UPDATE 1"


class DjChanged(Exception):
    """update_dj_fields_if: the DJ row failed the caller's check; nothing was written."""


async def update_dj_fields_if(
    pool: asyncpg.Pool, user_id: int, check: Callable[[dict], bool], **fields: object
) -> bool:
    """update_dj_fields, but only when ``check`` passes for the current row.

    In one transaction the row is locked (FOR UPDATE) and read with the columns of
    get_dj_match_row, ``check`` gets it, and the update follows only when it returns
    True; otherwise DjChanged is raised. A write by anyone else cannot land between
    the check and the update. False when there is no such DJ.
    """
    sql, params = _update_sql(user_id, fields)  # unknown keys raise
    if not fields:
        return False
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            f"SELECT {_MATCH_COLUMNS} FROM djs WHERE discord_user_id = $1"  # noqa: S608
            " FOR UPDATE",
            user_id,
        )
        if row is None:
            return False
        if not check(dict(row)):
            raise DjChanged
        result = await conn.execute(sql, *params)
    return result == "UPDATE 1"


async def dj_name_exists(
    pool: asyncpg.Pool, name: str, exclude_user_id: int | None = None
) -> bool:
    """True if another DJ uses this name (trimmed, whitespace collapsed, case-insensitive)."""
    found = await pool.fetchval(
        r"""
        SELECT 1 FROM djs
        WHERE lower(regexp_replace(btrim(dj_name), '\s+', ' ', 'g')) = $1
          AND ($2::bigint IS NULL OR discord_user_id <> $2)
        LIMIT 1
        """,
        # str.lower() matches SQL lower(); casefold() would turn "ß" into "ss".
        clean_text(name).lower(),
        exclude_user_id,
    )
    return found is not None


async def get_logo_image(pool: asyncpg.Pool, user_id: int) -> bytes | None:
    return await pool.fetchval(
        "SELECT logo_image FROM djs WHERE discord_user_id = $1", user_id
    )


async def list_unsynced_logo_user_ids(pool: asyncpg.Pool) -> list[int]:
    rows = await pool.fetch(
        "SELECT discord_user_id FROM djs WHERE logo_synced = false"
    )
    return [row["discord_user_id"] for row in rows]


async def next_guest_id(pool: asyncpg.Pool) -> int:
    """A fresh id for a guest DJ without a Discord account: -1, -2, ...

    Discord ids are positive, so a negative id never collides with a real user. The
    sequence (migration 0016) never hands out a number twice, also after a delete.
    """
    return await pool.fetchval("SELECT nextval('guest_dj_id_seq')")


async def get_all_dj_rows(pool: asyncpg.Pool) -> list[dict]:
    """All DJs with the fields the admin page and the admin commands show."""
    rows = await pool.fetch(
        """
        SELECT discord_user_id, dj_name, vrchat_name, stream_url_primary,
               stream_url_backup, active_booking, (logo_image IS NOT NULL) AS has_logo,
               discord_name
        FROM djs ORDER BY lower(dj_name) ASC, discord_user_id ASC
        """
    )
    return [dict(row) for row in rows]


async def get_dj_row(pool: asyncpg.Pool, user_id: int) -> dict | None:
    """One DJ with the same fields as get_all_dj_rows, or None."""
    row = await pool.fetchrow(
        """
        SELECT discord_user_id, dj_name, vrchat_name, stream_url_primary,
               stream_url_backup, active_booking, (logo_image IS NOT NULL) AS has_logo,
               discord_name
        FROM djs WHERE discord_user_id = $1
        """,
        user_id,
    )
    return dict(row) if row is not None else None


_MATCH_COLUMNS = """
    discord_user_id, dj_name, vrchat_name, stream_url_primary, stream_url_backup,
    discord_name, (logo_image IS NOT NULL) AS has_logo, md5(logo_image) AS logo_hash
"""


async def get_dj_match_rows(pool: asyncpg.Pool) -> list[dict]:
    """Every DJ's profile fields and the md5 hex of the logo (None without one), for the
    DJ import's collision check. Ordered like get_all_dj_rows."""
    rows = await pool.fetch(
        f"SELECT {_MATCH_COLUMNS} FROM djs"  # noqa: S608
        " ORDER BY lower(dj_name) ASC, discord_user_id ASC"
    )
    return [dict(row) for row in rows]


async def get_dj_match_row(pool: asyncpg.Pool, user_id: int) -> dict | None:
    """One DJ with the fields of get_dj_match_rows, or None."""
    row = await pool.fetchrow(
        f"SELECT {_MATCH_COLUMNS} FROM djs WHERE discord_user_id = $1",  # noqa: S608
        user_id,
    )
    return dict(row) if row is not None else None


async def delete_dj(pool: asyncpg.Pool, user_id: int) -> bool:
    """Delete the DJ and what the bot keeps about them, in one transaction.

    Remaining slot locks (past events) are freed, reminder and invite history and an
    open DM conversation are removed. True if the DJ row was deleted.
    """
    async with pool.acquire() as conn, conn.transaction():
        # Lock the DJ's slot rows in a fixed order first: edit_event locks an event's
        # rows ORDER BY slot_index, so an unordered UPDATE could deadlock with it.
        await conn.execute(
            "SELECT 1 FROM slot_locks WHERE discord_user_id = $1"
            " ORDER BY event_id, slot_index FOR UPDATE",
            user_id,
        )
        await conn.execute(
            "UPDATE slot_locks SET discord_user_id = NULL, booked_at = NULL"
            " WHERE discord_user_id = $1",
            user_id,
        )
        for table in ("reminders_sent", "outreach_contacts", "dj_conversations"):
            await conn.execute(f"DELETE FROM {table} WHERE discord_user_id = $1", user_id)  # noqa: S608
        result = await conn.execute("DELETE FROM djs WHERE discord_user_id = $1", user_id)
    return result == "DELETE 1"


async def find_guest_by_discord_name(pool: asyncpg.Pool, name: str) -> dict | None:
    """The guest DJ that stores this Discord user name (case ignored), or None."""
    row = await pool.fetchrow(
        "SELECT discord_user_id, dj_name, discord_name FROM djs"
        " WHERE discord_user_id < 0 AND lower(discord_name) = lower($1)",
        name,
    )
    return dict(row) if row is not None else None


async def list_named_guests(pool: asyncpg.Pool) -> list[dict]:
    """Guest DJs waiting to be linked: those with a stored Discord user name."""
    rows = await pool.fetch(
        "SELECT discord_user_id, dj_name, discord_name FROM djs"
        " WHERE discord_user_id < 0 AND discord_name IS NOT NULL"
        " ORDER BY discord_user_id DESC"
    )
    return [dict(row) for row in rows]


# Tables that hold a DJ's id and move with a linked guest. No foreign keys point at
# djs, so this list is kept by hand. dj_conversations, dm_menus, log_replies and
# web_admins are keyed by a Discord account a guest does not have, so they never hold
# a guest id.
_GUEST_HISTORY_TABLES = {
    "reminders_sent": "event_id = g.event_id AND slot_index = g.slot_index",
    "outreach_contacts": "event_id = g.event_id",
}


async def convert_guest(pool: asyncpg.Pool, guest_id: int, real_id: int) -> bool:
    """Give the guest DJ ``guest_id`` the Discord id ``real_id``, in one transaction.

    The row keeps everything but the stored Discord user name (cleared) and becomes a
    normal, active DJ. Bookings (slot_locks) and the reminder and invite history move
    along. False and nothing changed when the guest is gone (already linked), or when
    ``real_id`` is already a DJ.
    """
    if guest_id >= 0 or real_id <= 0:
        return False
    try:
        async with pool.acquire() as conn, conn.transaction():
            # Slot rows first, in a fixed order, as delete_dj and edit_event do.
            await conn.execute(
                "SELECT 1 FROM slot_locks WHERE discord_user_id = $1"
                " ORDER BY event_id, slot_index FOR UPDATE",
                guest_id,
            )
            # A concurrent conversion waits here and then finds the guest gone.
            found = await conn.fetchval(
                "SELECT 1 FROM djs WHERE discord_user_id = $1 FOR UPDATE", guest_id
            )
            if found is None:
                return False
            if await conn.fetchval("SELECT 1 FROM djs WHERE discord_user_id = $1", real_id):
                return False
            await conn.execute(
                "UPDATE djs SET discord_user_id = $2, discord_name = NULL,"
                " active_booking = true WHERE discord_user_id = $1",
                guest_id,
                real_id,
            )
            await conn.execute(
                "UPDATE slot_locks SET discord_user_id = $2 WHERE discord_user_id = $1",
                guest_id,
                real_id,
            )
            for table, same in _GUEST_HISTORY_TABLES.items():
                await conn.execute(
                    f"UPDATE {table} AS g SET discord_user_id = $2"  # noqa: S608
                    f" WHERE g.discord_user_id = $1 AND NOT EXISTS ("
                    f"SELECT 1 FROM {table} WHERE discord_user_id = $2 AND {same})",
                    guest_id,
                    real_id,
                )
                await conn.execute(
                    f"DELETE FROM {table} WHERE discord_user_id = $1",  # noqa: S608
                    guest_id,
                )
    except asyncpg.UniqueViolationError:
        # real_id became a DJ between the check and the update (a concurrent add)
        return False
    return True


async def mark_logo_synced_if_unchanged(
    pool: asyncpg.Pool, user_id: int, image: bytes | None
) -> None:
    """Set logo_synced = true unless the logo changed since `image` was read.

    A logo saved during a running sync stays unsynced and is uploaded on the next one.
    """
    await pool.execute(
        "UPDATE djs SET logo_synced = true"
        " WHERE discord_user_id = $1 AND logo_image IS NOT DISTINCT FROM $2",
        user_id,
        image,
    )


async def get_dj_details(pool: asyncpg.Pool, user_ids: Sequence[int]) -> dict[int, dict]:
    """Lineup fields for the given DJs in one query, keyed by discord_user_id."""
    if not user_ids:
        return {}
    rows = await pool.fetch(
        """
        SELECT discord_user_id, dj_name, vrchat_name, stream_url_primary,
               stream_url_backup, logo_url, (logo_image IS NOT NULL) AS has_logo
        FROM djs WHERE discord_user_id = ANY($1)
        """,
        list(user_ids),
    )
    return {row["discord_user_id"]: dict(row) for row in rows}
