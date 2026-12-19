"""Data service for the schedule page of the admin page (defaults, rules, event values).

A thin layer over ``ScheduleService``: it finds the guild, parses form text and turns the
service errors into the texts the Discord commands use. Nothing here awaits Notion.
"""
from __future__ import annotations

import dataclasses
import datetime
import hashlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from bot.db import events as db_events
from bot.db import posters as db_posters
from bot.db import schedule_rules as db_rules
from bot.guild import home_guild_id
from bot.results import ActionResult, Change, field_change, settings_change
from bot.services import poster_settings, schedule_settings
from bot.services.event_names import default_name
from bot.services.history import read_quietly
from bot.services.lineup import clean_old_enabled, set_clean_old
from bot.services.schedule import (
    APPLY_FIELDS,
    FIELDS,
    UNSET,
    RuleConflict,
    ScheduleDate,
    clean_value,
    date_label,
    date_labels,
)
from bot.services.schedule_rules import Rule
from bot.services.schedule_settings import GridSettings, SchedulePlan
from bot.ui import texts
from bot.ui.setup_wizard import guild_lock

logger = logging.getLogger(__name__)

NOT_READY = "The bot is not on a server yet, so there is no schedule."
NO_EVENT = texts.EDIT_EVENT_NOT_FOUND
SAVE_FAILED = "Could not save the change. Try again."
BAD_FIELD = "Choose genre or location."
ANCHORS = 25
SHOWN_EVENTS = 10
CLEAN_ON = (
    "Saved. Only the newest lineup update stays in the DJ channel; older ones are being deleted."
)
CLEAN_OFF = "Saved. Old lineup updates stay in the DJ channel."
SCHEDULE_CHANGED = "The schedule changed in the meantime. Please review again."
CHOOSE_ALL = "Choose which rule to keep for every conflict."


@dataclass(frozen=True)
class RuleView:
    rule: Rule
    label: str


@dataclass(frozen=True)
class ScheduleOverview:
    enabled: bool
    interval_days: int
    first_date: str | None
    lookahead: int
    defaults: dict[str, str]
    rules: list[RuleView]
    dates: list[ScheduleDate]  # the upcoming events shown in the table
    anchors: list[ScheduleDate]  # the dates a rule can start on
    pending: int
    clean_old: bool = False  # only the newest lineup post stays in the DJ channel


@dataclass(frozen=True)
class PendingView:
    uid: str
    field: str
    text: str
    new_review: bool = False  # a rename that makes a new poster, which needs a review


def pick_key(uid: str, field: str) -> str:
    return f"{uid}:{field}"


def parse_pick(raw: str) -> tuple[str, str] | None:
    uid, _, field = raw.rpartition(":")
    return (uid, field) if uid and field in APPLY_FIELDS else None


def _grid_key(grid: GridSettings | None) -> str:
    if grid is None:
        return "none"
    first = grid.first_date.isoformat() if grid.first_date else ""
    return f"{grid.enabled}|{grid.interval_days}|{first}|{grid.lookahead}"


def plan_digest(plan: SchedulePlan, old: GridSettings | None, new: GridSettings) -> str:
    """A stable hash of what applying would do: the stored grid (``old``), the new one,
    the moved rules, the conflicts, the number of new events and the events left off
    the new grid. The confirmation step
    sends it back; a different one at apply time means the data changed after the
    admin reviewed it."""

    def rule(r: Rule) -> str:
        return f"{r.id}|{r.field}|{r.value}|{r.every}|{r.anchor.isoformat()}"

    parts = [f"old={_grid_key(old)}", f"grid={_grid_key(new)}"]
    parts += [f"changed={plan.grid_changed}", f"new={plan.new_events}"]
    parts += [f"move={rule(old)}>{new.anchor.isoformat()}" for old, new in plan.moves]
    parts += [f"conflict={rule(a)}~{rule(b)}" for a, b in plan.conflicts]
    parts += [
        f"off={d.date.isoformat()}|{d.event.page_id if d.event else ''}"
        for d in plan.off_grid_events
    ]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def drops_from_choices(plan: SchedulePlan, choices: Mapping[int, str]) -> frozenset[int]:
    """The rule ids removed by the choices (conflict index -> "a" keeps the first rule
    of the pair, "b" the second); unknown indexes and values choose nothing."""
    drops: set[int] = set()
    for index, (a, b) in enumerate(plan.conflicts):
        removed = {"a": b, "b": a}.get(choices.get(index, ""))
        if removed is not None and removed.id is not None:
            drops.add(removed.id)
    return frozenset(drops)


def earlier_choices(plan: SchedulePlan, numbers: Mapping[int, int]) -> dict[int, str]:
    """"Resolve all: keep the earlier rule": going through the rules by the number shown
    on the page (`schedule_settings.rule_numbers`), a rule is kept unless it conflicts
    with a rule already kept. Per conflict the choice that keeps the kept rule (when
    both are removed by other conflicts, the earlier one is named)."""

    def number(rule: Rule) -> tuple[int, int]:
        return (numbers.get(rule.id, 0) if rule.id is not None else 0, rule.id or 0)

    rules = {r.id: r for pair in plan.conflicts for r in pair}
    against: dict[int | None, set[int | None]] = {}
    for a, b in plan.conflicts:
        against.setdefault(a.id, set()).add(b.id)
        against.setdefault(b.id, set()).add(a.id)
    kept: set[int | None] = set()
    for rule in sorted(rules.values(), key=number):
        if not against[rule.id] & kept:
            kept.add(rule.id)
    choices: dict[int, str] = {}
    for i, (a, b) in enumerate(plan.conflicts):
        if a.id in kept:
            choices[i] = "a"
        elif b.id in kept:
            choices[i] = "b"
        else:
            choices[i] = "a" if number(a) <= number(b) else "b"
    return choices


def grid_change(old: GridSettings | None, new: GridSettings, removed: int) -> Change | None:
    """The admin history entry of a schedule change: the grid values that changed and
    how many rules it removed; None when it changed nothing. Without the old grid (it
    could not be read) the entry has no values."""
    if old is None:
        return Change("changed the schedule settings", count=removed or None)

    def first(day: datetime.date | None) -> str:
        return day.isoformat() if day else "as soon as the interval allows"

    change = settings_change([
        ("the schedule switch", old.enabled, new.enabled),
        ("the event interval", f"{old.interval_days} days", f"{new.interval_days} days"),
        ("the first event date", first(old.first_date), first(new.first_date)),
        ("the future events kept ready", old.lookahead, new.lookahead),
    ])
    if not removed:
        return change
    rules = f"removed {removed} rule{'s' if removed != 1 else ''}"
    if change is None:
        return Change(rules, count=removed)
    return dataclasses.replace(change, summary=f"{change.summary} and {rules}", count=removed)


def _changed(submitted: str, stored: str | None) -> str | None:
    """The submitted value, or UNSET when it equals the stored one (both stripped)."""
    return UNSET if submitted.strip() == (stored or "").strip() else submitted


class SchedulePageService:
    def __init__(self, ctx: Any, bot: Any) -> None:
        self._ctx = ctx
        self._bot = bot

    def _guild_id(self) -> int | None:
        if self._ctx.schedule_service is None or self._ctx.db is None:
            return None
        return home_guild_id(self._bot)

    @property
    def _service(self) -> Any:
        return self._ctx.schedule_service

    async def _labels(self, guild_id: int) -> tuple[list[ScheduleDate], dict[datetime.date, str]]:
        dates = await self._service.upcoming_dates(guild_id, ANCHORS)
        return dates, date_labels(dates)

    @staticmethod
    def _label(labels: dict[datetime.date, str], day: datetime.date) -> str:
        return date_label(labels, day)

    async def overview(self) -> ScheduleOverview | None:
        guild_id = self._guild_id()
        if guild_id is None:
            return None
        db = self._ctx.db
        # The values /setup and the Schedule tile compare against (a first date before
        # today is shown empty: "as soon as the interval allows")
        grid = await schedule_settings.load_grid(db, guild_id)
        dates, labels = await self._labels(guild_id)
        rules = await db_rules.list_rules(db, guild_id)
        defaults = {"name": await default_name(db, guild_id)}
        for field in FIELDS:
            value = await db_rules.get_default(db, guild_id, field)
            if value:
                defaults[field] = value
        return ScheduleOverview(
            enabled=grid.enabled,
            interval_days=grid.interval_days,
            first_date=grid.first_date.isoformat() if grid.first_date else None,
            lookahead=grid.lookahead,
            defaults=defaults,
            rules=[RuleView(r, self._label(labels, r.anchor)) for r in rules],
            dates=dates[:SHOWN_EVENTS],
            anchors=dates,
            pending=len(await self._service.pending_changes(guild_id)),
            clean_old=await clean_old_enabled(db, guild_id),
        )

    async def set_clean_old(self, on: bool) -> ActionResult:
        """Switch "clean old messages" of the DJ channel; on cleans up right away."""
        guild_id = self._guild_id()
        if guild_id is None:
            return ActionResult(False, NOT_READY)
        db = self._ctx.db
        try:
            was = await clean_old_enabled(db, guild_id)
            if was != on:
                await set_clean_old(db, guild_id, on)
        except Exception:
            logger.exception("Saving the lineup clean switch failed")
            return ActionResult(False, SAVE_FAILED)
        if on and not was and self._ctx.lineup_service is not None:
            self._ctx.lineup_service.schedule_clean()
        change = settings_change([("the clean old lineup messages switch", was, on)])
        return ActionResult(True, CLEAN_ON if on else CLEAN_OFF, change=change)

    async def has_pending(self) -> bool:
        guild_id = self._guild_id()
        return guild_id is not None and bool(await self._service.pending_changes(guild_id))

    # --- schedule settings (the Schedule tile) ---

    @staticmethod
    def parse_settings(raw: Mapping[str, str]) -> tuple[GridSettings | None, str | None]:
        """The tile's form: the switch (on when ``enabled`` is present), the interval,
        the first date (empty: as soon as the interval allows) and the future events
        kept ready. (grid, None) or (None, the /setup error texts)."""
        checked = schedule_settings.validate_grid(
            raw.get("interval", ""),
            raw.get("lookahead", ""),
            raw.get("first_date", ""),
            enabled="enabled" in raw,
        )
        if isinstance(checked, str):
            return None, checked
        return checked, None

    async def change_context(self) -> tuple[GridSettings, dict[int, int]] | None:
        """(the stored grid, rule id -> number shown) for the confirmation step."""
        guild_id = self._guild_id()
        if guild_id is None:
            return None
        db = self._ctx.db
        grid = await schedule_settings.load_grid(db, guild_id)
        return grid, schedule_settings.rule_numbers(await db_rules.list_rules(db, guild_id))

    async def preview_change(self, new: GridSettings) -> SchedulePlan:
        """What saving ``new`` would do; stores nothing."""
        guild_id = self._guild_id()
        if guild_id is None:
            return SchedulePlan(False, [], [], 0, NOT_READY)
        try:
            return await schedule_settings.plan_schedule_change(self._ctx, guild_id, new)
        except Exception:
            logger.exception("Checking the schedule change failed")
            return SchedulePlan(False, [], [], 0, schedule_settings.SAVE_FAILED)

    async def _check_change(
        self, guild_id: int, new: GridSettings, drops: frozenset[int], digest: str
    ) -> tuple[str | None, frozenset[int]]:
        """(refusal or None, the rules to remove) for ``confirm_change``."""
        ctx = self._ctx
        plan = await schedule_settings.plan_schedule_change(ctx, guild_id, new)
        if plan.refusal:
            return plan.refusal, frozenset()
        old = await schedule_settings.load_grid(ctx.db, guild_id)
        if plan_digest(plan, old, new) != digest:
            return SCHEDULE_CHANGED, frozenset()
        in_conflict = {r.id for pair in plan.conflicts for r in pair}
        chosen = frozenset(d for d in drops if d in in_conflict)
        # A conflict is resolved when at least one of its rules is removed (also by the
        # choice of another conflict); none may remain with the chosen rules removed.
        if any(a.id not in chosen and b.id not in chosen for a, b in plan.conflicts):
            return CHOOSE_ALL, chosen
        if chosen:
            rest = await schedule_settings.plan_schedule_change(ctx, guild_id, new, chosen)
            if rest.refusal or rest.conflicts:
                return rest.refusal or CHOOSE_ALL, chosen
        return None, chosen

    async def confirm_change(
        self, new: GridSettings, drops: frozenset[int], digest: str
    ) -> ActionResult:
        """Save ``new``, removing the rules in ``drops``. Under the guild lock of /setup
        the plan is computed again; nothing is stored when it differs from the one the
        admin confirmed (``digest``) or a conflict has no choice."""
        guild_id = self._guild_id()
        if guild_id is None:
            return ActionResult(False, NOT_READY)
        async with guild_lock(guild_id):
            old = await read_quietly(
                lambda: schedule_settings.load_grid(self._ctx.db, guild_id)
            )
            try:
                refusal, chosen = await self._check_change(guild_id, new, drops, digest)
            except Exception:
                logger.exception("Checking the schedule change failed")
                return ActionResult(False, schedule_settings.SAVE_FAILED)
            if refusal is not None:
                return ActionResult(False, refusal)
            result = await schedule_settings.apply_schedule_change(
                self._ctx, guild_id, new, chosen
            )
        if not result.ok:
            return result
        return dataclasses.replace(result, change=grid_change(old, new, len(chosen)))

    # --- defaults ---

    async def set_defaults(self, name: str, genre: str, location: str) -> ActionResult:
        guild_id = self._guild_id()
        if guild_id is None:
            return ActionResult(False, NOT_READY)
        before = await read_quietly(lambda: self._defaults(guild_id))
        try:
            # All are checked before the first is stored
            for field, value in (("name", name), ("genre", genre), ("location", location)):
                clean_value(field, value)
            await self._service.set_default(guild_id, "name", name)
            await self._service.set_default(guild_id, "genre", genre)
            await self._service.set_default(guild_id, "location", location)
        except ValueError as exc:
            return ActionResult(False, str(exc))
        except Exception:
            logger.exception("Saving the schedule defaults failed")
            return ActionResult(False, SAVE_FAILED)
        after = await read_quietly(lambda: self._defaults(guild_id))
        if before is None or after is None:
            change: Change | None = Change("changed the defaults")
        else:
            change = settings_change(
                (f"the default {label}", before[field], after[field])
                for field, label in (
                    ("name", "event name"), ("genre", "genre"), ("location", "location")
                )
            )
        return ActionResult(True, "The defaults are saved.", change=change)

    async def _defaults(self, guild_id: int) -> dict[str, str | None]:
        db = self._ctx.db
        defaults = {field: await db_rules.get_default(db, guild_id, field) for field in FIELDS}
        return {"name": await default_name(db, guild_id), **defaults}

    # --- rules ---

    async def get_rule(self, rule_id: int) -> RuleView | None:
        guild_id = self._guild_id()
        if guild_id is None:
            return None
        rule = await db_rules.get_rule(self._ctx.db, guild_id, rule_id)
        if rule is None:
            return None
        _, labels = await self._labels(guild_id)
        return RuleView(rule, self._label(labels, rule.anchor))

    async def anchor_options(self, current: datetime.date | None = None) -> list[tuple[str, str]]:
        """(label, ISO date) choices; the current anchor stays listed after it has passed."""
        guild_id = self._guild_id()
        if guild_id is None:
            return []
        dates, labels = await self._labels(guild_id)
        options = [(d.label, d.date.isoformat()) for d in dates]
        if current is not None and current not in labels:
            options.insert(0, (self._label(labels, current), current.isoformat()))
        return options

    @staticmethod
    def _parse_rule(
        field: str, value: str, every: str, start: str, rule_id: int | None
    ) -> Rule | str:
        if field not in FIELDS:
            return BAD_FIELD
        every = every.strip()
        if not every.isdigit() or len(every) > 4:
            return texts.RULE_EVERY_RANGE
        try:
            anchor = datetime.date.fromisoformat(start.strip())
        except ValueError:
            return texts.RULE_ANCHOR_NOT_UPCOMING
        return Rule(rule_id, field, value, int(every), anchor)  # type: ignore[arg-type]

    async def _save_rule(
        self, rule_id: int | None, field: str, value: str, every: str, start: str
    ) -> ActionResult:
        guild_id = self._guild_id()
        if guild_id is None:
            return ActionResult(False, NOT_READY)
        rule = self._parse_rule(field, value, every, start, rule_id)
        if isinstance(rule, str):
            return ActionResult(False, rule)
        stored: Rule | None = None
        try:
            # The lock of a schedule change: its save removes rules it did not plan with
            async with guild_lock(guild_id):
                if rule_id is None:
                    saved = await self._service.add_rule(guild_id, rule)
                else:
                    stored = await self._stored_rule(guild_id, rule_id)
                    saved = await self._service.edit_rule(guild_id, rule)
        except RuleConflict as exc:
            _, labels = await self._labels(guild_id)
            lines = [
                (r.id, texts.rule_summary(r.field, r.value, r.every, self._label(labels, r.anchor)))
                for r in exc.rules
            ]
            return ActionResult(False, texts.rule_conflict(lines))
        except LookupError:
            return ActionResult(False, texts.RULE_NOT_FOUND)
        except ValueError as exc:
            return ActionResult(False, str(exc))
        except Exception:
            logger.exception("Saving a schedule rule failed")
            return ActionResult(False, SAVE_FAILED)
        _, labels = await self._labels(guild_id)
        line = texts.rule_line(
            saved.id, saved.field, saved.value, saved.every, self._label(labels, saved.anchor)
        )
        make = texts.rule_added if rule_id is None else texts.rule_edited
        text = f"rule #{saved.id}: " + texts.rule_history_text(
            saved.field, saved.value, saved.every, self._label(labels, saved.anchor)
        )
        if rule_id is None:
            change: Change | None = Change(f"added {text}")
        elif stored is None:
            change = Change(f"changed {text}")
        else:
            change = field_change(
                [
                    ("value", stored.value, saved.value),
                    ("every", str(stored.every), str(saved.every)),
                    ("start", stored.anchor.isoformat(), saved.anchor.isoformat()),
                ],
                text,
            )
        return ActionResult(True, make(line), change=change)

    async def _stored_rule(self, guild_id: int, rule_id: int) -> Rule | None:
        """The rule as stored before a change, for the history (None if unreadable)."""
        return await read_quietly(lambda: db_rules.get_rule(self._ctx.db, guild_id, rule_id))

    async def add_rule(self, field: str, value: str, every: str, start: str) -> ActionResult:
        return await self._save_rule(None, field, value, every, start)

    async def edit_rule(
        self, rule_id: int, field: str, value: str, every: str, start: str
    ) -> ActionResult:
        return await self._save_rule(rule_id, field, value, every, start)

    async def remove_rule(self, rule_id: int) -> ActionResult:
        guild_id = self._guild_id()
        if guild_id is None:
            return ActionResult(False, NOT_READY)
        try:
            async with guild_lock(guild_id):  # see _save_rule
                stored = await self._stored_rule(guild_id, rule_id)
                removed = await self._service.remove_rule(guild_id, rule_id)
        except Exception:
            logger.exception("Removing a schedule rule failed")
            return ActionResult(False, SAVE_FAILED)
        if not removed:
            return ActionResult(False, texts.RULE_NOT_FOUND)
        text = f"rule #{rule_id}"
        if stored is not None:
            try:
                _, labels = await self._labels(guild_id)
            except Exception:
                logger.warning("Could not read the event names for the history", exc_info=True)
                labels = {}
            text += ": " + texts.rule_history_text(
                stored.field, stored.value, stored.every, self._label(labels, stored.anchor)
            )
        return ActionResult(True, texts.rule_removed(rule_id), change=Change(f"removed {text}"))

    # --- event values ---

    async def get_event(self, uid: str) -> Any | None:
        if self._ctx.db is None:
            return None
        return await db_events.get_event(self._ctx.db, uid)

    async def set_event(
        self,
        uid: str,
        name: str,
        genre: str,
        location: str,
        note: str,
        original: dict[str, str] | None = None,
    ) -> ActionResult:
        """Save the event form. ``original`` is what the form first showed: a field
        the admin left as shown stays untouched, even if the stored value changed
        meanwhile (a rule apply or a Notion edit), and never turns into a hand value."""
        guild_id = self._guild_id()
        if guild_id is None:
            return ActionResult(False, NOT_READY)
        try:
            stored = await self.get_event(uid)
            if stored is None:
                return ActionResult(False, NO_EVENT)
            before = original or {
                "name": texts.event_name(stored),
                "genre": stored.genre or "",
                "location": stored.location or "",
                "note": stored.notes or "",
            }
            event = await self._service.set_event_values(
                guild_id,
                uid,
                name=_changed(name, before["name"]),
                genre=_changed(genre, before["genre"]),
                location=_changed(location, before["location"]),
                note=_changed(note, before["note"]),
            )
        except LookupError:
            return ActionResult(False, NO_EVENT)
        except ValueError as exc:
            return ActionResult(False, str(exc))
        except Exception:
            logger.exception("Saving the event values failed")
            return ActionResult(False, SAVE_FAILED)
        change = field_change(
            [
                ("name", texts.event_name(stored), texts.event_name(event)),
                ("genre", stored.genre or "", event.genre or ""),
                ("location", stored.location or "", event.location or ""),
                ("note", stored.notes or "", event.notes or ""),
            ],
            event.event_id,
        )
        return ActionResult(True, f"Saved {texts.event_name(event)}.", change=change)

    # --- apply ---

    async def pending(self) -> list[PendingView]:
        guild_id = self._guild_id()
        if guild_id is None:
            return []
        changes = await self._service.pending_changes(guild_id)
        renamed = {p.event.page_id for p in changes if p.field == "name"}
        posters = await self._with_poster(guild_id, renamed)
        return [
            PendingView(
                p.event.page_id, p.field, texts.change_text(p.event, p.field, p.old, p.new),
                p.field == "name" and p.event.page_id in posters,
            )
            for p in changes
        ]

    async def _with_poster(self, guild_id: int, uids: set[str]) -> set[str]:
        """Those of the events that have a poster, while posters are on."""
        if not uids:
            return set()
        db = self._ctx.db
        try:
            if not (await poster_settings.load(db, guild_id, False)).enabled:
                return set()
            return {u for u in uids if await db_posters.latest_poster(db, u) is not None}
        except Exception:
            logger.warning("Could not read the posters of renamed events", exc_info=True)
            return set()

    async def apply(self, choice: str, picks: list[str], shown: list[str]) -> ActionResult:
        """`all`: the changes that were shown; `selected`: the picked ones; `keep`: none."""
        if choice == "keep":
            return ActionResult(True, texts.APPLY_KEPT)
        guild_id = self._guild_id()
        if guild_id is None:
            return ActionResult(False, NOT_READY)
        raw = shown if choice == "all" else picks
        if choice not in ("all", "selected"):
            return ActionResult(False, "Choose what to do with the changes.")
        pairs = {pair for pair in map(parse_pick, raw) if pair is not None}
        if choice == "all":
            pairs &= {pair for pair in map(parse_pick, shown) if pair is not None}
        if not pairs:
            return ActionResult(False, texts.APPLY_NONE_PICKED)
        try:
            count = await self._service.apply(guild_id, pairs)
        except Exception:
            logger.exception("Applying the schedule changes failed")
            return ActionResult(False, SAVE_FAILED)
        change = None
        if count:
            change = Change(
                f"applied schedule changes to {count} event{'s' if count != 1 else ''}",
                count=count,
            )
        return ActionResult(True, texts.apply_done(count), change=change)


