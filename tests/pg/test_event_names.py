"""Event names against real Postgres: default, own names, applying and migration 0035."""
import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import asyncpg
import pytest

from bot.context import BotContext
from bot.db import events as db_events
from bot.db.config import set_value
from bot.db.manual_events import mark_manual
from bot.services.event_names import default_name, default_name_without_bot
from bot.services.event_replenish import replenish_events
from bot.services.schedule import ScheduleService, recompute_hand_markers
from bot.timezone import local_today
from bot.ui import texts
from bot.web.schedule_page import SchedulePageService
from tests.pg import URL, run_alembic

GUILD = 42
WEEK = datetime.timedelta(days=7)


@pytest.fixture
def ctx(pool):
    ctx = BotContext(config=MagicMock(), db=pool)
    ctx.lineup_service = SimpleNamespace(refresh=AsyncMock())
    ctx.schedule_service = ScheduleService(ctx)
    return ctx


async def _event(pool, day: datetime.date, name: str = "Rave Night", **kw):
    return await db_events.insert_event(pool, db_events.EventDraft(
        event_id=f"{day.isoformat()} {name}", date=day, start=datetime.time(20, 0),
        slot_minutes=60, slot_count=2, **kw,
    ))


async def _names(pool) -> list[str]:
    return [texts.event_name(e) for e in await db_events.list_events(pool)]


async def test_new_default_is_offered_and_spares_own_names(pool, ctx) -> None:
    today = local_today()
    usual = await _event(pool, today + WEEK)
    await _event(pool, today + 2 * WEEK, "Special", name_by_hand=True)
    manual = await _event(pool, today + 3 * WEEK)
    await mark_manual(pool, manual.page_id)
    await _event(pool, today - WEEK)
    service = ctx.schedule_service
    assert await service.pending_changes(GUILD) == []
    await service.set_default(GUILD, "name", " House Nation ")
    assert await default_name(pool, GUILD) == "House Nation"
    assert await default_name_without_bot(pool) == "House Nation"
    pending = await service.pending_changes(GUILD)
    assert [(p.event.page_id, p.old, p.new) for p in pending] == [
        (usual.page_id, "Rave Night", "House Nation"),
        (manual.page_id, "Rave Night", "House Nation"),
    ]
    assert await service.apply(GUILD, [(usual.page_id, "name")]) == 1
    assert await _names(pool) == ["House Nation", "Special", "Rave Night"]
    labels = [d.label for d in await service.upcoming_dates(GUILD, 4)]
    assert labels[0].startswith("House Nation") and labels[-1].startswith("House Nation")


async def test_own_name_is_kept_and_clearing_brings_the_default_back(pool, ctx) -> None:
    event = await _event(pool, local_today() + WEEK)
    service = ctx.schedule_service
    updated = await service.set_event_values(GUILD, event.page_id, name="A x B")
    assert updated.event_id == f"{event.date.isoformat()} A x B" and updated.name_by_hand
    await service.set_default(GUILD, "name", "House Nation")
    assert await service.pending_changes(GUILD) == []
    updated = await service.set_event_values(GUILD, event.page_id, name=None)
    assert texts.event_name(updated) == "House Nation" and not updated.name_by_hand


async def test_same_name_on_one_day_is_refused_and_skipped_on_apply(pool, ctx) -> None:
    day = local_today() + WEEK
    first = await _event(pool, day)
    second = await _event(pool, day, "House Nation", name_by_hand=True)
    service = ctx.schedule_service
    with pytest.raises(ValueError, match="already has this name"):
        await service.set_event_values(GUILD, second.page_id, name="Rave Night", genre="Techno")
    stored = await db_events.get_event(pool, second.page_id)
    assert stored is not None and stored.genre is None  # nothing half saved
    await service.set_default(GUILD, "name", "House Nation")
    assert await service.apply(GUILD, None) == 0
    stored = await db_events.get_event(pool, first.page_id)
    assert stored is not None and texts.event_name(stored) == "Rave Night"


async def test_scheduler_never_creates_a_second_event_on_a_renamed_day(pool, ctx) -> None:
    await set_value(pool, GUILD, "event_lookahead_count", "3")
    today = local_today()
    special = await _event(pool, today + WEEK, "Collab", name_by_hand=True)
    await mark_manual(pool, special.page_id)
    assert await replenish_events(ctx, GUILD) == 3
    dates = [e.date for e in await db_events.list_events(pool)]
    assert dates == [today + n * WEEK for n in range(1, 5)]


async def test_admin_page_saves_the_name(pool, ctx) -> None:
    event = await _event(pool, local_today() + WEEK)
    page = SchedulePageService(ctx, SimpleNamespace(guilds=[SimpleNamespace(id=GUILD)]))
    too_long = await page.set_defaults("x" * 61, "Techno", "")
    overview = await page.overview()
    assert not too_long.ok and overview is not None
    assert overview.defaults == {"name": "Rave Night"}  # nothing half saved
    result = await page.set_defaults("House Nation", "", "")
    assert result.ok and result.change is not None
    assert result.change.summary == "changed the default event name"
    (pending,) = await page.pending()
    assert pending.field == "name" and not pending.new_review
    assert (await page.apply("all", [], [f"{event.page_id}:name"])).ok
    saved = await page.set_event(event.page_id, "Special", "", "", "")
    assert saved.ok and saved.change is not None
    assert (saved.change.old, saved.change.new) == ("House Nation", "Special")


async def test_markers_after_an_import(pool, ctx) -> None:
    today = local_today()
    await _event(pool, today + WEEK, name_by_hand=True)
    await _event(pool, today + 2 * WEEK, "Special")
    await recompute_hand_markers(pool, None)
    assert [e.name_by_hand for e in await db_events.list_events(pool)] == [False, True]


async def test_migration_0035_marks_existing_own_names(pool) -> None:
    today = local_today()
    for week, name in enumerate(("Rave Night", "Special"), 1):
        await _event(pool, today + week * WEEK, name)
    run_alembic("downgrade", "0034")
    try:
        conn = await asyncpg.connect(URL)
        await conn.execute("UPDATE events SET event_id = 'Undated' WHERE event_id LIKE '%Special'")
        await conn.close()
    finally:
        run_alembic("upgrade", "head")
    pool2 = await asyncpg.create_pool(URL, min_size=1, max_size=2)
    marks = {e.event_id[-7:]: e.name_by_hand for e in await db_events.list_events(pool2)}
    await pool2.close()
    assert marks == {"e Night": False, "Undated": True}
