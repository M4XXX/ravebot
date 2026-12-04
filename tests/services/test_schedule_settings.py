"""Tests for the shared schedule settings service (bot/services/schedule_settings.py)."""
import dataclasses
import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.services import schedule_settings as ss
from bot.services.schedule import ScheduleDate
from bot.services.schedule_rules import Rule
from bot.ui import texts

GUILD = 10
GRID_START = datetime.date(2030, 1, 7)
DAY = datetime.timedelta(days=1)


class Store:
    """In-memory config and schedule rules standing in for the database."""

    def __init__(self) -> None:
        self.config: dict[tuple[int, str], str] = {}
        self.rules: list[Rule] = []
        self.saved: list[tuple[list[Rule] | None, dict, dict | None]] = []

    async def get_value(self, db, guild_id, key):
        return self.config.get((guild_id, key))

    async def set_value(self, db, guild_id, key, value):
        self.config[(guild_id, key)] = value

    async def list_rules(self, db, guild_id):
        return list(self.rules)

    async def save_schedule(self, db, guild_id, rules, defaults, config=None):
        self.saved.append((None if rules is None else list(rules), dict(defaults), config))
        if rules is not None:
            self.rules = list(rules)
        for key, value in (config or {}).items():
            self.config[(guild_id, key)] = value
        return self.rules


@pytest.fixture
def store():
    s = Store()
    s.config.update({
        (GUILD, "event_schedule_enabled"): "true",
        (GUILD, "event_interval_days"): "7",
        (GUILD, "event_lookahead_count"): "6",
        (GUILD, "first_event_date"): "",
    })
    patches = [
        patch("bot.db.config.get_value", s.get_value),
        patch("bot.db.config.set_value", s.set_value),
        patch("bot.db.schedule_rules.list_rules", s.list_rules),
        patch("bot.db.schedule_rules.save_schedule", s.save_schedule),
    ]
    for p in patches:
        p.start()
    yield s
    for p in patches:
        p.stop()


async def fake_dates(guild_id, count=10, *, interval_days=None, first_date=None):
    """The schedule grid: from the first date (default GRID_START) every interval days."""
    step = datetime.timedelta(days=interval_days or 7)
    start = first_date or GRID_START
    return [ScheduleDate(start + step * i, None) for i in range(count)]


def make_ctx():
    ctx = MagicMock()
    ctx.db = MagicMock()
    ctx.maintenance = None
    ctx.schedule_service.upcoming_dates = AsyncMock(side_effect=fake_dates)
    return ctx


def grid(interval=7, first=None, lookahead=6, enabled=True):
    return ss.GridSettings(enabled, interval, first, lookahead)


# --- load_grid --------------------------------------------------------------------


async def test_load_grid_reads_the_stored_values(store):
    store.config[(GUILD, "event_interval_days")] = "14"
    store.config[(GUILD, "event_lookahead_count")] = "3"
    store.config[(GUILD, "event_schedule_enabled")] = "false"
    store.config[(GUILD, "first_event_date")] = "2099-01-02"
    assert await ss.load_grid(MagicMock(), GUILD) == grid(14, datetime.date(2099, 1, 2), 3, False)


async def test_load_grid_defaults_for_missing_or_bad_values(store):
    store.config.clear()
    store.config[(GUILD, "event_interval_days")] = "x"
    store.config[(GUILD, "first_event_date")] = "2000-01-01"  # past: as soon as possible
    assert await ss.load_grid(MagicMock(), GUILD) == grid(7, None, 6, True)


# --- validate_grid ----------------------------------------------------------------


def test_validate_grid_accepts_the_wizard_limits():
    assert ss.validate_grid("14", "52", "") == grid(14, None, 52)
    assert ss.validate_grid(str(ss.MAX_INTERVAL_DAYS), "1", "2099-03-04") == grid(
        ss.MAX_INTERVAL_DAYS, datetime.date(2099, 3, 4), 1
    )


def test_validate_grid_returns_the_wizard_texts():
    from bot.ui.setup_options import parse_choice

    for interval, look, first, key, raw in (
        ("0", "6", "", "event_interval_days", "0"),
        (str(ss.MAX_INTERVAL_DAYS + 1), "6", "", "event_interval_days", "366"),
        ("7", str(ss.MAX_LOOKAHEAD + 1), "", "event_lookahead_count", "53"),
        ("7", "6", "2000-01-01", "first_event_date", "2000-01-01"),
        ("7", "6", "nope", "first_event_date", "nope"),
    ):
        result = ss.validate_grid(interval, look, first)
        assert isinstance(result, str)
        assert result == parse_choice(key, raw)[1][0]


def test_wizard_limits_come_from_the_service():
    from bot.ui.setup_options import LIMITS

    assert LIMITS["event_interval_days"] == ss.MAX_INTERVAL_DAYS == 365
    assert LIMITS["event_lookahead_count"] == ss.MAX_LOOKAHEAD == 52


# --- rule numbers -----------------------------------------------------------------


def test_rule_numbers_are_list_positions_from_one():
    rules = [Rule(9, "genre", "A", 1, GRID_START), Rule(4, "location", "B", 1, GRID_START)]
    assert ss.rule_numbers(rules) == {9: 1, 4: 2}


# --- plan_schedule_change ---------------------------------------------------------


async def test_plan_unchanged_grid_has_no_moves(store):
    store.rules = [Rule(1, "genre", "A", 1, GRID_START + DAY)]
    ctx = make_ctx()
    plan = await ss.plan_schedule_change(ctx, GUILD, grid(7, None, 6))
    assert plan.grid_changed is False
    assert plan.moves == [] and plan.conflicts == [] and plan.refusal is None
    assert store.saved == []


async def test_plan_only_enabled_and_lookahead_change(store):
    store.rules = [Rule(1, "genre", "A", 1, GRID_START + DAY)]
    plan = await ss.plan_schedule_change(make_ctx(), GUILD, grid(7, None, 9, False))
    assert plan.grid_changed is False and plan.moves == [] and plan.refusal is None
    assert plan.new_events == 0  # schedule off: nothing is created
    assert store.saved == []


async def test_plan_counts_new_events_on_the_new_grid(store):
    ctx = make_ctx()
    plan = await ss.plan_schedule_change(ctx, GUILD, grid(7, None, 4))
    assert plan.new_events == 4  # fake grid: no event exists yet


async def test_plan_interval_change_reanchors_rules(store):
    a = Rule(1, "genre", "A", 1, GRID_START + DAY)  # off the 14 day grid
    b = Rule(2, "location", "B", 2, GRID_START)  # already on it
    store.rules = [a, b]
    ctx = make_ctx()
    plan = await ss.plan_schedule_change(ctx, GUILD, grid(14))
    assert plan.grid_changed is True and plan.refusal is None
    assert plan.moves == [(a, dataclasses.replace(a, anchor=GRID_START + 14 * DAY))]
    assert plan.conflicts == []
    ctx.schedule_service.upcoming_dates.assert_any_await(
        GUILD, ss.ORIGIN_WINDOW, interval_days=14, first_date=None
    )
    assert store.saved == []


def _ctx_with_events(*days):
    """A schedule with upcoming events on `days`, projected dates continuing after the
    last one (as `ScheduleService.upcoming_dates` does)."""
    from tests.notion.factories import make_event

    async def dates(guild_id, count=10, *, interval_days=None, first_date=None):
        step = datetime.timedelta(days=interval_days or 7)
        out = [ScheduleDate(d, make_event(date=d)) for d in days]
        while len(out) < count:
            out.append(ScheduleDate(days[-1] + step * (len(out) - len(days) + 1), None))
        return out[:count]

    ctx = make_ctx()
    ctx.schedule_service.upcoming_dates = AsyncMock(side_effect=dates)
    return ctx


async def test_plan_lists_upcoming_events_left_off_the_new_grid(store):
    ctx = _ctx_with_events(GRID_START, GRID_START + 7 * DAY)
    plan = await ss.plan_schedule_change(ctx, GUILD, grid(14))
    # the new grid continues 14 days after the last event: the first one is off it
    assert [d.date for d in plan.off_grid_events] == [GRID_START]
    assert plan.off_grid_events[0].event is not None


async def test_plan_unchanged_grid_lists_no_off_grid_events(store):
    ctx = _ctx_with_events(GRID_START, GRID_START + 7 * DAY)
    plan = await ss.plan_schedule_change(ctx, GUILD, grid(7))
    assert plan.grid_changed is False and plan.off_grid_events == []


async def test_plan_two_rules_on_one_event_is_one_conflict(store):
    a = Rule(5, "genre", "A", 1, GRID_START + DAY)
    b = Rule(3, "genre", "B", 1, GRID_START + 13 * DAY)  # both land on GRID_START + 14
    store.rules = [a, b]
    plan = await ss.plan_schedule_change(make_ctx(), GUILD, grid(14))
    assert len(plan.conflicts) == 1
    first, second = plan.conflicts[0]
    assert (first.id, second.id) == (5, 3)  # lower display number first
    assert first.anchor == second.anchor == GRID_START + 14 * DAY
    assert plan.refusal is None
    assert store.saved == []


async def test_plan_with_dropped_rule_recomputes_conflicts(store):
    a = Rule(1, "genre", "A", 1, GRID_START + DAY)
    b = Rule(2, "genre", "B", 1, GRID_START + 13 * DAY)
    store.rules = [a, b]
    plan = await ss.plan_schedule_change(make_ctx(), GUILD, grid(14), frozenset({2}))
    assert plan.conflicts == []


async def test_plan_unknown_origin_is_refused(store):
    store.rules = [Rule(1, "genre", "A", 1, GRID_START + DAY)]
    ctx = make_ctx()
    ctx.schedule_service = None
    plan = await ss.plan_schedule_change(ctx, GUILD, grid(14))
    assert plan.grid_changed is True
    assert plan.refusal == texts.SETUP_RULES_NO_GRID
    assert plan.moves == [] and plan.conflicts == []


# --- apply_schedule_change --------------------------------------------------------


async def test_apply_drops_rule_and_stores_the_others_reanchored(store):
    a = Rule(1, "genre", "A", 1, GRID_START + DAY)
    b = Rule(2, "genre", "B", 1, GRID_START + 13 * DAY)
    c = Rule(3, "location", "C", 2, GRID_START + 2 * DAY)
    store.rules = [a, b, c]
    with patch("bot.services.event_replenish.replenish_events", AsyncMock(return_value=2)) as rep:
        result = await ss.apply_schedule_change(
            make_ctx(), GUILD, grid(14, None, 8), frozenset({2})
        )
    assert result.ok is True
    (rules, defaults, config), = store.saved
    assert rules == [
        dataclasses.replace(a, anchor=GRID_START + 14 * DAY),
        dataclasses.replace(c, anchor=GRID_START + 14 * DAY),
    ]
    assert defaults == {}  # the defaults are kept
    assert config == {
        "event_schedule_enabled": "true",
        "event_interval_days": "14",
        "first_event_date": "",
        "event_lookahead_count": "8",
    }
    rep.assert_awaited_once()


async def test_apply_refuses_unresolved_conflict_and_stores_nothing(store):
    a = Rule(1, "genre", "A", 1, GRID_START + DAY)
    b = Rule(2, "genre", "B", 1, GRID_START + 13 * DAY)
    store.rules = [a, b]
    before = dict(store.config)
    with patch("bot.services.event_replenish.replenish_events", AsyncMock()) as rep:
        result = await ss.apply_schedule_change(make_ctx(), GUILD, grid(14), frozenset())
    assert result.ok is False
    assert "#1" in result.message and "#2" in result.message
    assert store.saved == [] and store.config == before and store.rules == [a, b]
    rep.assert_not_awaited()


async def test_apply_refuses_chained_conflict_left_after_a_drop(store):
    a = Rule(1, "genre", "A", 1, GRID_START + DAY)
    b = Rule(2, "genre", "B", 1, GRID_START + 13 * DAY)
    c = Rule(3, "genre", "C", 1, GRID_START + 12 * DAY)  # all three on GRID_START + 14
    store.rules = [a, b, c]
    with patch("bot.services.event_replenish.replenish_events", AsyncMock()):
        result = await ss.apply_schedule_change(make_ctx(), GUILD, grid(14), frozenset({2}))
    assert result.ok is False and "#1" in result.message and "#3" in result.message
    assert store.saved == []


async def test_apply_unknown_origin_stores_nothing(store):
    store.rules = [Rule(1, "genre", "A", 1, GRID_START + DAY)]
    ctx = make_ctx()
    ctx.schedule_service = None
    with patch("bot.services.event_replenish.replenish_events", AsyncMock()):
        result = await ss.apply_schedule_change(ctx, GUILD, grid(14), frozenset())
    assert result == ss.ActionResult(False, texts.SETUP_RULES_NO_GRID)
    assert store.saved == []


async def test_apply_only_switch_and_lookahead_keeps_rules(store):
    store.rules = [Rule(1, "genre", "A", 1, GRID_START)]
    with patch("bot.services.event_replenish.replenish_events", AsyncMock(return_value=0)):
        result = await ss.apply_schedule_change(
            make_ctx(), GUILD, grid(7, None, 3, False), frozenset()
        )
    assert result.ok is True
    (rules, _, config), = store.saved
    assert rules is None  # schedule off, grid unchanged: stored rules stay
    assert config["event_schedule_enabled"] == "false"
    assert config["event_lookahead_count"] == "3"


async def test_apply_writes_the_first_date(store):
    with patch("bot.services.event_replenish.replenish_events", AsyncMock(return_value=0)):
        result = await ss.apply_schedule_change(
            make_ctx(), GUILD, grid(7, datetime.date(2099, 5, 6), 6), frozenset()
        )
    assert result.ok is True
    assert store.saved[0][2]["first_event_date"] == "2099-05-06"


async def test_apply_store_failure_is_reported(store):
    async def boom(*args, **kwargs):
        raise RuntimeError("db down")

    with patch("bot.db.schedule_rules.save_schedule", boom), patch(
        "bot.services.event_replenish.replenish_events", AsyncMock()
    ) as rep:
        result = await ss.apply_schedule_change(make_ctx(), GUILD, grid(14), frozenset())
    assert result.ok is False
    rep.assert_not_awaited()


async def test_apply_reports_when_replenish_fails_after_the_save(store):
    with patch(
        "bot.services.event_replenish.replenish_events", AsyncMock(side_effect=RuntimeError)
    ):
        result = await ss.apply_schedule_change(make_ctx(), GUILD, grid(14), frozenset())
    assert result.ok is True
    assert result.message == ss.SAVED_EVENTS_LATER
    assert result.message == (
        "Saved. New events could not be created right now and will be created later."
    )
    assert len(store.saved) == 1
