"""Real-SQL checks of the admin page schedule service (bot/web/schedule_page.py).

The route tests replace this service with a fake; here it runs on the real
ScheduleService and PostgreSQL, the way the admin page uses it.
"""
import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.context import BotContext
from bot.db import events as db_events
from bot.db.config import get_value, set_value
from bot.db.schedule_rules import get_default, insert_rule, list_rules, set_default
from bot.services.schedule import ScheduleService
from bot.services.schedule_rules import Rule
from bot.services.schedule_settings import GridSettings, load_grid
from bot.timezone import local_today
from bot.ui import texts
from bot.web import schedule_page
from bot.web.schedule_page import SchedulePageService, pick_key

GUILD = 42
WEEK = datetime.timedelta(days=7)


@pytest.fixture
def ctx(pool):
    ctx = BotContext(config=MagicMock(), db=pool)
    ctx.lineup_service = SimpleNamespace(refresh=AsyncMock())
    ctx.schedule_service = ScheduleService(ctx)
    return ctx


def _page(ctx, guilds=(GUILD,)) -> SchedulePageService:
    servers = [SimpleNamespace(id=g) for g in guilds]
    bot = SimpleNamespace(guilds=servers, get_guild=lambda gid: None)
    return SchedulePageService(ctx, bot)


async def _event(pool, day: datetime.date, **kw):
    draft = db_events.EventDraft(
        event_id=f"{day.isoformat()} Rave Night", date=day,
        start=datetime.time(20, 0), slot_minutes=60, slot_count=3, **kw,
    )
    return await db_events.insert_event(pool, draft)


async def _weekly(pool, weeks: int = 3) -> list:
    await set_value(pool, GUILD, "event_schedule_enabled", "true")
    await set_value(pool, GUILD, "event_interval_days", "7")
    today = local_today()
    return [await _event(pool, today + n * WEEK) for n in range(1, weeks + 1)]


async def test_without_a_server_nothing_is_read_or_written(pool, ctx) -> None:
    page = _page(ctx, guilds=())
    assert await page.overview() is None
    assert not await page.has_pending()
    assert await page.pending() == []
    assert await page.anchor_options() == []
    assert await page.get_rule(1) is None
    for result in (
        await page.set_defaults("", "Techno", ""),
        await page.add_rule("genre", "Techno", "1", local_today().isoformat()),
        await page.remove_rule(1),
        await page.set_event("x", "", "", "", ""),
        await page.apply("all", [], []),
    ):
        assert (result.ok, result.message) == (False, schedule_page.NOT_READY)
    assert await list_rules(pool, GUILD) == []


async def test_overview_shows_settings_defaults_rules_and_dates(pool, ctx) -> None:
    events = await _weekly(pool)
    await set_value(pool, GUILD, "event_lookahead_count", "4")
    await set_default(pool, GUILD, "location", "Club Vortex")
    await insert_rule(pool, GUILD, Rule(None, "genre", "Techno", 2, events[1].date))
    overview = await _page(ctx).overview()
    assert overview is not None
    assert (overview.enabled, overview.interval_days, overview.lookahead) == (True, 7, 4)
    assert overview.first_date is None
    assert overview.defaults == {"name": "Rave Night", "location": "Club Vortex"}
    [view] = overview.rules
    assert view.rule.value == "Techno"
    labels = {d.date: d.label for d in overview.anchors}
    assert view.label == labels[events[1].date] and "Rave Night" in view.label
    assert [d.date for d in overview.dates[:3]] == [e.date for e in events]
    assert len(overview.dates) <= schedule_page.SHOWN_EVENTS
    # Every event gets the default location, the rule hits the 2nd event
    assert overview.pending == 4
    assert await _page(ctx).has_pending()


async def test_defaults_are_saved_and_cleared_and_bad_values_refused(pool, ctx) -> None:
    page = _page(ctx)
    result = await page.set_defaults("", " Techno ", "Club")
    assert result.ok
    assert await get_default(pool, GUILD, "genre") == "Techno"
    assert await get_default(pool, GUILD, "location") == "Club"
    assert (await page.set_defaults("", "", "Club")).ok
    assert await get_default(pool, GUILD, "genre") is None
    refused = await page.set_defaults("", "Techno", "x" * 500)
    assert not refused.ok and refused.message != schedule_page.SAVE_FAILED
    assert await get_default(pool, GUILD, "location") == "Club"


async def test_add_rule_checks_every_field(pool, ctx) -> None:
    events = await _weekly(pool)
    page = _page(ctx)
    start = events[0].date.isoformat()
    for args, message in [
        (("tempo", "Fast", "1", start), schedule_page.BAD_FIELD),
        (("genre", "Techno", "0", start), texts.RULE_EVERY_RANGE),
        (("genre", "Techno", "two", start), texts.RULE_EVERY_RANGE),
        (("genre", "Techno", "99999", start), texts.RULE_EVERY_RANGE),
        (("genre", "Techno", "1", "not a date"), texts.RULE_ANCHOR_NOT_UPCOMING),
        (("genre", "Techno", "1", (local_today() - WEEK).isoformat()),
         texts.RULE_ANCHOR_NOT_UPCOMING),
        (("genre", "   ", "1", start), texts.RULE_VALUE_EMPTY),
    ]:
        result = await page.add_rule(*args)
        assert (result.ok, result.message) == (False, message), args
    assert await list_rules(pool, GUILD) == []

    added = await page.add_rule("genre", " Techno ", "2", start)
    assert added.ok and "Techno" in added.message
    [stored] = await list_rules(pool, GUILD)
    assert (stored.field, stored.value, stored.every, stored.anchor) == (
        "genre", "Techno", 2, events[0].date
    )


async def test_a_colliding_rule_names_the_rule_it_hits(pool, ctx) -> None:
    events = await _weekly(pool)
    page = _page(ctx)
    first = await page.add_rule("genre", "Techno", "1", events[0].date.isoformat())
    assert first.ok
    [stored] = await list_rules(pool, GUILD)
    clash = await page.add_rule("genre", "House", "1", events[1].date.isoformat())
    assert not clash.ok
    assert f"#{stored.id}" in clash.message and "Techno" in clash.message
    assert len(await list_rules(pool, GUILD)) == 1
    # Another field never collides
    assert (await page.add_rule("location", "Hall B", "1", events[1].date.isoformat())).ok


async def test_edit_get_and_remove_a_rule(pool, ctx) -> None:
    events = await _weekly(pool)
    page = _page(ctx)
    missing = await page.edit_rule(999, "genre", "House", "1", events[0].date.isoformat())
    assert (missing.ok, missing.message) == (False, texts.RULE_NOT_FOUND)

    rule = await insert_rule(pool, GUILD, Rule(None, "genre", "Techno", 1, events[0].date))
    view = await page.get_rule(rule.id)
    assert view is not None and view.rule == rule
    edited = await page.edit_rule(rule.id, "genre", "House", "3", events[0].date.isoformat())
    assert edited.ok and "House" in edited.message
    [stored] = await list_rules(pool, GUILD)
    assert (stored.value, stored.every) == ("House", 3)

    assert (await page.remove_rule(rule.id)).message == texts.rule_removed(rule.id)
    gone = await page.remove_rule(rule.id)
    assert (gone.ok, gone.message) == (False, texts.RULE_NOT_FOUND)
    assert await page.get_rule(rule.id) is None


async def test_a_passed_anchor_stays_editable_and_listed(pool, ctx) -> None:
    await _weekly(pool)
    past = local_today() - 3 * WEEK
    rule = await insert_rule(pool, GUILD, Rule(None, "genre", "Techno", 2, past))
    page = _page(ctx)
    options = await page.anchor_options(current=past)
    assert options[0][1] == past.isoformat()
    assert past.isoformat() not in [value for _, value in options[1:]]
    # The unchanged anchor is accepted although it has passed
    assert (await page.edit_rule(rule.id, "genre", "House", "2", past.isoformat())).ok


async def test_event_form_changes_only_what_the_admin_changed(pool, ctx) -> None:
    [event] = await _weekly(pool, weeks=1)
    await set_default(pool, GUILD, "location", "Club")
    page = _page(ctx)
    unknown = await page.set_event("no-such-event", "", "Techno", "", "")
    assert (unknown.ok, unknown.message) == (False, schedule_page.NO_EVENT)

    shown = {"name": "Rave Night", "genre": "", "location": "Club", "note": ""}
    result = await page.set_event(
        event.page_id, "Rave Night", "Trance", "Club", "Doors 19:30", shown
    )
    assert result.ok
    stored = await db_events.get_event(pool, event.page_id)
    assert (stored.genre, stored.genre_by_hand) == ("Trance", True)
    assert stored.notes == "Doors 19:30"
    # The location was left as shown: it stays a rule/default value, not a hand value
    assert not stored.location_by_hand


async def test_pending_and_apply(pool, ctx) -> None:
    events = await _weekly(pool, weeks=2)
    await set_default(pool, GUILD, "genre", "Techno")
    page = _page(ctx)
    pending = await page.pending()
    assert [(p.uid, p.field) for p in pending] == [(e.page_id, "genre") for e in events]

    assert (await page.apply("keep", [], [])).message == texts.APPLY_KEPT
    none = await page.apply("selected", [], [pick_key(e.page_id, "genre") for e in events])
    assert (none.ok, none.message) == (False, texts.APPLY_NONE_PICKED)
    odd = await page.apply("something", [], [])
    assert not odd.ok

    first = pick_key(events[0].page_id, "genre")
    picked = await page.apply("selected", [first, "garbage"], [first])
    assert picked.ok and picked.message == texts.apply_done(1)
    assert (await db_events.get_event(pool, events[0].page_id)).genre == "Techno"
    assert (await db_events.get_event(pool, events[1].page_id)).genre is None

    # "all" applies only what the page showed, not changes that appeared since
    second = pick_key(events[1].page_id, "genre")
    assert (await page.apply("all", [], [second])).message == texts.apply_done(1)
    assert await page.pending() == []


async def test_schedule_change_is_confirmed_with_its_digest(pool, ctx) -> None:
    events = await _weekly(pool)
    await insert_rule(pool, GUILD, Rule(None, "genre", "Techno", 2, events[0].date))
    page = _page(ctx)
    new = GridSettings(True, 14, None, 6)
    plan = await page.preview_change(new)
    assert plan.grid_changed and plan.refusal is None
    # the new grid continues 14 days after the last event: the middle one is off it
    assert [d.event.page_id for d in plan.off_grid_events] == [events[1].page_id]
    stale = await page.confirm_change(new, frozenset(), "stale")
    assert (stale.ok, stale.message) == (False, schedule_page.SCHEDULE_CHANGED)
    assert await get_value(pool, GUILD, "event_interval_days") == "7"
    with patch("bot.services.event_replenish.replenish_events", AsyncMock(return_value=0)):
        digest = schedule_page.plan_digest(plan, await load_grid(pool, GUILD), new)
        done = await page.confirm_change(new, frozenset(), digest)
    assert done.ok
    assert await get_value(pool, GUILD, "event_interval_days") == "14"
    [rule] = await list_rules(pool, GUILD)
    assert rule.value == "Techno"


async def test_clearing_a_stored_first_date_plans_on_the_grid_replenish_creates(
    pool, ctx
) -> None:
    today = local_today()
    first = today + datetime.timedelta(days=10)
    await set_value(pool, GUILD, "event_schedule_enabled", "true")
    await set_value(pool, GUILD, "event_interval_days", "7")
    await set_value(pool, GUILD, "event_lookahead_count", "3")
    await set_value(pool, GUILD, "first_event_date", first.isoformat())
    await insert_rule(pool, GUILD, Rule(None, "genre", "Techno", 1, first))
    page = _page(ctx)
    new = GridSettings(True, 7, None, 3)  # the first date field cleared
    plan = await page.preview_change(new)
    asap = [today + n * WEEK for n in (1, 2, 3)]
    assert plan.refusal is None and plan.new_events == 3
    [(_, moved)] = plan.moves
    assert moved.anchor == asap[1]
    digest = schedule_page.plan_digest(plan, await load_grid(pool, GUILD), new)
    assert (await page.confirm_change(new, frozenset(), digest)).ok
    created = {e.date: e for e in await db_events.list_events(pool)}
    assert sorted(created) == asap
    [rule] = await list_rules(pool, GUILD)
    assert rule.anchor == asap[1]
    assert created[asap[1]].genre == "Techno"  # the moved rule hits a created event
