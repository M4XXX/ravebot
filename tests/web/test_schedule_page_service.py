"""Tests for bot/web/schedule_page.py (parsing, messages, apply scope)."""
import dataclasses
import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from bot.results import ActionResult
from bot.services import schedule_settings as ss
from bot.services.schedule import PendingChange, RuleConflict, ScheduleDate
from bot.services.schedule_rules import Rule
from bot.services.schedule_settings import GridSettings, SchedulePlan
from bot.ui import texts
from bot.web import schedule_page
from bot.web.schedule_page import SchedulePageService
from tests.notion.factories import make_event

DAY = datetime.date(2026, 12, 5)
RULE = Rule(3, "location", "Hall B", 2, DAY)


def _page(**service_attrs):
    schedule = AsyncMock()
    for name, value in service_attrs.items():
        setattr(schedule, name, value)
    ctx = SimpleNamespace(schedule_service=schedule, db=object())
    bot = SimpleNamespace(guilds=[SimpleNamespace(id=7)])
    return SchedulePageService(ctx, bot), schedule


async def test_conflict_uses_the_discord_wording() -> None:
    page, schedule = _page()
    schedule.add_rule.side_effect = RuleConflict([RULE])
    schedule.upcoming_dates.return_value = []
    result = await page.add_rule("location", "Hall C", "2", "2026-12-05")
    assert not result.ok
    assert "collides with #3" in result.message and "Remove that rule first." in result.message


async def test_bad_input_is_refused_before_the_service() -> None:
    page, schedule = _page()
    assert (await page.add_rule("x", "v", "1", "2026-12-05")).message
    bad_every = await page.add_rule("genre", "v", "99x", "2026-12-05")
    assert bad_every.message == texts.RULE_EVERY_RANGE
    assert (
        await page.add_rule("genre", "v", "1", "soon")
    ).message == texts.RULE_ANCHOR_NOT_UPCOMING
    schedule.add_rule.assert_not_called()


async def test_value_errors_become_messages() -> None:
    page, schedule = _page()
    page.get_event = AsyncMock(return_value=make_event(page_id="u"))
    schedule.set_event_values.side_effect = ValueError(texts.GENRE_TOO_LONG)
    result = await page.set_event("u", "", "x" * 41, "", "")
    assert not result.ok and result.message == texts.GENRE_TOO_LONG


async def test_unchanged_form_fields_are_not_sent() -> None:
    from bot.services.schedule import UNSET

    page, schedule = _page()
    stored = make_event(page_id="u", genre="Techno", location="Club", notes="Old")
    page.get_event = AsyncMock(return_value=stored)
    schedule.set_event_values.return_value = stored
    assert (await page.set_event("u", texts.event_name(stored), " Techno ", "Club", "New")).ok
    schedule.set_event_values.assert_awaited_once_with(
        7, "u", name=UNSET, genre=UNSET, location=UNSET, note="New"
    )


async def test_fields_left_as_shown_stay_untouched_when_stored_changed() -> None:
    from bot.services.schedule import UNSET

    page, schedule = _page()
    # A rule apply changed the stored genre after the form was shown
    stored = make_event(page_id="u", genre="House", location="Club", notes="Old")
    page.get_event = AsyncMock(return_value=stored)
    schedule.set_event_values.return_value = stored
    shown = {"name": "Shown", "genre": "Techno", "location": "Club", "note": "Old"}
    assert (await page.set_event("u", "Shown", "Techno", "Club", "New", shown)).ok
    schedule.set_event_values.assert_awaited_once_with(
        7, "u", name=UNSET, genre=UNSET, location=UNSET, note="New"
    )


async def test_missing_event_is_refused_before_the_service() -> None:
    page, schedule = _page()
    page.get_event = AsyncMock(return_value=None)
    result = await page.set_event("u", "n", "a", "b", "c")
    assert not result.ok
    schedule.set_event_values.assert_not_called()


async def test_apply_all_passes_only_the_shown_pairs() -> None:
    page, schedule = _page()
    schedule.apply.return_value = 1
    result = await page.apply("all", [], ["u1:genre", "bad", "u2:nope"])
    assert result.ok
    schedule.apply.assert_awaited_once_with(7, {("u1", "genre")})


async def test_apply_selected_without_picks_and_keep() -> None:
    page, schedule = _page()
    assert not (await page.apply("selected", [], ["u1:genre"])).ok
    keep = await page.apply("keep", [], ["u1:genre"])
    assert keep.ok and keep.message == texts.APPLY_KEPT
    schedule.apply.assert_not_called()


async def test_pending_uses_the_change_line() -> None:
    event = make_event(event_id="2026-12-05 Rave Night", page_id="u1", date=DAY)
    page, schedule = _page()
    schedule.pending_changes.return_value = [PendingChange(event, "genre", "A", "B")]
    views = await page.pending()
    assert views[0].uid == "u1" and views[0].text == texts.change_text(event, "genre", "A", "B")


async def test_no_guild_is_not_ready() -> None:
    ctx = SimpleNamespace(schedule_service=AsyncMock(), db=object())
    page = SchedulePageService(ctx, SimpleNamespace(guilds=[]))
    assert await page.overview() is None
    assert not (await page.set_defaults("n", "a", "b")).ok


# --- schedule settings (the editable Schedule tile) -------------------------------

FUTURE = datetime.date(2099, 1, 6)
RULE_A = Rule(3, "location", "Hall B", 2, DAY)
RULE_B = Rule(9, "genre", "Techno", 4, DAY)


def _settings(**fields) -> dict[str, str]:
    raw = {"enabled": "on", "interval": "14", "first_date": "", "lookahead": "6"}
    raw.update(fields)
    return {k: v for k, v in raw.items() if v is not None}


def test_parse_settings_reads_the_four_fields() -> None:
    page, _ = _page()
    grid, error = page.parse_settings(_settings(first_date=FUTURE.isoformat()))
    assert error is None
    assert grid == GridSettings(True, 14, FUTURE, 6)
    off, _ = page.parse_settings(_settings(enabled=None, first_date=""))
    assert off == GridSettings(False, 14, None, 6)


def test_parse_settings_errors_name_the_field_and_the_limits() -> None:
    page, _ = _page()
    for fields, label, rule in (
        ({"interval": "0"}, "One event every (days)", f"1 to {ss.MAX_INTERVAL_DAYS}"),
        ({"lookahead": "0"}, "Future events kept ready", f"1 to {ss.MAX_LOOKAHEAD}"),
        ({"lookahead": "100000"}, "Future events kept ready", f"1 to {ss.MAX_LOOKAHEAD}"),
        ({"first_date": "2026-13-45"}, "First event date", "later date"),
        ({"first_date": "1999-01-01"}, "First event date", "later date"),
    ):
        grid, error = page.parse_settings(_settings(**fields))
        assert grid is None
        assert error is not None and label in error and rule in error


def _plan(conflicts=(), moves=(), new_events=2, changed=True) -> SchedulePlan:
    return SchedulePlan(changed, list(moves), list(conflicts), new_events, None)


OLD = GridSettings(True, 7, None, 6)
NEW = GridSettings(True, 14, None, 6)
RULE_C = Rule(11, "genre", "House", 1, DAY)


def _digest(plan: SchedulePlan, old: GridSettings = OLD, new: GridSettings = NEW) -> str:
    return schedule_page.plan_digest(plan, old, new)


def _stored(plan: SchedulePlan, old: GridSettings = OLD):
    """Patches: the plan (conflicts with a dropped rule disappear, as in the real
    service), the stored grid and apply; yields the apply mock."""

    async def planner(ctx, guild_id, new, drop_rule_ids=frozenset()):
        left = [(a, b) for a, b in plan.conflicts
                if a.id not in drop_rule_ids and b.id not in drop_rule_ids]
        return SchedulePlan(plan.grid_changed, plan.moves, left, plan.new_events, None)

    return (
        patch.object(ss, "plan_schedule_change", AsyncMock(side_effect=planner)),
        patch.object(ss, "load_grid", AsyncMock(return_value=old)),
        patch.object(
            ss, "apply_schedule_change", AsyncMock(return_value=ActionResult(True, ss.SAVED))
        ),
    )


def test_plan_digest_is_stable_and_follows_the_effects() -> None:
    moved = (RULE_A, Rule(3, "location", "Hall B", 2, DAY + datetime.timedelta(7)))
    one = _plan([(RULE_A, RULE_B)], [moved])
    same = _plan([(RULE_A, RULE_B)], [moved])
    assert _digest(one) == _digest(same)
    assert len(_digest(one)) >= 32
    for other in (
        _plan([(RULE_A, RULE_B)], [moved], new_events=3),
        _plan([], [moved]),
        _plan([(RULE_A, RULE_B)], []),
    ):
        assert _digest(other) != _digest(one)
    # the stored grid and the new grid are part of it
    assert _digest(one, old=GridSettings(True, 7, None, 9)) != _digest(one)
    assert _digest(one, old=GridSettings(False, 7, None, 6)) != _digest(one)
    assert _digest(one, new=GridSettings(True, 14, None, 8)) != _digest(one)
    # so are the events left off the new grid
    off = ScheduleDate(DAY, make_event(date=DAY))
    with_off = dataclasses.replace(one, off_grid_events=[off])
    assert _digest(with_off) != _digest(one)


async def test_confirm_with_a_stale_digest_stores_nothing() -> None:
    page, _ = _page()
    plan = _plan([(RULE_A, RULE_B)])
    p_plan, p_grid, p_apply = _stored(plan)
    with p_plan, p_grid, p_apply as apply:
        result = await page.confirm_change(NEW, frozenset({9}), "x")
    assert not result.ok and result.message == schedule_page.SCHEDULE_CHANGED
    assert result.message == "The schedule changed in the meantime. Please review again."
    apply.assert_not_awaited()


async def test_confirm_refuses_when_the_stored_lookahead_changed_since_the_preview() -> None:
    page, _ = _page()
    plan = _plan([(RULE_A, RULE_B)])
    reviewed = _digest(plan)  # the admin saw the stored grid OLD
    p_plan, p_grid, p_apply = _stored(plan, old=GridSettings(True, 7, None, 9))
    with p_plan, p_grid, p_apply as apply:
        result = await page.confirm_change(NEW, frozenset({9}), reviewed)
    assert not result.ok and result.message == schedule_page.SCHEDULE_CHANGED
    apply.assert_not_awaited()


async def test_confirm_refuses_a_conflict_without_a_choice() -> None:
    page, _ = _page()
    plan = _plan([(RULE_A, RULE_B)])
    p_plan, p_grid, p_apply = _stored(plan)
    with p_plan, p_grid, p_apply as apply:
        missing = await page.confirm_change(NEW, frozenset(), _digest(plan))
        # a rule id that is not in a conflict is no choice
        foreign = await page.confirm_change(NEW, frozenset({77}), _digest(plan))
    assert not missing.ok and missing.message == schedule_page.CHOOSE_ALL
    assert missing.message == "Choose which rule to keep for every conflict."
    assert not foreign.ok and foreign.message == schedule_page.CHOOSE_ALL
    apply.assert_not_awaited()


async def test_confirm_refuses_when_conflicts_remain_with_the_drops() -> None:
    page, _ = _page()
    plan = _plan([(RULE_A, RULE_B)])
    left = _plan([(RULE_B, RULE_C)])

    async def planner(ctx, guild_id, new, drop_rule_ids=frozenset()):
        return left if drop_rule_ids else plan

    with (
        patch.object(ss, "plan_schedule_change", AsyncMock(side_effect=planner)),
        patch.object(ss, "load_grid", AsyncMock(return_value=OLD)),
        patch.object(ss, "apply_schedule_change", AsyncMock()) as apply,
    ):
        result = await page.confirm_change(NEW, frozenset({3}), _digest(plan))
    assert not result.ok and result.message == schedule_page.CHOOSE_ALL
    apply.assert_not_awaited()


async def test_confirm_applies_the_drops_under_the_guild_lock() -> None:
    from bot.ui.setup_wizard import guild_lock

    page, _ = _page()
    plan = _plan([(RULE_A, RULE_B)])
    held: list[bool] = []

    async def apply(ctx, guild_id, grid, drops):
        held.append(guild_lock(guild_id).locked())
        return ActionResult(True, ss.SAVED)

    p_plan, p_grid, _ = _stored(plan)
    with (
        p_plan as plan_call, p_grid,
        patch.object(ss, "apply_schedule_change", AsyncMock(side_effect=apply)) as apply_call,
    ):
        result = await page.confirm_change(NEW, frozenset({9, 77}), _digest(plan))
    assert result.ok
    assert plan_call.await_args_list[0].args == (page._ctx, 7, NEW)
    apply_call.assert_awaited_once_with(page._ctx, 7, NEW, frozenset({9}))
    assert held == [True]


async def test_three_rules_on_one_event_can_be_resolved() -> None:
    """A, B, C all conflict: pairs (A,B), (A,C), (B,C). Keeping A removes B and C;
    the (B,C) pair is then resolved by the other choices, whatever its radio says."""
    page, _ = _page()
    plan = _plan([(RULE_A, RULE_B), (RULE_A, RULE_C), (RULE_B, RULE_C)])
    for choices in ({0: "a", 1: "a", 2: "a"}, {0: "a", 1: "a", 2: "b"}, {0: "a", 1: "a"}):
        drops = schedule_page.drops_from_choices(plan, choices)
        assert drops == frozenset({9, 11})
        p_plan, p_grid, p_apply = _stored(plan)
        with p_plan, p_grid, p_apply as apply:
            result = await page.confirm_change(NEW, drops, _digest(plan))
        assert result.ok, choices
        apply.assert_awaited_once_with(page._ctx, 7, NEW, frozenset({9, 11}))
    # Resolve all keeps rule 1 only
    numbers = {3: 1, 9: 2, 11: 3}
    earlier = schedule_page.earlier_choices(plan, numbers)
    assert schedule_page.drops_from_choices(plan, earlier) == frozenset({9, 11})


async def test_confirm_refuses_without_a_server() -> None:
    ctx = SimpleNamespace(schedule_service=AsyncMock(), db=object())
    page = SchedulePageService(ctx, SimpleNamespace(guilds=[]))
    result = await page.confirm_change(GridSettings(True, 7, None, 6), frozenset(), "x")
    assert not result.ok and result.message == schedule_page.NOT_READY


async def test_preview_change_passes_the_grid() -> None:
    page, _ = _page()
    plan = _plan()
    with patch.object(ss, "plan_schedule_change", AsyncMock(return_value=plan)) as call:
        assert await page.preview_change(NEW) is plan
    call.assert_awaited_once_with(page._ctx, 7, NEW)


def test_drops_from_choices_and_earlier_rule() -> None:
    plan = _plan([(RULE_A, RULE_B), (RULE_B, RULE_C)])
    # keep_0=a drops rule 9; keep_1=b drops rule 9 again; a missing choice drops nothing
    assert schedule_page.drops_from_choices(plan, {0: "a", 1: "b"}) == frozenset({9})
    assert schedule_page.drops_from_choices(plan, {1: "a"}) == frozenset({11})
    assert schedule_page.drops_from_choices(plan, {0: "x", 5: "a"}) == frozenset()
    # the earlier rule is the lower number shown on the page, not the first of the pair
    numbers = {3: 2, 9: 1, 11: 3}
    assert schedule_page.earlier_choices(plan, numbers) == {0: "b", 1: "a"}
    # a chain A-B, B-C kept greedily by number: rule 1 (id 3) kept, 9 dropped, 11 kept
    chain = schedule_page.earlier_choices(plan, {3: 1, 9: 2, 11: 3})
    assert schedule_page.drops_from_choices(plan, chain) == frozenset({9})


async def test_preview_failure_becomes_a_refusal() -> None:
    page, _ = _page()
    with patch.object(ss, "plan_schedule_change", AsyncMock(side_effect=RuntimeError)):
        plan = await page.preview_change(GridSettings(True, 14, None, 6))
    assert plan.refusal == ss.SAVE_FAILED


@pytest.mark.parametrize("action", ["add", "edit", "remove"])
async def test_rule_writes_wait_for_the_schedule_change_lock(action, monkeypatch) -> None:
    import asyncio

    from bot.ui import setup_wizard
    from bot.ui.setup_wizard import guild_lock

    monkeypatch.setattr(setup_wizard, "_guild_locks", {})  # a lock per test event loop
    page, schedule = _page()
    schedule.add_rule.return_value = RULE
    schedule.edit_rule.return_value = RULE
    schedule.remove_rule.return_value = True
    schedule.upcoming_dates.return_value = []
    calls = {
        "add": lambda: page.add_rule("location", "Hall B", "2", DAY.isoformat()),
        "edit": lambda: page.edit_rule(3, "location", "Hall B", "2", DAY.isoformat()),
        "remove": lambda: page.remove_rule(3),
    }
    write = getattr(schedule, f"{action}_rule")
    async with guild_lock(7):  # a schedule change being applied
        task = asyncio.create_task(calls[action]())
        await asyncio.sleep(0.01)
        write.assert_not_called()
    assert (await task).ok
    write.assert_awaited_once()


async def test_clean_old_switch_cleans_once_when_switched_on(monkeypatch) -> None:
    from bot.services import lineup

    values: dict[str, str] = {}

    async def get_value(db, guild_id, key):
        return values.get(key)

    async def set_value(db, guild_id, key, value):
        values[key] = value

    monkeypatch.setattr(lineup, "get_value", get_value)
    monkeypatch.setattr(lineup, "set_value", set_value)
    monkeypatch.setattr(lineup, "delete_value", AsyncMock())
    page, _ = _page()
    cleaner = SimpleNamespace(calls=0)
    cleaner.schedule_clean = lambda: setattr(cleaner, "calls", cleaner.calls + 1)
    page._ctx.lineup_service = cleaner
    first = await page.set_clean_old(True)
    assert first.ok and first.change is not None
    assert (first.change.old, first.change.new) == ("off", "on") and cleaner.calls == 1
    again = await page.set_clean_old(True)
    assert again.ok and again.change is None and cleaner.calls == 1
    off = await page.set_clean_old(False)
    assert off.message == schedule_page.CLEAN_OFF and values[lineup.CLEAN_KEY] == "false"
    assert cleaner.calls == 1
