"""Tests for bot/web/schedule_page.py (parsing, messages, apply scope)."""
import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bot.results import ActionResult
from bot.services import schedule_settings as ss
from bot.services.schedule import PendingChange, RuleConflict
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
    result = await page.set_event("u", "x" * 41, "", "")
    assert not result.ok and result.message == texts.GENRE_TOO_LONG


async def test_unchanged_form_fields_are_not_sent() -> None:
    from bot.services.schedule import UNSET

    page, schedule = _page()
    stored = make_event(page_id="u", genre="Techno", location="Club", notes="Old")
    page.get_event = AsyncMock(return_value=stored)
    schedule.set_event_values.return_value = stored
    assert (await page.set_event("u", " Techno ", "Club", "New")).ok
    schedule.set_event_values.assert_awaited_once_with(
        7, "u", genre=UNSET, location=UNSET, note="New"
    )


async def test_fields_left_as_shown_stay_untouched_when_stored_changed() -> None:
    from bot.services.schedule import UNSET

    page, schedule = _page()
    # A rule apply changed the stored genre after the form was shown
    stored = make_event(page_id="u", genre="House", location="Club", notes="Old")
    page.get_event = AsyncMock(return_value=stored)
    schedule.set_event_values.return_value = stored
    shown = {"genre": "Techno", "location": "Club", "note": "Old"}
    assert (await page.set_event("u", "Techno", "Club", "New", shown)).ok
    schedule.set_event_values.assert_awaited_once_with(
        7, "u", genre=UNSET, location=UNSET, note="New"
    )


async def test_missing_event_is_refused_before_the_service() -> None:
    page, schedule = _page()
    page.get_event = AsyncMock(return_value=None)
    result = await page.set_event("u", "a", "b", "c")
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
    assert not (await page.set_defaults("a", "b")).ok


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


def test_plan_digest_is_stable_and_follows_the_effects() -> None:
    moved = (RULE_A, Rule(3, "location", "Hall B", 2, DAY + datetime.timedelta(7)))
    one = _plan([(RULE_A, RULE_B)], [moved])
    same = _plan([(RULE_A, RULE_B)], [moved])
    assert schedule_page.plan_digest(one) == schedule_page.plan_digest(same)
    assert len(schedule_page.plan_digest(one)) >= 32
    for other in (
        _plan([(RULE_A, RULE_B)], [moved], new_events=3),
        _plan([], [moved]),
        _plan([(RULE_A, RULE_B)], []),
    ):
        assert schedule_page.plan_digest(other) != schedule_page.plan_digest(one)


async def test_confirm_with_a_stale_digest_stores_nothing() -> None:
    page, _ = _page()
    plan = _plan([(RULE_A, RULE_B)])
    with (
        patch.object(ss, "plan_schedule_change", AsyncMock(return_value=plan)),
        patch.object(ss, "apply_schedule_change", AsyncMock()) as apply,
    ):
        result = await page.confirm_change(GridSettings(True, 14, None, 6), frozenset({9}), "x")
    assert not result.ok and result.message == schedule_page.SCHEDULE_CHANGED
    assert result.message == "The schedule changed in the meantime. Please review again."
    apply.assert_not_awaited()


async def test_confirm_refuses_a_conflict_without_a_choice() -> None:
    page, _ = _page()
    plan = _plan([(RULE_A, RULE_B)])
    digest = schedule_page.plan_digest(plan)
    with (
        patch.object(ss, "plan_schedule_change", AsyncMock(return_value=plan)),
        patch.object(ss, "apply_schedule_change", AsyncMock()) as apply,
    ):
        missing = await page.confirm_change(GridSettings(True, 14, None, 6), frozenset(), digest)
        # a rule id that is not in a conflict is no choice
        foreign = await page.confirm_change(
            GridSettings(True, 14, None, 6), frozenset({77}), digest
        )
    assert not missing.ok and missing.message == schedule_page.CHOOSE_ALL
    assert not foreign.ok and foreign.message == schedule_page.CHOOSE_ALL
    apply.assert_not_awaited()


async def test_confirm_applies_the_drops_under_the_guild_lock() -> None:
    from bot.ui.setup_wizard import guild_lock

    page, _ = _page()
    new = GridSettings(True, 14, None, 6)
    plan = _plan([(RULE_A, RULE_B)])
    held: list[bool] = []

    async def apply(ctx, guild_id, grid, drops):
        held.append(guild_lock(guild_id).locked())
        return ActionResult(True, ss.SAVED)

    with (
        patch.object(ss, "plan_schedule_change", AsyncMock(return_value=plan)) as plan_call,
        patch.object(ss, "apply_schedule_change", AsyncMock(side_effect=apply)) as apply_call,
    ):
        result = await page.confirm_change(
            new, frozenset({9, 77}), schedule_page.plan_digest(plan)
        )
    assert result.ok
    plan_call.assert_awaited_once_with(page._ctx, 7, new)
    apply_call.assert_awaited_once_with(page._ctx, 7, new, frozenset({9}))
    assert held == [True]


async def test_confirm_refuses_without_a_server() -> None:
    ctx = SimpleNamespace(schedule_service=AsyncMock(), db=object())
    page = SchedulePageService(ctx, SimpleNamespace(guilds=[]))
    result = await page.confirm_change(GridSettings(True, 7, None, 6), frozenset(), "x")
    assert not result.ok and result.message == schedule_page.NOT_READY


async def test_preview_change_passes_the_grid() -> None:
    page, _ = _page()
    new = GridSettings(True, 14, None, 6)
    plan = _plan()
    with patch.object(ss, "plan_schedule_change", AsyncMock(return_value=plan)) as call:
        assert await page.preview_change(new) is plan
    call.assert_awaited_once_with(page._ctx, 7, new)


def test_drops_from_choices_and_earlier_rule() -> None:
    plan = _plan([(RULE_A, RULE_B), (RULE_B, Rule(11, "genre", "House", 1, DAY))])
    # keep_0=a drops rule 9; keep_1=b drops rule 9 again; a missing choice drops nothing
    assert schedule_page.drops_from_choices(plan, {0: "a", 1: "b"}) == frozenset({9})
    assert schedule_page.drops_from_choices(plan, {1: "a"}) == frozenset({11})
    assert schedule_page.drops_from_choices(plan, {0: "x", 5: "a"}) == frozenset()
    # the earlier rule is the lower number shown on the page, not the first of the pair
    numbers = {3: 2, 9: 1, 11: 3}
    assert schedule_page.earlier_choices(plan, numbers) == {0: "b", 1: "a"}


async def test_confirm_refuses_a_rule_kept_in_one_conflict_and_removed_in_another() -> None:
    page, _ = _page()
    rule_c = Rule(11, "genre", "House", 1, DAY)
    # keep 9 over 3 (drop 3) and keep 3 over 11 (drop 11): 3 is kept and removed
    plan = _plan([(RULE_A, RULE_B), (RULE_A, rule_c)])
    with (
        patch.object(ss, "plan_schedule_change", AsyncMock(return_value=plan)),
        patch.object(ss, "apply_schedule_change", AsyncMock()) as apply,
    ):
        result = await page.confirm_change(
            GridSettings(True, 14, None, 6), frozenset({3, 11}), schedule_page.plan_digest(plan)
        )
    assert not result.ok and result.message == schedule_page.KEPT_AND_REMOVED
    apply.assert_not_awaited()


async def test_preview_failure_becomes_a_refusal() -> None:
    page, _ = _page()
    with patch.object(ss, "plan_schedule_change", AsyncMock(side_effect=RuntimeError)):
        plan = await page.preview_change(GridSettings(True, 14, None, 6))
    assert plan.refusal == ss.SAVE_FAILED
