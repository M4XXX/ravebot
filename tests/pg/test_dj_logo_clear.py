"""Real-SQL check that clearing a DJ logo through the service leaves the row consistent."""
import datetime
from unittest.mock import AsyncMock, MagicMock, patch

from bot.db import djs
from bot.db.bookings import acquire_slot_lock
from bot.db.events import EventDraft, insert_event
from bot.services import dj_admin as mod
from bot.services.dj_admin import DjAdminService
from bot.timezone import local_today
from tests.conftest import make_real_ctx

MIRA = 333333333333333333


async def test_clear_logo_nulls_the_logo_and_keeps_slot_locks(pool) -> None:
    await djs.insert_dj(
        pool, discord_user_id=MIRA, dj_name="Mira", vrchat_name=None, logo_url=None,
        stream_url_primary="https://twitch.tv/mira", stream_url_backup=None,
        active_booking=True, logo_image=b"\x89PNG-test",
    )
    await insert_event(
        pool,
        EventDraft(
            event_id="E1", date=local_today() + datetime.timedelta(days=3),
            start=datetime.time(20, 0), slot_minutes=60, slot_count=4,
        ),
        uid="e1",
    )
    assert await acquire_slot_lock(pool, "e1", 1, MIRA)
    await pool.execute(
        "UPDATE djs SET logo_synced = true, logo_url = 'https://x.test/l.png'"
        " WHERE discord_user_id = $1", MIRA,
    )
    ctx = make_real_ctx(db=pool)
    ctx.notion_client = MagicMock()
    ctx.log_service = MagicMock(log_dj_list_change=AsyncMock())
    ctx.management_lineup_service = MagicMock()
    service = DjAdminService(ctx, MagicMock())
    with patch.object(mod, "sync_dj", new=AsyncMock(return_value=True)):
        result = await service.edit_dj(admin_name="A", dj_id=MIRA, fields={}, clear_logo=True)
    assert result.ok and ("logo", None, None) in result.changes
    row = await pool.fetchrow(
        "SELECT logo_image, logo_url, logo_synced FROM djs WHERE discord_user_id = $1", MIRA
    )
    assert row["logo_image"] is None and row["logo_url"] is None
    assert row["logo_synced"] is False  # the next sync clears the Notion logo, then marks it
    locks = await pool.fetch(
        "SELECT event_id, slot_index FROM slot_locks WHERE discord_user_id = $1", MIRA
    )
    assert [(r["event_id"], r["slot_index"]) for r in locks] == [("e1", 1)]
