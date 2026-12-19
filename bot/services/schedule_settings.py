"""Schedule settings shared by /setup and the admin page: the grid (switch, interval,
first date, future events), moving the rules onto a new grid and storing it all.

Rule numbers are positions (from 1) in the rule list: `db_rules.list_rules` order for
stored rules (as the schedule page shows them), the draft order in the wizard. Of two
conflicting rules the one with the lower number is "earlier".

`bot.services.event_replenish` and `bot.ui.setup_rules` are imported where used:
they lead back to `bot.ui.setup_options`, which reads the limits defined here.
"""
from __future__ import annotations

import dataclasses
import datetime
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from bot.db import config as db_config
from bot.db import schedule_rules as db_rules
from bot.results import ActionResult
from bot.services.event_names import default_name
from bot.services.schedule_rules import Field, Rule, reanchor
from bot.timezone import local_today
from bot.ui import texts

if TYPE_CHECKING:
    from bot.context import BotContext
    from bot.services.schedule import ScheduleDate

logger = logging.getLogger(__name__)

# Limits of the schedule values (the wizard's value steps and the admin page).
MAX_INTERVAL_DAYS = 365
MAX_LOOKAHEAD = 52
DEFAULT_INTERVAL_DAYS = 7
DEFAULT_LOOKAHEAD = 6

ENABLED_KEY = "event_schedule_enabled"
INTERVAL_KEY = "event_interval_days"
FIRST_DATE_KEY = "first_event_date"
LOOKAHEAD_KEY = "event_lookahead_count"

# Projected dates looked at to find the first date of a new grid (doubled up to the max).
ORIGIN_WINDOW = 32
ORIGIN_WINDOW_MAX = 1024

SAVED = "The schedule settings are saved."
SAVE_FAILED = "Could not save the schedule settings. Nothing was changed. Try again."
SAVED_EVENTS_LATER = (
    "Saved. New events could not be created right now and will be created later."
)


@dataclass(frozen=True)
class GridSettings:
    enabled: bool
    interval_days: int
    first_date: datetime.date | None  # None: as soon as the interval allows
    lookahead: int


@dataclass(frozen=True)
class SchedulePlan:
    grid_changed: bool
    moves: list[tuple[Rule, Rule]]  # (stored rule, re-anchored rule), moved rules only
    conflicts: list[tuple[Rule, Rule]]  # re-anchored (earlier, later) rule pairs
    new_events: int  # events replenish would create right after applying
    refusal: str | None  # the change cannot be applied (nothing to confirm)
    # upcoming scheduled events whose dates are not on the new grid (they stay as they are)
    off_grid_events: list[ScheduleDate] = field(default_factory=list)


# --- reading and checking the grid ------------------------------------------------


def _stored_int(raw: str | None, default: int) -> int:
    try:
        value = int(raw) if raw is not None else default
    except ValueError:
        return default
    return value if value >= 1 else default


async def load_grid(db: Any, guild_id: int) -> GridSettings:
    """The stored grid; a missing or invalid value gives its default, a first date
    before today counts as "as soon as the interval allows"."""
    from bot.services.event_replenish import parse_first_date, schedule_enabled

    return GridSettings(
        enabled=schedule_enabled(await db_config.get_value(db, guild_id, ENABLED_KEY)),
        interval_days=_stored_int(
            await db_config.get_value(db, guild_id, INTERVAL_KEY), DEFAULT_INTERVAL_DAYS
        ),
        first_date=parse_first_date(
            await db_config.get_value(db, guild_id, FIRST_DATE_KEY), local_today()
        ),
        lookahead=_stored_int(
            await db_config.get_value(db, guild_id, LOOKAHEAD_KEY), DEFAULT_LOOKAHEAD
        ),
    )


def validate_grid(
    interval_days: str, lookahead: str, first_date_text: str, *, enabled: bool = True
) -> GridSettings | str:
    """Check typed values with the wizard's rules and texts: the grid, or the error
    texts (one per line). An empty first date means "as soon as the interval allows"."""
    from bot.ui.setup_options import parse_choice

    found: dict[str, Any] = {}
    errors: list[str] = []
    for key, raw in (
        (INTERVAL_KEY, interval_days),
        (FIRST_DATE_KEY, first_date_text),
        (LOOKAHEAD_KEY, lookahead),
    ):
        update, problems = parse_choice(key, str(raw or ""))
        found.update(update)
        errors.extend(problems)
    if errors:
        return "\n".join(errors)
    first = found[FIRST_DATE_KEY]
    return GridSettings(
        enabled=enabled,
        interval_days=found[INTERVAL_KEY],
        first_date=datetime.date.fromisoformat(first) if first else None,
        lookahead=found[LOOKAHEAD_KEY],
    )


def grid_differs(old: GridSettings, new: GridSettings) -> bool:
    """Whether the interval or the first date differ (the rules must move)."""
    return old.interval_days != new.interval_days or old.first_date != new.first_date


def rule_numbers(rules: Sequence[Rule]) -> dict[int, int]:
    """Stored rule id -> number shown for it (position from 1 in `rules`)."""
    return {r.id: i for i, r in enumerate(rules, 1) if r.id is not None}


# --- moving rules onto a grid ------------------------------------------------------


async def _grid_start(
    ctx: BotContext, guild_id: int, interval_days: int, first_date: datetime.date | None
) -> tuple[datetime.date | None, list[ScheduleDate]]:
    """(the first projected date on the given grid, the upcoming events before it);
    (None, []) without a schedule service or when no projected date is found."""
    service = ctx.schedule_service
    if service is None:
        return None, []
    count = ORIGIN_WINDOW
    while count <= ORIGIN_WINDOW_MAX:
        dates = await service.upcoming_dates(
            guild_id, count, interval_days=interval_days, first_date=first_date
        )
        projected = next((d.date for d in dates if d.event is None), None)
        if projected is not None or len(dates) < count:
            events = [d for d in dates if d.event is not None]
            if projected is not None:
                events = [d for d in events if d.date < projected]
            return projected, events
        count *= 2
    return None, []


async def grid_origin(
    ctx: BotContext, guild_id: int, interval_days: int, first_date: datetime.date | None
) -> datetime.date | None:
    """The first date replenish will create on the given grid: the first projected
    date after the existing upcoming events (None without a schedule service)."""
    origin, _ = await _grid_start(ctx, guild_id, interval_days, first_date)
    return origin


async def off_grid_events(
    ctx: BotContext, guild_id: int, grid: GridSettings
) -> list[ScheduleDate]:
    """Upcoming scheduled events whose dates are not on `grid` (origin + n * interval);
    empty when the origin is unknown."""
    origin, events = await _grid_start(ctx, guild_id, grid.interval_days, grid.first_date)
    if origin is None:
        return []
    step = max(1, grid.interval_days)
    return [d for d in events if (origin - d.date).days % step]


async def reanchor_rules(
    ctx: BotContext,
    guild_id: int,
    rules: list[Rule],
    grid: GridSettings,
    grid_changed: bool,
) -> tuple[list[tuple[Rule, Rule]] | None, str | None]:
    """(old rule, rule to store) per rule: moved onto the grid when it changed.
    (None, refusal) when the new grid is unknown."""
    if not rules or not grid_changed:
        return [(r, r) for r in rules], None
    origin = await grid_origin(ctx, guild_id, grid.interval_days, grid.first_date)
    if origin is None:
        return None, texts.SETUP_RULES_NO_GRID
    return [
        (r, dataclasses.replace(r, anchor=reanchor(r.anchor, origin, grid.interval_days)))
        for r in rules
    ], None


def _conflicts(
    numbered: Sequence[tuple[int, Rule]], interval_days: int
) -> list[tuple[tuple[int, Rule], tuple[int, Rule]]]:
    """Pairs ((number, rule), (number, rule)) of rules that can hit one date, the lower
    number first (`setup_rules.conflict_pairs` on the numbers)."""
    from bot.ui import setup_rules

    by_number = dict(numbered)
    pairs = setup_rules.conflict_pairs(
        [dataclasses.replace(r, id=n) for n, r in numbered], interval_days
    )
    return [
        ((a.id, by_number[a.id]), (b.id, by_number[b.id]))  # type: ignore[index]
        for a, b in pairs
    ]


def _conflict_text(
    pairs: list[tuple[tuple[int, Rule], tuple[int, Rule]]], name: str
) -> str:
    def summary(rule: Rule) -> str:
        from bot.ui import setup_rules

        label = texts.schedule_date_label(name, rule.anchor)
        return setup_rules.rule_summary(rule, label)

    return texts.setup_rules_save_conflict(
        [(na, summary(a), nb, summary(b)) for (na, a), (nb, b) in pairs]
    )


async def prepare_rules(
    ctx: BotContext,
    guild_id: int,
    rules: list[Rule],
    grid: GridSettings,
    grid_changed: bool,
) -> tuple[list[Rule] | None, str | None]:
    """The rules to store: (rules, None), (None, None) when nothing changes (schedule
    off and the grid unchanged: stored rules and defaults stay) or (None, refusal text)
    when the new grid is unknown or two rules would hit the same event. Rule numbers
    in the refusal are positions in `rules`."""
    if not grid.enabled and not grid_changed:
        return None, None
    moved, refusal = await reanchor_rules(ctx, guild_id, rules, grid, grid_changed)
    if moved is None:
        return None, refusal
    new = [r for _, r in moved]
    pairs = _conflicts(list(enumerate(new, 1)), grid.interval_days)
    if not pairs:
        return new, None
    assert ctx.db is not None
    return None, _conflict_text(pairs, await default_name(ctx.db, guild_id))


def defaults_from(values: Mapping[str, Any]) -> dict[Field, str | None]:
    """The default genre and location among `values` (config key -> text, empty for
    none); a missing key is left out, so that stored default stays."""
    keys: tuple[tuple[Field, str], ...] = (
        ("genre", "default_genre"),
        ("location", "default_location"),
    )
    return {field: values[key] or None for field, key in keys if key in values}


async def store_schedule(
    db: Any,
    guild_id: int,
    rules: list[Rule] | None,
    defaults: dict[Field, str | None],
    config: dict[str, str] | None = None,
) -> None:
    """Store rules (None: leave them), the defaults given and the config keys given,
    in one transaction (`db_rules.save_schedule`)."""
    # The `config` branch exists for the setup wizard's save, which passes the schedule
    # config keys along with the rules and defaults; other callers pass only the first
    # three arguments.
    if config:
        await db_rules.save_schedule(db, guild_id, rules, defaults, config=config)
    else:
        await db_rules.save_schedule(db, guild_id, rules, defaults)


# --- the admin page: plan, then apply ------------------------------------------------


async def _new_event_count(ctx: BotContext, guild_id: int, grid: GridSettings) -> int:
    """Events replenish would create on `grid` now (projected dates among the first
    `lookahead` dates); 0 with the schedule off or without a schedule service."""
    service = ctx.schedule_service
    if not grid.enabled or service is None:
        return 0
    dates = await service.upcoming_dates(
        guild_id, grid.lookahead, interval_days=grid.interval_days, first_date=grid.first_date
    )
    return sum(1 for d in dates if d.event is None)


async def _remaining(
    ctx: BotContext, guild_id: int, new: GridSettings, drop_rule_ids: frozenset[int]
) -> tuple[bool, list[tuple[int, Rule, Rule]] | None, str | None]:
    """(grid changed, [(number, stored rule, rule to store)] for the rules not dropped,
    refusal). Numbers are positions in the stored list, as the schedule page shows."""
    db = ctx.db
    assert db is not None
    changed = grid_differs(await load_grid(db, guild_id), new)
    stored = await db_rules.list_rules(db, guild_id)
    kept = [(n, r) for n, r in enumerate(stored, 1) if r.id not in drop_rule_ids]
    moved, refusal = await reanchor_rules(ctx, guild_id, [r for _, r in kept], new, changed)
    if moved is None:
        return changed, None, refusal
    return changed, [(n, old, r) for (n, _), (old, r) in zip(kept, moved, strict=True)], None


async def plan_schedule_change(
    ctx: BotContext,
    guild_id: int,
    new: GridSettings,
    drop_rule_ids: frozenset[int] = frozenset(),
) -> SchedulePlan:
    """What applying `new` would do; stores nothing. Rules in `drop_rule_ids` are left
    out (removed on apply), so the conflicts are those that remain."""
    changed, rows, refusal = await _remaining(ctx, guild_id, new, drop_rule_ids)
    if rows is None:
        return SchedulePlan(changed, [], [], 0, refusal)
    moves = [(old, r) for _, old, r in rows if old.anchor != r.anchor]
    conflicts: list[tuple[Rule, Rule]] = []
    if new.enabled or changed:
        pairs = _conflicts([(n, r) for n, _, r in rows], new.interval_days)
        conflicts = [(a, b) for (_, a), (_, b) in pairs]
    new_events = await _new_event_count(ctx, guild_id, new)
    off_grid = await off_grid_events(ctx, guild_id, new) if changed else []
    return SchedulePlan(changed, moves, conflicts, new_events, None, off_grid)


def _config_values(new: GridSettings) -> dict[str, str]:
    return {
        ENABLED_KEY: "true" if new.enabled else "false",
        INTERVAL_KEY: str(new.interval_days),
        FIRST_DATE_KEY: new.first_date.isoformat() if new.first_date else "",
        LOOKAHEAD_KEY: str(new.lookahead),
    }


async def apply_schedule_change(
    ctx: BotContext,
    guild_id: int,
    new: GridSettings,
    drop_rule_ids: frozenset[int],
) -> ActionResult:
    """Remove the dropped rules, store the others re-anchored and the four grid keys
    (one transaction), then create the missing events (if that fails, the result is
    still ok, with `SAVED_EVENTS_LATER`). Refuses, storing nothing, when
    the new grid is unknown or rules that remain would hit the same event.

    Rules are stored when the schedule is on, the grid changed or a rule is dropped
    (as /setup: schedule off with the grid unchanged leaves the rules alone). The
    default genre and location are kept.
    """
    from bot.services import event_replenish

    changed, rows, refusal = await _remaining(ctx, guild_id, new, drop_rule_ids)
    if rows is None:
        return ActionResult(False, refusal or SAVE_FAILED)
    check = new.enabled or changed
    if check:
        pairs = _conflicts([(n, r) for n, _, r in rows], new.interval_days)
        if pairs:
            assert ctx.db is not None
            return ActionResult(
                False, _conflict_text(pairs, await default_name(ctx.db, guild_id))
            )
    store = check or bool(drop_rule_ids)
    rules = [r for _, _, r in rows] if store else None
    try:
        await store_schedule(ctx.db, guild_id, rules, {}, _config_values(new))
    except Exception:
        logger.exception("Saving the schedule settings failed")
        return ActionResult(False, SAVE_FAILED)
    try:
        created = await event_replenish.replenish_events(ctx, guild_id)
    except Exception:
        logger.exception("Creating events after a schedule change failed")
        return ActionResult(True, SAVED_EVENTS_LATER)
    return ActionResult(True, _saved(created))


def _saved(created: int) -> str:
    if not created:
        return SAVED
    noun = "event was" if created == 1 else "events were"
    return f"{SAVED} {created} new {noun} created."
