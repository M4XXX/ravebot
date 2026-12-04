"""Real-SQL checks of convert_guest and the guest name lookups (bot/db/djs.py)."""
import asyncio
import datetime

from bot.db import djs
from bot.db.bookings import acquire_slot_lock
from bot.db.events import EventDraft, insert_event
from bot.timezone import local_today

REAL = 111111111111111111
OTHER = 222222222222222222


async def _dj(pool, user_id: int, name: str, discord_name: str | None = None) -> None:
    await djs.insert_dj(
        pool, discord_user_id=user_id, dj_name=name, vrchat_name=None, logo_url=None,
        stream_url_primary="https://twitch.tv/x", stream_url_backup=None,
        active_booking=user_id > 0, discord_name=discord_name,
    )


async def _event(pool, uid: str) -> None:
    await insert_event(
        pool,
        EventDraft(
            event_id=uid.upper(), date=local_today() + datetime.timedelta(days=3),
            start=datetime.time(20, 0), slot_minutes=60, slot_count=4,
        ),
        uid=uid,
    )


async def _guest_with_bookings(pool) -> int:
    guest = await djs.next_guest_id(pool)
    await _dj(pool, guest, "Luna", "luna_dj")
    await _event(pool, "e1")
    await _event(pool, "e2")
    assert await acquire_slot_lock(pool, "e1", 0, guest)
    assert await acquire_slot_lock(pool, "e2", 2, guest)
    return guest


async def test_find_guest_by_name_ignores_case_and_real_djs(pool) -> None:
    guest = await _guest_with_bookings(pool)
    await _dj(pool, REAL, "Nova")
    found = await djs.find_guest_by_discord_name(pool, "Luna_DJ")
    assert found is not None and found["discord_user_id"] == guest
    assert found["dj_name"] == "Luna" and found["discord_name"] == "luna_dj"
    assert await djs.find_guest_by_discord_name(pool, "nobody") is None
    named = await djs.list_named_guests(pool)
    assert [g["discord_user_id"] for g in named] == [guest]


async def test_convert_moves_the_row_and_its_bookings(pool) -> None:
    guest = await _guest_with_bookings(pool)
    assert await djs.convert_guest(pool, guest, REAL) is True
    assert await djs.get_dj_row(pool, guest) is None
    row = await djs.get_dj_row(pool, REAL)
    assert row["dj_name"] == "Luna" and row["active_booking"] is True
    assert row["discord_name"] is None
    held = await pool.fetch(
        "SELECT event_id, slot_index FROM slot_locks WHERE discord_user_id = $1"
        " ORDER BY event_id", REAL,
    )
    assert [(r["event_id"], r["slot_index"]) for r in held] == [("e1", 0), ("e2", 2)]
    assert await pool.fetchval(
        "SELECT count(*) FROM slot_locks WHERE discord_user_id = $1", guest
    ) == 0
    # Idempotent: the guest is gone, a second call changes nothing
    assert await djs.convert_guest(pool, guest, REAL) is False
    assert (await djs.get_dj_row(pool, REAL))["dj_name"] == "Luna"


async def test_convert_refused_when_the_real_id_is_already_a_dj(pool) -> None:
    guest = await _guest_with_bookings(pool)
    await _dj(pool, REAL, "Nova")
    assert await djs.convert_guest(pool, guest, REAL) is False
    row = await djs.get_dj_row(pool, guest)
    assert row["dj_name"] == "Luna" and row["discord_name"] == "luna_dj"
    assert (await djs.get_dj_row(pool, REAL))["dj_name"] == "Nova"
    assert await pool.fetchval(
        "SELECT count(*) FROM slot_locks WHERE discord_user_id = $1", guest
    ) == 2


async def test_convert_rejects_ids_of_the_wrong_kind(pool) -> None:
    guest = await _guest_with_bookings(pool)
    await _dj(pool, OTHER, "Other")
    assert await djs.convert_guest(pool, OTHER, REAL) is False  # not a guest
    assert await djs.convert_guest(pool, guest, -99) is False  # not a Discord id
    assert await djs.get_dj_row(pool, guest) is not None


async def test_convert_moves_reminder_and_invite_history(pool) -> None:
    guest = await _guest_with_bookings(pool)
    await pool.execute(
        "INSERT INTO reminders_sent (event_id, discord_user_id, slot_index) VALUES ('e1', $1, 0)",
        guest,
    )
    await pool.execute("INSERT INTO outreach_sequences (event_id) VALUES ('e1')")
    await pool.execute(
        "INSERT INTO outreach_contacts (event_id, discord_user_id) VALUES ('e1', $1)", guest
    )
    assert await djs.convert_guest(pool, guest, REAL) is True
    for table in ("reminders_sent", "outreach_contacts"):
        assert await pool.fetchval(
            f"SELECT count(*) FROM {table} WHERE discord_user_id = $1", REAL  # noqa: S608
        ) == 1
        assert await pool.fetchval(
            f"SELECT count(*) FROM {table} WHERE discord_user_id = $1", guest  # noqa: S608
        ) == 0


async def test_concurrent_conversions_link_once(pool) -> None:
    guest = await _guest_with_bookings(pool)
    results = await asyncio.gather(
        djs.convert_guest(pool, guest, REAL),
        djs.convert_guest(pool, guest, REAL),
        djs.convert_guest(pool, guest, OTHER),
    )
    assert sorted(results) == [False, False, True]
    rows = await pool.fetch("SELECT discord_user_id FROM djs")
    assert len(rows) == 1 and rows[0]["discord_user_id"] in (REAL, OTHER)
    holder = rows[0]["discord_user_id"]
    assert await pool.fetchval(
        "SELECT count(*) FROM slot_locks WHERE discord_user_id = $1", holder
    ) == 2
