"""Tests for bot/db/dj_applications.py (SQL shape; real SQL lives in tests/pg)."""
import datetime
from unittest.mock import AsyncMock, MagicMock

from bot.db import dj_applications as d

NOW = datetime.datetime(2030, 1, 1, tzinfo=datetime.UTC)


def _row(**kw):
    base = {
        "id": 1, "guild_id": 2, "user_id": 3, "status": "open", "review_channel_id": None,
        "review_message_id": None, "decided_by": None, "created_at": NOW,
        "answers": "{}",
    }
    return {**base, **kw}


async def test_open_application_creates() -> None:
    pool = MagicMock()
    pool.fetchrow = AsyncMock(return_value=_row())
    app, created = await d.open_application(pool, 2, 3)
    assert created is True and app == d.Application(1, 2, 3, "open", None, None, None, NOW)
    assert "ON CONFLICT DO NOTHING" in pool.fetchrow.await_args.args[0]


async def test_open_application_returns_existing_row() -> None:
    pool = MagicMock()
    pool.fetchrow = AsyncMock(side_effect=[None, _row(id=9, status="declined")])
    app, created = await d.open_application(pool, 2, 3)
    assert created is False and app.id == 9 and app.status == "declined"
    assert "status IN ('open', 'declined')" in pool.fetchrow.await_args.args[0]


async def test_get_and_lookups_return_none_without_row() -> None:
    pool = MagicMock()
    pool.fetchrow = AsyncMock(return_value=None)
    assert await d.get(pool, 1) is None
    assert await d.by_message(pool, 1) is None
    assert await d.active_for(pool, 1, 2) is None


async def test_decide_and_close_report_whether_a_row_changed() -> None:
    pool = MagicMock()
    pool.execute = AsyncMock(return_value="UPDATE 1")
    assert await d.decide(pool, 1, "approved", 7) is True
    assert "status = 'open'" in pool.execute.await_args.args[0]
    pool.execute = AsyncMock(return_value="UPDATE 0")
    assert await d.decide(pool, 1, "declined", 7) is False
    assert await d.close(pool, 1, "declined") is False


async def test_lists_and_count() -> None:
    pool = MagicMock()
    pool.fetch = AsyncMock(return_value=[_row(), _row(id=2)])
    assert [a.id for a in await d.list_declined(pool, 2)] == [1, 2]
    assert [a.id for a in await d.list_open(pool, 2)] == [1, 2]
    pool.fetchval = AsyncMock(return_value=4)
    assert await d.count_open(pool, 2) == 4
