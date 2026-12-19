"""Guided setup wizard: persistent view, step rendering and the activation effects.

The wizard message carries no state. Every press reads the `setup_drafts` row found
by the message id, so it keeps working after a restart. Chosen values stay in the
draft until the last step writes them to the config table.

To add a step, insert its key into STEPS (before "summary"), add a renderer branch in
`render_step` and its controls to the view; navigation works on the list.
"""
import asyncio
import dataclasses
import datetime
import logging
import zoneinfo
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import disnake

from bot.db import config as db_config
from bot.db import events as db_events
from bot.db import schedule_rules as db_rules
from bot.db.setup_drafts import SetupDraft, delete_draft, get_draft, save_draft
from bot.notion.models import MAX_SLOTS
from bot.policy import (
    MAX_CUTOFF_MINUTES,
    MAX_SLOT_LIMIT,
    MIN_SLOT_LIMIT,
    RULE_KEYS,
    BookingRules,
    load_rules,
    rules_summary,
    save_rules,
)
from bot.services import (
    activation,
    announcement_settings,
    discord_event_settings,
    dj_apply_settings,
    poster_settings,
    schedule_settings,
)
from bot.services.announcement_settings import ANNOUNCE_CHANNEL_KEY
from bot.services.event_names import default_name
from bot.services.event_replenish import replenish_events
from bot.services.history import record_for_user, shorten
from bot.services.management_lineup import MANAGEMENT_CHANNEL_KEY
from bot.services.outreach import parse_outreach_enabled
from bot.services.schedule import date_label, date_labels
from bot.services.schedule_rules import Rule
from bot.services.schedule_settings import GridSettings
from bot.timezone import DEFAULT_TIMEZONE, is_valid_timezone, set_timezone
from bot.ui import setup_rules, texts
from bot.ui.gates import refuse_in_maintenance, require_right
from bot.ui.schedule_views import ApplyChangesView
from bot.ui.setup_options import (
    ASAP_VALUE,
    FIELD_LABELS,
    NONE_VALUE,
    TEXT_KEYS,
    TEXT_MAX_LENGTH,
    dropdown_options,
    parse_choice,
    parse_hhmm,
)

if TYPE_CHECKING:
    from bot.context import BotContext

logger = logging.getLogger(__name__)

# Ordered step keys. "summary" stays last; the numbered steps are all before it
# (the summary belongs to the last numbered step).
STEPS: list[str] = [
    "welcome",
    "dj_channel",
    "log_channel",
    "roles",
    "slots",
    "start_time",
    "slot_length",
    "schedule",
    "interval",
    "first_date",
    "lookahead",
    "default_genre",
    "default_location",
    "rules",
    "timezone",
    "invites",
    "management_channel",
    "announcement_channel",
    "posters",
    "booking_rules",
    "discord_events",
    "dj_applications",
    "summary",
]

# Value steps: step key -> config key. Each shows a dropdown and an "Other" popup.
VALUE_STEPS: dict[str, str] = {
    "slots": "slots_per_event",
    "start_time": "default_start_time",
    "slot_length": "slot_duration_minutes",
    "interval": "event_interval_days",
    "first_date": "first_event_date",
    "lookahead": "event_lookahead_count",
    "default_genre": "default_genre",
    "default_location": "default_location",
    "timezone": "timezone",
}

# Values a draft starts with (first run); a re-run starts from the stored values.
DEFAULT_VALUES: dict[str, Any] = {
    "slots_per_event": 6,
    "default_start_time": "20:00",
    "slot_duration_minutes": 60,
    "event_interval_days": 7,
    "event_lookahead_count": 6,
    "event_schedule_enabled": True,
    "first_event_date": "",
    "default_genre": "",
    "default_location": "",
    "timezone": DEFAULT_TIMEZONE,
    "outreach_enabled": True,
    "outreach_days_before": 14,
    "outreach_cooldown_hours": 12,
}
# Stored by the schedule write (rules and defaults together), not by `_write_all`.
_SCHEDULE_TEXT_KEYS = ("default_genre", "default_location")
_INT_VALUE_KEYS = (
    "slots_per_event",
    "slot_duration_minutes",
    "event_interval_days",
    "event_lookahead_count",
    "outreach_days_before",
    "outreach_cooldown_hours",
)
MAX_INVITE_DAYS = 365
MAX_INVITE_HOURS = 720
CHANNEL_KEYS = ("dj_channel", "log_channel")
# Optional: the draft key is the config key; absent means the feature is off.
MGMT_KEY = MANAGEMENT_CHANNEL_KEY
MGMT_BACKFILL_KEY = "management_backfill"  # draft only, never stored as config
ANN_KEY = ANNOUNCE_CHANNEL_KEY  # optional like MGMT_KEY; absent means off
POSTER_ON_KEY = poster_settings.POSTER_ENABLED_KEY  # draft bool; the config key as well
POSTER_CHANNEL_KEY = poster_settings.POSTER_CHANNEL_KEY  # optional; absent means not set
DISCORD_EVENTS_KEY = discord_event_settings.ENABLED_KEY  # draft bool; the config key as well
DJA_ENABLED_KEY = dj_apply_settings.ENABLED_KEY  # draft bool; the config key as well
DJA_CHANNEL_KEY = dj_apply_settings.CHANNEL_KEY  # optional; absent means not set
DJA_REVIEW_KEY = dj_apply_settings.REVIEW_KEY  # draft bool; absent means on
ROLE_KEYS = ("dj_role_id", "invites_role_id")

# Draft key and the name the history shows, in the order the wizard asks for them.
SETTING_LABELS: tuple[tuple[str, str], ...] = (
    ("dj_channel", "DJ channel"),
    ("log_channel", "log channel"),
    ("dj_role_id", "DJ role"),
    ("invites_role_id", "invites role"),
    ("slots_per_event", "slots per event"),
    ("default_start_time", "start time"),
    ("slot_duration_minutes", "slot length"),
    ("event_schedule_enabled", "event schedule"),
    ("event_interval_days", "event interval"),
    ("first_event_date", "first event date"),
    ("event_lookahead_count", "events planned ahead"),
    ("default_genre", "default genre"),
    ("default_location", "default location"),
    ("rules", "schedule rules"),
    ("timezone", "time zone"),
    ("outreach_enabled", "invites"),
    ("outreach_days_before", "invite days before"),
    ("outreach_cooldown_hours", "invite interval"),
    ("management_channel", "management channel"),
    ("announcement_channel", "announcement channel"),
    ("poster_enabled", "posters"),
    ("poster_channel", "poster channel"),
    ("discord_events_enabled", "Discord events"),
    ("dj_apply_enabled", "DJ applications"),
    ("dj_apply_channel", "DJ application channel"),
    ("dj_apply_review", "DJ application review"),
    ("slot_limit_enabled", "slot limit"),
    ("slot_limit_max", "slot limit size"),
    ("cancel_cutoff_enabled", "cancel cutoff"),
    ("cancel_cutoff_minutes", "cancel cutoff minutes"),
)
SUMMARY_NAMES_LIMIT = 100

_REQUIRED_PERMISSIONS = (("send_messages", "Send Messages"), ("embed_links", "Embed Links"))

ID_BACK = "setup:back"
ID_NEXT = "setup:next"
ID_DJ_CHANNEL = "setup:dj_channel"
ID_LOG_CHANNEL = "setup:log_channel"
ID_DJ_ROLE = "setup:dj_role"
ID_INVITES_ROLE = "setup:invites_role"
ID_CREATE_ROLE = "setup:create_role"
ID_VALUE = "setup:value"
ID_OTHER = "setup:other"
ID_SCHEDULE_TOGGLE = "setup:schedule_toggle"
ID_RULE_ADD = "setup:rule_add"
ID_RULE_REMOVE = "setup:rule_remove"
ID_RULE_START = "setup:rule_start"
ID_RULE_CANCEL = "setup:rule_cancel"
# Controls of wizard messages posted before the Events popup was split into steps
ID_LEGACY_EVENTS = "setup:events_change"
ID_LEGACY_ZONE = "setup:zone"
ID_INVITES_TOGGLE = "setup:invites_toggle"
ID_INVITES_CHANGE = "setup:invites_change"
ID_ACTIVATE = "setup:activate"
ID_SAVE = "setup:save"
ID_CHANGE = "setup:change"
ID_MGMT_CHANNEL = "setup:mgmt_channel"
ID_MGMT_CLEAR = "setup:mgmt_clear"
ID_MGMT_ALL = "setup:mgmt_all"
ID_MGMT_NEW = "setup:mgmt_new"
ID_ANN_CHANNEL = "setup:ann_channel"
ID_ANN_CLEAR = "setup:ann_clear"
ID_POSTER_TOGGLE = "setup:poster_toggle"
ID_POSTER_CHANNEL = "setup:poster_channel"
ID_POSTER_CLEAR = "setup:poster_clear"
ID_DEVENTS_TOGGLE = "setup:devents_toggle"
ID_DJA_TOGGLE = "setup:dja_toggle"
ID_DJA_CHANNEL = "setup:dja_channel"
ID_DJA_CLEAR = "setup:dja_clear"
ID_DJA_REVIEW_TOGGLE = "setup:dja_review_toggle"
ID_SLOT_LIMIT_TOGGLE = "setup:slot_limit_toggle"
ID_CUTOFF_TOGGLE = "setup:cutoff_toggle"
ID_RULES_CHANGE = "setup:rules_change"

# One lock per guild: the activation effects run once even on concurrent presses.
_guild_locks: dict[int, asyncio.Lock] = {}


def _refusal(draft: SetupDraft | None, message_id: int) -> str | None:
    """Private note when the pressed message is not the open wizard, else None."""
    if draft is None:
        return texts.SETUP_ALREADY_DONE
    if draft.message_id != message_id:
        return texts.SETUP_OUTDATED
    return None


def _db(ctx: "BotContext") -> Any:
    return ctx.db


def guild_lock(guild_id: int) -> asyncio.Lock:
    lock = _guild_locks.get(guild_id)
    if lock is None:
        lock = _guild_locks[guild_id] = asyncio.Lock()
    return lock


def scheduled_step_keys() -> tuple[str, ...]:
    """Steps that only apply while scheduled events are on."""
    return ("interval", "first_date", "lookahead", "default_genre", "default_location", "rules")


def visible_steps(data: dict[str, Any] | None = None) -> list[str]:
    """Step keys in order, without the scheduled steps while scheduling is off."""
    if values(data or {})["event_schedule_enabled"]:
        return list(STEPS)
    hidden = scheduled_step_keys()
    return [key for key in STEPS if key not in hidden]


def total_steps(data: dict[str, Any] | None = None) -> int:
    """Number of numbered steps (the summary page is not numbered)."""
    return len(visible_steps(data)) - 1


def step_key(step: int) -> str:
    return STEPS[max(0, min(step, len(STEPS) - 1))]


def step_number(key: str, data: dict[str, Any] | None = None) -> int:
    return visible_steps(data).index(key) + 1


def next_step(data: dict[str, Any], step: int, delta: int) -> int:
    """Index of the step `delta` (+1 or -1) away, skipping hidden steps; clamped to the list."""
    hidden = set(STEPS) - set(visible_steps(data))
    index = step + delta
    while 0 <= index < len(STEPS) and STEPS[index] in hidden:
        index += delta
    return max(0, min(index, len(STEPS) - 1))


def zone_abbr(name: str) -> str:
    """Current abbreviation of the zone (CET or CEST for Europe/Berlin), else its name."""
    try:
        return datetime.datetime.now(zoneinfo.ZoneInfo(name)).tzname() or name
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        return name


def values(data: dict[str, Any]) -> dict[str, Any]:
    """The draft's values with the defaults filled in."""
    merged = dict(DEFAULT_VALUES)
    merged.update({k: data[k] for k in DEFAULT_VALUES if k in data})
    return merged


# --- validation of the invites popup ---

def parse_invites_fields(raw: dict[str, str]) -> tuple[dict[str, Any], list[str]]:
    out: dict[str, Any] = {}
    errors: list[str] = []
    for fid, label, key, maximum in (
        ("days", "Days before an event", "outreach_days_before", MAX_INVITE_DAYS),
        ("hours", "Hours between invites", "outreach_cooldown_hours", MAX_INVITE_HOURS),
    ):
        try:
            value = int((raw.get(fid) or "").strip())
        except ValueError:
            value = 0
        if value < 1 or value > maximum:
            errors.append(
                texts.setup_invalid(label, f"enter a whole number from 1 to {maximum}.")
            )
        else:
            out[key] = value
    return out, errors


# --- booking rules: draft keys are the config keys ---

def parse_rules_fields(raw: dict[str, str]) -> tuple[dict[str, Any], list[str]]:
    out: dict[str, Any] = {}
    errors: list[str] = []
    for fid, label, key, low, high in (
        ("limit", "Slots per DJ and event", "slot_limit_max", MIN_SLOT_LIMIT, MAX_SLOT_LIMIT),
        ("cutoff", "Minutes before the event start", "cancel_cutoff_minutes", 0,
         MAX_CUTOFF_MINUTES),
    ):
        text = (raw.get(fid) or "").strip()
        value = int(text) if text.isascii() and text.isdigit() and len(text) <= 6 else None
        if value is None or not low <= value <= high:
            errors.append(
                texts.setup_invalid(label, f"enter a whole number from {low} to {high}.")
            )
        else:
            out[key] = value
    return out, errors


async def draft_rules(db: Any, guild_id: int | None, data: dict[str, Any]) -> BookingRules:
    """The draft's booking rules; a key missing from an older draft comes from the
    stored value (default when nothing is stored)."""
    if all(key in data for key in RULE_KEYS):
        return BookingRules(**{key: data[key] for key in RULE_KEYS})
    stored = dataclasses.asdict(await load_rules(db, guild_id))
    return BookingRules(**{key: data.get(key, stored[key]) for key in RULE_KEYS})


# --- checks ---

def missing_permissions(channel: Any, me: Any) -> list[str]:
    perms = channel.permissions_for(me)
    return [label for attr, label in _REQUIRED_PERMISSIONS if not getattr(perms, attr, False)]


@dataclass
class StepView:
    """What a step shows: its text, its controls in order and their state."""

    content: str
    visible: list[str] = field(default_factory=list)
    next_disabled: bool = False
    next_label: str = "Next"
    other_label: str = "Other"
    toggle_label: str = "Turn off"
    second_toggle_label: str = "Turn off"  # a step with two toggles (booking rules)
    defaults: dict[str, int] = field(default_factory=dict)  # select id -> stored choice
    options: list[tuple[str, str]] = field(default_factory=list)  # value step dropdown
    selected: str | None = None  # value of the option shown as chosen
    backfill_count: int = 0  # eligible events named on the "Post all existing" button
    backfill_choice: str | None = None  # "all" or "new" once answered


def _channel_check(guild: Any, channel_id: Any) -> tuple[bool, Any, str | None]:
    """(ok, channel, check text) for the stored channel id of a channel step."""
    if channel_id is None:
        return False, None, None
    channel = guild.get_channel(int(channel_id)) if guild is not None else None
    if channel is None:
        return False, None, texts.SETUP_CHANNEL_GONE
    missing = missing_permissions(channel, guild.me)  # type: ignore[union-attr]
    if missing:
        return False, channel, texts.setup_channel_missing(channel.name, missing)
    return True, channel, texts.setup_channel_ok(channel.name)


def _role_check(guild: Any, data: dict[str, Any]) -> tuple[bool, str | None]:
    """(ok, check text): two different, manageable roles chosen."""
    chosen = [data[key] for key in ROLE_KEYS if data.get(key) is not None]
    if len(chosen) < len(ROLE_KEYS):
        return False, None
    if chosen[0] == chosen[1]:
        return False, texts.SETUP_ROLES_SAME
    me = guild.me
    if not me.guild_permissions.manage_roles:
        return False, texts.SETUP_ROLE_MISSING_PERMISSION
    for role_id in chosen:
        role = guild.get_role(int(role_id))
        if role is None:
            return False, texts.SETUP_ROLE_GONE
        if int(role_id) == guild.id:
            return False, texts.SETUP_ROLE_EVERYONE
        if getattr(role, "managed", False):
            return False, texts.setup_role_managed(role.name)
        if role.position >= me.top_role.position:
            return False, texts.setup_role_too_high(role.name)
    return True, texts.SETUP_ROLES_OK


def _role_name(guild: Any, role_id: Any) -> str | None:
    if role_id is None:
        return None
    role = guild.get_role(int(role_id)) if guild is not None else None
    return f"@{role.name}" if role is not None else "a role that no longer exists"


async def _welcome_checks(ctx: "BotContext") -> list[tuple[bool, str]]:
    db_ok = True
    try:
        await _db(ctx).fetchval("SELECT 1")
    except Exception:
        db_ok = False
    events_ok = True
    try:
        await db_events.list_events(_db(ctx))
    except Exception:
        events_ok = False
    return [
        (True, "Discord connection"),
        (db_ok, "Database" if db_ok else "Database: I can't reach it"),
        (
            events_ok,
            "Events, slots and DJs found"
            if events_ok
            else "Events: I can't read them from the database",
        ),
    ]


def _schedule_summary(v: dict[str, Any]) -> str:
    if not v["event_schedule_enabled"]:
        return "Scheduled events: off"
    start = f" from {v['first_event_date']}" if v["first_event_date"] else ""
    return (
        f"Scheduled events: every {v['event_interval_days']} days{start}, "
        f"{v['event_lookahead_count']} ahead"
    )


async def _moved_rule_lines(ctx: "BotContext", guild_id: int, data: dict[str, Any]) -> list[str]:
    """`Rule #n moves: old start -> new start` for each rule the new grid moves."""
    if not data.get("rules") or not _grid_changed(data):
        return []
    moved, refusal = await schedule_settings.reanchor_rules(
        ctx, guild_id, await _draft_rule_list(ctx, guild_id, data), _draft_grid(data), True
    )
    if moved is None:
        return [refusal] if refusal else []
    label = texts.schedule_date_label
    assert ctx.db is not None
    name = await default_name(ctx.db, guild_id)
    return [
        texts.setup_rule_moved(i, label(name, old.anchor), label(name, new.anchor))
        for i, (old, new) in enumerate(moved, 1)
        if old.anchor != new.anchor
    ]


_ANNOUNCEMENT_LINES = 7  # announcement, poster, Discord events and DJ applications lines


async def _announcement_lines(ctx: "BotContext", guild_id: Any, channel: Any) -> list[str]:
    """Channel plus the two read-only switches; off when the settings cannot be read."""
    general = start = False
    if isinstance(guild_id, int):
        try:
            loaded = await announcement_settings.load_settings(_db(ctx), guild_id)
            general, start = loaded.general_enabled, loaded.start_enabled
        except Exception:
            logger.warning("Setup wizard: could not read the announcement settings", exc_info=True)
    return texts.announcement_summary_lines(channel, general, start)


async def summary_lines(
    ctx: "BotContext", guild: Any, data: dict[str, Any], guild_id: int | None = None
) -> list[str]:
    def chan(key: str) -> str:
        value = data.get(key)
        return f"<#{value}>" if value else "not set"

    v = values(data)
    dj = _role_name(guild, data.get("dj_role_id")) or "not set"
    inv = _role_name(guild, data.get("invites_role_id")) or "not set"
    invites = (
        f"on, {v['outreach_days_before']} days before, {v['outreach_cooldown_hours']} h wait"
        if v["outreach_enabled"]
        else "off"
    )
    rules = await draft_rules(_db(ctx), guild_id or getattr(guild, "id", None), data)
    gid = guild_id if guild_id is not None else getattr(guild, "id", None)
    lines = [
        f"DJ channel: {chan('dj_channel')}",
        f"Log channel: {chan('log_channel')}",
        f"DJ Management channel: {chan(MGMT_KEY)}",
        *await _announcement_lines(ctx, gid, data.get(ANN_KEY)),
        *texts.poster_summary_lines(bool(data.get(POSTER_ON_KEY)), data.get(POSTER_CHANNEL_KEY)),
        texts.discord_events_summary_line(bool(data.get(DISCORD_EVENTS_KEY))),
        _dja_summary_line(data),
        f"DJ role: {dj} \u00b7 Invites role: {inv}",
        f"Events: {v['slots_per_event']} slots, "
        f"{v['default_start_time']} {zone_abbr(v['timezone'])}, "
        f"{v['slot_duration_minutes']} min",
        _schedule_summary(v),
        f"Time zone: {v['timezone']}",
        f"Automatic invites: {invites}",
        *rules_summary(rules),
    ]
    if v["event_schedule_enabled"]:
        lines[6 + _ANNOUNCEMENT_LINES:6 + _ANNOUNCEMENT_LINES] = [
            f"Default genre: {v['default_genre'] or 'none'}",
            f"Default location: {v['default_location'] or 'none'}",
            f"Rules: {len(data.get('rules') or [])}",
        ]
    if data.get(MGMT_KEY) and data.get(MGMT_BACKFILL_KEY) in ("all", "new"):
        choice = (
            "post a message for each"
            if data[MGMT_BACKFILL_KEY] == "all"
            else "no message (only new ones)"
        )
        lines.append(f"Existing fully booked events: {choice}")
    if isinstance(gid, int):
        lines.extend(await _moved_rule_lines(ctx, gid, data))
    previous_zone = data.get("orig_timezone", DEFAULT_TIMEZONE)
    if previous_zone != v["timezone"]:
        lines.append(texts.SETUP_ZONE_CHANGED_WARNING)
    previous_role = data.get("orig_invites_role_id")
    chosen_role = data.get("invites_role_id")
    if previous_role is not None and chosen_role is not None and previous_role != chosen_role:
        lines.append(texts.SETUP_INVITES_ROLE_WARNING)
    return lines


# Steps of the wizard before the Events popup was split: the old key order was
# welcome, dj_channel, log_channel, roles, events, invites, summary.
_LEGACY_STEP_KEYS = {4: "slots", 5: "invites", 6: "summary"}


DRAFT_MARKER = "wizard_v2"  # set in the data of every draft made by the step-per-setting wizard
# Set in the data of every draft whose step number counts the default and rules steps.
STEPS_MARKER = "steps_v3"
_FIRST_SHIFTED_STEP = 11  # index of "timezone" before the default and rules steps existed
_ADDED_STEPS = 3
# Set in the data of every draft whose step number counts the DJ Management channel step.
STEPS_V4_MARKER = "steps_v4"
_OLD_SUMMARY_STEP = 16  # index of "summary" before the DJ Management channel step existed
# Set in the data of every draft whose step number counts the Booking rules step.
STEPS_V5_MARKER = "steps_v5"
_V4_SUMMARY_STEP = 17  # index of "summary" before the Booking rules step existed
_V5_SUMMARY_STEP = 18  # index of "summary" before the Announcement channel step existed
# Set in the data of every draft whose step number counts the Announcement channel step.
STEPS_V6_MARKER = "steps_v6"
_FIRST_V6_SHIFTED_STEP = 17  # index of "booking_rules" before the Announcement channel step
# Set in the data of every draft whose step number counts the Posters step.
STEPS_V7_MARKER = "steps_v7"
_FIRST_V7_SHIFTED_STEP = 18  # index of "booking_rules" before the Posters step
# Set in the data of every draft whose step number counts the Discord events step.
STEPS_V8_MARKER = "steps_v8"
_V7_SUMMARY_STEP = 20  # index of "summary" before the Discord events step existed
# Set in the data of every draft whose step number counts the DJ applications step.
STEPS_V9_MARKER = "steps_v9"
_V8_SUMMARY_STEP = 21  # index of "summary" before the DJ applications step existed


def migrate_legacy_draft(draft: SetupDraft) -> None:
    """Map a draft saved by the old wizard to the current steps (in place).

    Only drafts without DRAFT_MARKER are old: every current draft carries it.
    """
    if draft.data.get(DRAFT_MARKER):
        if not draft.data.get(STEPS_MARKER):
            if draft.step >= _FIRST_SHIFTED_STEP:
                draft.step += _ADDED_STEPS
            draft.data[STEPS_MARKER] = True
        if not draft.data.get(STEPS_V4_MARKER):
            if draft.step == _OLD_SUMMARY_STEP:
                draft.step = _V4_SUMMARY_STEP
            draft.data[STEPS_V4_MARKER] = True
        if not draft.data.get(STEPS_V5_MARKER):
            if draft.step == _V4_SUMMARY_STEP:
                draft.step = _V5_SUMMARY_STEP
            draft.data[STEPS_V5_MARKER] = True
        if not draft.data.get(STEPS_V6_MARKER):
            if draft.step >= _FIRST_V6_SHIFTED_STEP:
                draft.step += 1
            draft.data[STEPS_V6_MARKER] = True
        if not draft.data.get(STEPS_V7_MARKER):
            if draft.step >= _FIRST_V7_SHIFTED_STEP:
                draft.step += 1
            draft.data[STEPS_V7_MARKER] = True
        if not draft.data.get(STEPS_V8_MARKER):
            if draft.step == _V7_SUMMARY_STEP:
                draft.step = STEPS.index("summary")
            draft.data[STEPS_V8_MARKER] = True
        if not draft.data.get(STEPS_V9_MARKER):
            if draft.step == _V8_SUMMARY_STEP:
                draft.step = STEPS.index("summary")
            draft.data[STEPS_V9_MARKER] = True
        return
    if draft.step in _LEGACY_STEP_KEYS:
        draft.step = STEPS.index(_LEGACY_STEP_KEYS[draft.step])
    draft.data[DRAFT_MARKER] = True
    draft.data[STEPS_MARKER] = True
    draft.data[STEPS_V4_MARKER] = True
    draft.data[STEPS_V5_MARKER] = True
    draft.data[STEPS_V6_MARKER] = True
    draft.data[STEPS_V7_MARKER] = True
    draft.data[STEPS_V8_MARKER] = True
    draft.data[STEPS_V9_MARKER] = True
    draft.data.setdefault("event_schedule_enabled", True)
    draft.data.setdefault("first_event_date", "")


async def load_draft(db: Any, guild_id: int) -> SetupDraft | None:
    draft = await get_draft(db, guild_id)
    if draft is not None:
        before_posters = not draft.data.get(STEPS_V7_MARKER)
        before_devents = not draft.data.get(STEPS_V8_MARKER)
        before_dja = not draft.data.get(STEPS_V9_MARKER)
        migrate_legacy_draft(draft)
        if before_dja:  # saved before the DJ applications step: start from the stored settings
            draft.data.update(await _stored_dja_data(db, guild_id))
        if before_devents:  # saved before the Discord events step: start from the stored switch
            draft.data.update(await _stored_devents_data(db, guild_id))
        if before_posters:  # saved before the Posters step: start from the stored state
            stored = await _stored_poster_data(db, guild_id)
            draft.data.update(stored)
            draft.data["orig_poster_enabled"] = stored[POSTER_ON_KEY]
            draft.data["orig_poster_channel"] = stored.get(POSTER_CHANNEL_KEY)
    return draft


def _today_in(zone_name: str) -> datetime.date:
    """Today's date in the draft's time zone (UTC date if the zone is unknown)."""
    try:
        return datetime.datetime.now(zoneinfo.ZoneInfo(zone_name)).date()
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        return datetime.datetime.now(datetime.UTC).date()


def _selected_value(config_key: str, current: Any) -> str:
    """The dropdown value that shows the current setting as chosen."""
    if config_key == "first_event_date" and not current:
        return ASAP_VALUE
    if config_key in TEXT_KEYS and not current:
        return NONE_VALUE
    return str(current)


def _value_label(config_key: str, v: dict[str, Any]) -> str:
    """The current value of a value step as shown in its text."""
    value = v[config_key]
    if config_key == "default_start_time":
        return f"{value} ({zone_abbr(v['timezone'])})"
    if config_key == "slot_duration_minutes":
        return f"{value} minutes"
    if config_key == "event_interval_days":
        return f"{value} days"
    if config_key == "first_event_date":
        return str(value) if value else "as soon as the interval allows"
    if config_key in TEXT_KEYS:
        return str(value) if value else "none"
    return str(value)


def _first_date(data: dict[str, Any]) -> datetime.date | None:
    """The draft's first event date, None for "as soon as the interval allows"."""
    raw = values(data)["first_event_date"]
    try:
        return datetime.date.fromisoformat(str(raw)) if raw else None
    except ValueError:
        return None


async def _grid_dates(
    ctx: "BotContext", guild_id: int, data: dict[str, Any], count: int
) -> list[Any]:
    """The next schedule dates for the draft's interval and first date."""
    service = ctx.schedule_service
    if service is None:
        return []
    return await service.upcoming_dates(
        guild_id,
        count,
        interval_days=values(data)["event_interval_days"],
        first_date=_first_date(data),
    )


def _anchor_label(labels: dict[datetime.date, str], day: datetime.date) -> str:
    return date_label(labels, day)


async def _render_rules(ctx: "BotContext", draft: SetupDraft) -> StepView:
    data = draft.data
    number, total = step_number("rules", data), total_steps(data)
    pending = data.get("rule_pending")
    if pending:
        dates = await _grid_dates(ctx, draft.guild_id, data, RULE_START_CHOICES)
        summary = texts.setup_rule_pending_summary(
            pending["field"], pending["value"], pending["every"]
        )
        return StepView(
            texts.setup_rule_start_step(number, total, summary),
            [ID_RULE_START, ID_RULE_CANCEL],
            options=[(texts.option_label(d.label), d.date.isoformat()) for d in dates],
        )
    dates = await _grid_dates(ctx, draft.guild_id, data, RULE_LABEL_DATES)
    labels = date_labels(dates)
    lines = [
        texts.rule_line(
            rule.id, rule.field, rule.value, rule.every, _anchor_label(labels, rule.anchor)
        )
        for rule in setup_rules.numbered_rules(data)
    ]
    visible = [ID_RULE_REMOVE] if lines else []
    return StepView(
        texts.setup_rules_step(number, total, lines),
        [*visible, ID_RULE_ADD, ID_BACK, ID_NEXT],
        options=[(texts.option_label(line), str(i)) for i, line in enumerate(lines)],
    )


async def _backfill_count(ctx: "BotContext", data: dict[str, Any]) -> int:
    """Eligible events for the backfill question: 0 when it is not asked."""
    chosen = data.get(MGMT_KEY)
    service = getattr(ctx, "management_lineup_service", None)
    if chosen is None or service is None or chosen == data.get("orig_management_channel"):
        return 0
    try:
        return len(await service.eligible_backfill_events())
    except Exception:
        logger.warning("Setup wizard: could not list the events to backfill", exc_info=True)
        return 0


async def _render_management(ctx: "BotContext", guild: Any, draft: SetupDraft) -> StepView:
    data = draft.data
    chosen = data.get(MGMT_KEY)
    ok, _, check = _channel_check(guild, chosen)
    content = texts.setup_channel_step(
        step_number("management_channel", data),
        total_steps(data),
        "DJ Management channel",
        texts.SETUP_MGMT_CHANNEL_QUESTION,
        f"<#{chosen}>" if chosen else None,
        check,
    )
    visible = [ID_MGMT_CHANNEL, ID_MGMT_CLEAR]
    next_disabled = chosen is not None and not ok
    count = await _backfill_count(ctx, data)
    choice = data.get(MGMT_BACKFILL_KEY)
    if count:
        content += "\n" + texts.setup_mgmt_backfill(count, choice)
        visible += [ID_MGMT_ALL, ID_MGMT_NEW]
        if choice not in ("all", "new"):
            next_disabled = True
    return StepView(
        content,
        [*visible, ID_BACK, ID_NEXT],
        next_disabled=next_disabled,
        defaults={ID_MGMT_CHANNEL: int(chosen)} if chosen else {},
        backfill_count=count,
        backfill_choice=choice,
    )


def _render_announcement(guild: Any, draft: SetupDraft) -> StepView:
    data = draft.data
    chosen = data.get(ANN_KEY)
    ok, _, check = _channel_check(guild, chosen)
    content = texts.setup_channel_step(
        step_number("announcement_channel", data),
        total_steps(data),
        "Announcement channel",
        texts.SETUP_ANNOUNCEMENT_CHANNEL_QUESTION,
        f"<#{chosen}>" if chosen else None,
        check,
    )
    return StepView(
        content,
        [ID_ANN_CHANNEL, ID_ANN_CLEAR, ID_BACK, ID_NEXT],
        next_disabled=chosen is not None and not ok,
        defaults={ID_ANN_CHANNEL: int(chosen)} if chosen else {},
    )


async def _render_posters(ctx: "BotContext", guild: Any, draft: SetupDraft) -> StepView:
    data = draft.data
    enabled = bool(data.get(POSTER_ON_KEY))
    chosen = data.get(POSTER_CHANNEL_KEY)
    settings = poster_settings.PosterSettings(
        enabled=enabled,
        channel_id=int(chosen) if chosen else None,
        general=True,
        start=True,
        intent=bool(ctx.poster_intent),
    )

    def channel_id(key: str) -> int | None:
        value = data.get(key)
        return int(value) if value else None

    missing = poster_settings.requirements(
        guild, settings, channel_id(MGMT_KEY), channel_id(ANN_KEY)
    )
    content = texts.setup_poster_step(
        step_number("posters", data),
        total_steps(data),
        enabled,
        f"<#{chosen}>" if chosen else None,
        missing,
    )
    return StepView(
        content,
        [ID_POSTER_TOGGLE, ID_POSTER_CHANNEL, ID_POSTER_CLEAR, ID_BACK, ID_NEXT],
        toggle_label=f"Posters: {'on' if enabled else 'off'}",
        defaults={ID_POSTER_CHANNEL: int(chosen)} if chosen else {},
    )


def _render_discord_events(guild: Any, draft: SetupDraft) -> StepView:
    data = draft.data
    enabled = bool(data.get(DISCORD_EVENTS_KEY))
    content = texts.setup_discord_events_step(
        step_number("discord_events", data),
        total_steps(data),
        enabled,
        discord_event_settings.can_manage_events(guild),
    )
    return StepView(
        content,
        [ID_DEVENTS_TOGGLE, ID_BACK, ID_NEXT],
        toggle_label=f"Discord events: {'on' if enabled else 'off'}",
    )


def _dja_missing(data: dict[str, Any]) -> list[str]:
    """What the DJ applications need and the draft lacks (the admin page's three checks)."""
    missing = []
    if data.get("dj_role_id") is None:
        missing.append("the DJ role")
    if data.get(DJA_CHANNEL_KEY) is None:
        missing.append("the application channel")
    if data.get(DJA_REVIEW_KEY, True) and data.get(MGMT_KEY) is None:
        missing.append("the DJ management channel")
    return missing


def _dja_summary_line(data: dict[str, Any]) -> str:
    channel = data.get(DJA_CHANNEL_KEY)
    return texts.dj_applications_summary_line(
        bool(data.get(DJA_ENABLED_KEY)),
        f"<#{channel}>" if channel else None,
        bool(data.get(DJA_REVIEW_KEY, True)),
        _dja_missing(data),
    )


def _dja_note(data: dict[str, Any]) -> str:
    """Result line when the feature is on in the draft but is stored as off, else empty."""
    missing = _dja_missing(data)
    if data.get(DJA_ENABLED_KEY) and missing:
        return "\n" + texts.setup_dja_stays_off(missing)
    return ""


def _render_dj_applications(draft: SetupDraft) -> StepView:
    data = draft.data
    enabled = bool(data.get(DJA_ENABLED_KEY))
    review = bool(data.get(DJA_REVIEW_KEY, True))
    chosen = data.get(DJA_CHANNEL_KEY)
    content = texts.setup_dj_applications_step(
        step_number("dj_applications", data),
        total_steps(data),
        enabled,
        f"<#{chosen}>" if chosen else None,
        review,
        _dja_missing(data),
    )
    return StepView(
        content,
        [ID_DJA_TOGGLE, ID_DJA_CHANNEL, ID_DJA_CLEAR, ID_DJA_REVIEW_TOGGLE, ID_BACK, ID_NEXT],
        toggle_label=f"DJ applications: {'on' if enabled else 'off'}",
        second_toggle_label=f"Require admin review: {'on' if review else 'off'}",
        defaults={ID_DJA_CHANNEL: int(chosen)} if chosen else {},
    )


async def render_step(ctx: "BotContext", guild: Any, draft: SetupDraft) -> StepView:
    key = step_key(draft.step)
    data = draft.data
    total = total_steps(data)
    if key == "welcome":
        checks = await _welcome_checks(ctx)
        return StepView(
            texts.setup_welcome(total, checks, bool(data.get("rerun"))),
            [ID_NEXT],
            next_disabled=not all(ok for ok, _ in checks),
            next_label="Start",
        )
    if key in CHANNEL_KEYS:
        ok, channel, check = _channel_check(guild, data.get(key))
        is_dj = key == "dj_channel"
        content = texts.setup_channel_step(
            step_number(key, data),
            total,
            "DJ channel" if is_dj else "Log channel",
            texts.SETUP_DJ_CHANNEL_QUESTION if is_dj else texts.SETUP_LOG_CHANNEL_QUESTION,
            f"<#{data[key]}>" if data.get(key) else None,
            check,
        )
        select_id = ID_DJ_CHANNEL if is_dj else ID_LOG_CHANNEL
        return StepView(
            content,
            [select_id, ID_BACK, ID_NEXT],
            next_disabled=not ok,
            defaults={select_id: int(data[key])} if data.get(key) else {},
        )
    if key == "roles":
        ok, check = _role_check(guild, data)
        content = texts.setup_roles_step(
            step_number(key, data),
            total,
            _role_name(guild, data.get("dj_role_id")),
            _role_name(guild, data.get("invites_role_id")),
            check,
        )
        defaults = {}
        if data.get("dj_role_id"):
            defaults[ID_DJ_ROLE] = int(data["dj_role_id"])
        if data.get("invites_role_id"):
            defaults[ID_INVITES_ROLE] = int(data["invites_role_id"])
        return StepView(
            content,
            [ID_DJ_ROLE, ID_INVITES_ROLE, ID_CREATE_ROLE, ID_BACK, ID_NEXT],
            next_disabled=not ok,
            defaults=defaults,
        )
    if key == "rules":
        return await _render_rules(ctx, draft)
    if key == "management_channel":
        return await _render_management(ctx, guild, draft)
    if key == "announcement_channel":
        return _render_announcement(guild, draft)
    if key == "posters":
        return await _render_posters(ctx, guild, draft)
    if key == "discord_events":
        return _render_discord_events(guild, draft)
    if key == "dj_applications":
        return _render_dj_applications(draft)
    if key == "booking_rules":
        rules = await draft_rules(_db(ctx), draft.guild_id, data)
        return StepView(
            texts.setup_booking_rules_step(step_number(key, data), total, rules),
            [ID_SLOT_LIMIT_TOGGLE, ID_CUTOFF_TOGGLE, ID_RULES_CHANGE, ID_BACK, ID_NEXT],
            toggle_label=f"Slot limit: {'on' if rules.slot_limit_enabled else 'off'}",
            second_toggle_label=(
                f"Cancellation cutoff: {'on' if rules.cancel_cutoff_enabled else 'off'}"
            ),
        )
    if key in VALUE_STEPS:
        config_key = VALUE_STEPS[key]
        v = values(data)
        current = v[config_key]
        title, question = texts.setup_value_texts[config_key]
        note = None
        if key == "first_date":
            note = (
                "Used only while no scheduled event is ahead. Otherwise the schedule "
                "continues from the latest scheduled event."
            )
        other_label, hint = "Other", None
        if key == "start_time":
            other_label, hint = "Custom time", texts.SETUP_START_TIME_HINT
        if key == "timezone":
            abbr = zone_abbr(v["timezone"])
            note = (
                f"Start times are local time in {v['timezone']} (currently {abbr}): "
                f"{v['default_start_time']} stays {v['default_start_time']} all year."
            )
        return StepView(
            texts.setup_value_step(
                step_number(key, data), total, title, question,
                _value_label(config_key, v), note, hint,
            ),
            [ID_VALUE, ID_OTHER, ID_BACK, ID_NEXT],
            other_label=other_label,
            options=dropdown_options(config_key, current, _today_in(v["timezone"])),
            selected=_selected_value(config_key, current),
        )
    if key == "schedule":
        enabled = values(data)["event_schedule_enabled"]
        return StepView(
            texts.setup_schedule_step(step_number(key, data), total, enabled),
            [ID_SCHEDULE_TOGGLE, ID_BACK, ID_NEXT],
            toggle_label="Turn off" if enabled else "Turn on",
        )
    if key == "invites":
        on = values(data)["outreach_enabled"]
        return StepView(
            texts.setup_invites_step(step_number(key, data), total, values(data)),
            [ID_INVITES_TOGGLE, ID_INVITES_CHANGE, ID_BACK, ID_NEXT],
            toggle_label="Turn off" if on else "Turn on",
        )
    rerun = bool(data.get("rerun"))
    content = texts.setup_summary(
        await summary_lines(ctx, guild, data, draft.guild_id), rerun, total
    )
    return StepView(content, [ID_BACK, ID_SAVE if rerun else ID_ACTIVATE])


RULE_START_CHOICES = 10
RULE_LABEL_DATES = 25

Handler = Callable[[Any], Awaitable[None]]


class SetupWizardView(disnake.ui.View):
    """Persistent wizard controls for one step (all callbacks are stateless).

    Built with a StepView it shows that step's controls. Built without one it has no
    controls: it only serves its handlers and the access check. `registered_views`
    gives one view per step for `bot.add_view`, so every control id is routed here
    after a restart.
    """

    def __init__(self, ctx: "BotContext", step: StepView | None = None) -> None:
        super().__init__(timeout=None)
        self.ctx = ctx
        for cid in step.visible if step else []:
            self.add_item(self._make_item(cid, step))  # type: ignore[arg-type]

    def _make_item(self, cid: str, step: StepView) -> disnake.ui.Item:
        buttons: dict[str, tuple[str, disnake.ButtonStyle, Handler]] = {
            ID_BACK: ("Back", disnake.ButtonStyle.secondary, self.on_back),
            ID_NEXT: (step.next_label, disnake.ButtonStyle.primary, self.on_next),
            ID_CREATE_ROLE: (
                "Create it for me",
                disnake.ButtonStyle.secondary,
                self.on_create_role,
            ),
            ID_OTHER: (step.other_label, disnake.ButtonStyle.secondary, self.on_other),
            ID_LEGACY_EVENTS: ("Change", disnake.ButtonStyle.secondary, self.on_legacy),
            ID_LEGACY_ZONE: ("Time zone", disnake.ButtonStyle.secondary, self.on_legacy),
            ID_SCHEDULE_TOGGLE: (
                step.toggle_label,
                disnake.ButtonStyle.secondary,
                self.on_schedule_toggle,
            ),
            ID_RULE_ADD: ("Add rule", disnake.ButtonStyle.secondary, self.on_rule_add),
            ID_RULE_CANCEL: ("Cancel", disnake.ButtonStyle.secondary, self.on_rule_cancel),
            ID_INVITES_TOGGLE: (step.toggle_label, disnake.ButtonStyle.secondary, self.on_toggle),
            ID_INVITES_CHANGE: ("Change", disnake.ButtonStyle.secondary, self.on_invites_change),
            ID_SLOT_LIMIT_TOGGLE: (
                step.toggle_label,
                disnake.ButtonStyle.secondary,
                self.on_slot_limit_toggle,
            ),
            ID_CUTOFF_TOGGLE: (
                step.second_toggle_label,
                disnake.ButtonStyle.secondary,
                self.on_cutoff_toggle,
            ),
            ID_RULES_CHANGE: ("Change", disnake.ButtonStyle.secondary, self.on_rules_change),
            ID_ACTIVATE: ("Activate", disnake.ButtonStyle.success, self.on_activate),
            ID_SAVE: ("Save", disnake.ButtonStyle.success, self.on_save),
            ID_CHANGE: (texts.SETUP_CHANGE_BUTTON, disnake.ButtonStyle.primary, self.on_change),
            ID_MGMT_CLEAR: ("Clear", disnake.ButtonStyle.secondary, self.on_mgmt_clear),
            ID_ANN_CLEAR: ("Clear", disnake.ButtonStyle.secondary, self.on_ann_clear),
            ID_POSTER_TOGGLE: (
                step.toggle_label,
                disnake.ButtonStyle.secondary,
                self.on_poster_toggle,
            ),
            ID_POSTER_CLEAR: ("Clear", disnake.ButtonStyle.secondary, self.on_poster_clear),
            ID_DEVENTS_TOGGLE: (
                step.toggle_label,
                disnake.ButtonStyle.secondary,
                self.on_devents_toggle,
            ),
            ID_DJA_TOGGLE: (
                step.toggle_label,
                disnake.ButtonStyle.secondary,
                self.on_dja_toggle,
            ),
            ID_DJA_CLEAR: ("Clear", disnake.ButtonStyle.secondary, self.on_dja_clear),
            ID_DJA_REVIEW_TOGGLE: (
                step.second_toggle_label,
                disnake.ButtonStyle.secondary,
                self.on_dja_review_toggle,
            ),
            ID_MGMT_ALL: (
                texts.setup_mgmt_all_label(step.backfill_count),
                disnake.ButtonStyle.success
                if step.backfill_choice == "all"
                else disnake.ButtonStyle.secondary,
                self.on_mgmt_all,
            ),
            ID_MGMT_NEW: (
                "Only new",
                disnake.ButtonStyle.success
                if step.backfill_choice == "new"
                else disnake.ButtonStyle.secondary,
                self.on_mgmt_new,
            ),
        }
        if cid in buttons:
            label, style, handler = buttons[cid]
            item: disnake.ui.Item = disnake.ui.Button(label=label, style=style, custom_id=cid)
            if cid == ID_NEXT:
                item.disabled = step.next_disabled  # type: ignore[attr-defined]
            item.callback = handler  # type: ignore[method-assign,assignment]
            return item
        if cid == ID_VALUE:
            item = disnake.ui.StringSelect(
                custom_id=cid,
                placeholder="Pick a value",
                options=[
                    disnake.SelectOption(label=label, value=value, default=value == step.selected)
                    for label, value in step.options
                ]
                or [disnake.SelectOption(label="-", value="-")],
            )
            item.callback = self.on_value_select  # type: ignore[method-assign,assignment]
            return item
        if cid in (ID_RULE_REMOVE, ID_RULE_START):
            remove = cid == ID_RULE_REMOVE
            item = disnake.ui.StringSelect(
                custom_id=cid,
                placeholder="Remove a rule" if remove else "Pick the first event",
                options=[
                    disnake.SelectOption(label=label, value=value)
                    for label, value in step.options
                ]
                or [disnake.SelectOption(label="-", value="-")],
            )
            item.callback = self.on_rule_remove if remove else self.on_rule_start  # type: ignore[method-assign,assignment]
            return item
        default = step.defaults.get(cid)
        defaults = [disnake.Object(id=default)] if default else None
        if cid in (
            ID_DJ_CHANNEL, ID_LOG_CHANNEL, ID_MGMT_CHANNEL, ID_ANN_CHANNEL, ID_POSTER_CHANNEL,
            ID_DJA_CHANNEL,
        ):
            key = {
                ID_DJ_CHANNEL: "dj_channel",
                ID_LOG_CHANNEL: "log_channel",
                ID_MGMT_CHANNEL: MGMT_KEY,
                ID_ANN_CHANNEL: ANN_KEY,
                ID_POSTER_CHANNEL: POSTER_CHANNEL_KEY,
                ID_DJA_CHANNEL: DJA_CHANNEL_KEY,
            }[cid]
            types = [disnake.ChannelType.text]
            # a news channel is allowed too
            if cid in (ID_ANN_CHANNEL, ID_POSTER_CHANNEL, ID_DJA_CHANNEL):
                types.append(disnake.ChannelType.news)
            item = disnake.ui.ChannelSelect(
                custom_id=cid,
                placeholder="Select a channel",
                channel_types=types,
                default_values=defaults,  # type: ignore[arg-type]
            )
            item.callback = self._select_handler(self._choose_channel, key)  # type: ignore[method-assign,assignment]
            return item
        key = "dj_role_id" if cid == ID_DJ_ROLE else "invites_role_id"
        item = disnake.ui.RoleSelect(
            custom_id=cid,
            placeholder="Select the DJ role" if cid == ID_DJ_ROLE else "Select the invites role",
            default_values=defaults,  # type: ignore[arg-type]
        )
        item.callback = self._select_handler(self._choose_role, key)  # type: ignore[method-assign,assignment]
        return item

    @staticmethod
    def _select_handler(
        method: Callable[[Any, str], Awaitable[None]], key: str
    ) -> Handler:
        async def handler(inter: Any) -> None:
            await method(inter, key)

        return handler

    # --- access and state ---

    async def interaction_check(self, inter: disnake.MessageInteraction) -> bool:
        return await require_right(
            self.ctx, inter, "setup", non_admin_text=texts.SETUP_ONLY_ORGANIZERS
        )

    async def _draft(self, inter: Any) -> SetupDraft | None:
        """The open draft of this message; otherwise the refusal is sent and None returned."""
        draft = await load_draft(_db(self.ctx), inter.guild_id)
        refusal = _refusal(draft, inter.message.id)
        if refusal is not None:
            await _private(inter, refusal)
            return None
        return draft

    async def _show(self, inter: Any, draft: SetupDraft) -> None:
        """Persist the draft and edit the wizard message to the draft's step."""
        await save_draft(
            _db(self.ctx),
            draft.guild_id,
            draft.message_id,
            draft.channel_id,
            draft.step,
            draft.data,
        )
        view = await render_step(self.ctx, inter.guild, draft)
        await inter.edit_original_message(
            content=view.content, view=SetupWizardView(self.ctx, view)
        )

    async def _navigate(self, inter: Any, delta: int) -> None:
        await inter.response.defer()
        async with guild_lock(inter.guild_id):
            await self._navigate_locked(inter, delta)

    async def _navigate_locked(self, inter: Any, delta: int) -> None:
        draft = await self._draft(inter)
        if draft is None:
            return
        if delta > 0:
            view = await render_step(self.ctx, inter.guild, draft)
            if view.next_disabled:
                await self._show(inter, draft)  # refresh the checks, stay on this step
                return
        draft.step = next_step(draft.data, draft.step, delta)
        await self._show(inter, draft)

    async def _choose(self, inter: Any, key: str) -> None:
        await inter.response.defer()
        chosen = inter.values
        if not chosen:
            return
        async with guild_lock(inter.guild_id):
            await self._choose_locked(inter, key, chosen)

    async def _choose_locked(self, inter: Any, key: str, chosen: list[str]) -> None:
        draft = await self._draft(inter)
        if draft is None:
            return
        draft.data[key] = int(chosen[0])
        if key == MGMT_KEY:
            draft.data.pop(MGMT_BACKFILL_KEY, None)  # asked again for the new channel
        await self._show(inter, draft)

    async def _choose_channel(self, inter: Any, key: str) -> None:
        await self._choose(inter, key)

    async def _choose_role(self, inter: Any, key: str) -> None:
        await self._choose(inter, key)

    # --- control handlers ---

    async def on_back(self, inter: Any) -> None:
        await self._navigate(inter, -1)

    async def on_next(self, inter: Any) -> None:
        await self._navigate(inter, 1)

    async def on_create_role(self, inter: Any) -> None:
        await inter.response.defer()
        async with guild_lock(inter.guild_id):
            await self._create_role_locked(inter)

    async def _create_role_locked(self, inter: Any) -> None:
        draft = await self._draft(inter)
        if draft is None:
            return
        guild = inter.guild
        role = next((r for r in guild.roles if r.name == texts.INVITES_ROLE_NAME), None)
        if role is None:
            if not guild.me.guild_permissions.manage_roles:
                await _private(inter, texts.SETUP_CREATE_NEEDS_PERMISSION)
                return
            try:
                role = await guild.create_role(
                    name=texts.INVITES_ROLE_NAME, reason="RaveBot setup"
                )
            except disnake.HTTPException:
                logger.warning("Setup wizard: creating the invites role failed", exc_info=True)
                await _private(inter, texts.SETUP_CREATE_FAILED)
                return
        draft.data["invites_role_id"] = role.id
        await self._show(inter, draft)

    async def on_value_select(self, inter: Any) -> None:
        await inter.response.defer()
        chosen = inter.values
        if not chosen:
            return
        async with guild_lock(inter.guild_id):
            draft = await self._draft(inter)
            if draft is None:
                return
            config_key = VALUE_STEPS.get(step_key(draft.step))
            if config_key is None:
                await self._show(inter, draft)  # not a value step any more: show the current one
                return
            zone = values(draft.data)["timezone"]
            parsed, errors = parse_choice(config_key, chosen[0], _today_in(zone))
            if errors:
                await _private(inter, "\n".join(errors))
                return
            draft.data.update(parsed)
            await self._show(inter, draft)

    async def on_other(self, inter: Any) -> None:
        draft = await self._draft(inter)
        if draft is None:
            return
        config_key = VALUE_STEPS.get(step_key(draft.step))
        if config_key is None:
            return
        v = values(draft.data)
        today = _today_in(v["timezone"])

        def parser(raw: dict[str, str]) -> tuple[dict[str, Any], list[str]]:
            return parse_choice(config_key, raw.get("v", ""), today)

        await inter.response.send_modal(
            ValuesModal(
                self,
                inter.message.id,
                texts.setup_value_texts[config_key][0],
                f"setup_value:{inter.message.id}",
                [("v", FIELD_LABELS[config_key], str(v[config_key]))],
                parser,
                max_length=TEXT_MAX_LENGTH.get(config_key, 40),
                required=config_key not in TEXT_KEYS,
            )
        )

    async def on_invites_change(self, inter: Any) -> None:
        draft = await self._draft(inter)
        if draft is None:
            return
        v = values(draft.data)
        await inter.response.send_modal(
            ValuesModal(
                self,
                inter.message.id,
                "Automatic invites",
                f"setup_invites:{inter.message.id}",
                [
                    ("days", "Days before an event", str(v["outreach_days_before"])),
                    ("hours", "Hours between invites", str(v["outreach_cooldown_hours"])),
                ],
                parse_invites_fields,
            )
        )

    async def on_toggle(self, inter: Any) -> None:
        await inter.response.defer()
        async with guild_lock(inter.guild_id):
            draft = await self._draft(inter)
            if draft is None:
                return
            draft.data["outreach_enabled"] = not values(draft.data)["outreach_enabled"]
            await self._show(inter, draft)

    async def _flip_rule(self, inter: Any, key: str) -> None:
        await inter.response.defer()
        async with guild_lock(inter.guild_id):
            draft = await self._draft(inter)
            if draft is None:
                return
            rules = dataclasses.asdict(
                await draft_rules(_db(self.ctx), draft.guild_id, draft.data)
            )
            rules[key] = not rules[key]
            draft.data.update(rules)  # an older draft gets all four keys here
            await self._show(inter, draft)

    async def on_slot_limit_toggle(self, inter: Any) -> None:
        await self._flip_rule(inter, "slot_limit_enabled")

    async def on_cutoff_toggle(self, inter: Any) -> None:
        await self._flip_rule(inter, "cancel_cutoff_enabled")

    async def on_rules_change(self, inter: Any) -> None:
        draft = await self._draft(inter)
        if draft is None:
            return
        rules = await draft_rules(_db(self.ctx), draft.guild_id, draft.data)
        await inter.response.send_modal(
            ValuesModal(
                self,
                inter.message.id,
                "Booking rules",
                f"setup_rules:{inter.message.id}",
                [
                    ("limit", "Slots per DJ and event", str(rules.slot_limit_max)),
                    ("cutoff", "Minutes before the event start",
                     str(rules.cancel_cutoff_minutes)),
                ],
                parse_rules_fields,
            )
        )

    async def on_legacy(self, inter: Any) -> None:
        """A control of an old wizard message: show the draft's current step instead."""
        await inter.response.defer()
        async with guild_lock(inter.guild_id):
            draft = await self._draft(inter)
            if draft is not None:
                await self._show(inter, draft)

    async def on_schedule_toggle(self, inter: Any) -> None:
        await inter.response.defer()
        async with guild_lock(inter.guild_id):
            draft = await self._draft(inter)
            if draft is None:
                return
            enabled = values(draft.data)["event_schedule_enabled"]
            draft.data["event_schedule_enabled"] = not enabled
            await self._show(inter, draft)

    # --- rules step ---

    async def on_rule_add(self, inter: Any) -> None:
        draft = await self._draft(inter)
        if draft is None:
            return
        if len(draft.data.get("rules") or []) >= setup_rules.MAX_RULES:
            await _private(inter, texts.SETUP_RULES_FULL)
            return
        await inter.response.send_modal(
            setup_rules.RuleModal(inter.message.id, self.on_rule_submitted)
        )

    async def on_rule_submitted(self, inter: Any, message_id: int, answers: dict[str, Any]) -> None:
        """The Add rule popup was sent: keep the rule until its start event is picked."""
        if not await require_right(
            self.ctx, inter, "setup", non_admin_text=texts.SETUP_ONLY_ORGANIZERS
        ):
            return
        pending, error = setup_rules.parse_rule_fields(answers)
        if pending is None:
            await _private(inter, error or texts.SETUP_ERROR)
            return
        await inter.response.defer(with_message=False)
        async with guild_lock(inter.guild_id):
            draft = await load_draft(_db(self.ctx), inter.guild_id)
            refusal = _refusal(draft, message_id)
            if refusal is not None or draft is None:
                await _private(inter, refusal or texts.SETUP_ALREADY_DONE)
                return
            draft.data["rule_pending"] = pending
            await self._show(inter, draft)

    async def on_rule_start(self, inter: Any) -> None:
        await inter.response.defer()
        chosen = inter.values
        if not chosen:
            return
        async with guild_lock(inter.guild_id):
            draft = await self._draft(inter)
            if draft is None:
                return
            data = draft.data
            pending = data.get("rule_pending")
            if pending is None:
                await self._show(inter, draft)
                return
            dates = await _grid_dates(self.ctx, draft.guild_id, data, RULE_START_CHOICES)
            labels = date_labels(dates)
            try:
                anchor = datetime.date.fromisoformat(chosen[0])
            except ValueError:
                anchor = None
            if anchor is None or anchor not in labels:
                await _private(inter, texts.RULE_ANCHOR_NOT_UPCOMING)
                return
            rule = Rule(None, pending["field"], pending["value"], pending["every"], anchor)
            existing = setup_rules.numbered_rules(data)
            found = setup_rules.conflicts(rule, existing, values(data)["event_interval_days"])
            if found:
                await _private(
                    inter,
                    texts.rule_conflict(
                        [
                            (
                                r.id,
                                setup_rules.rule_summary(r, _anchor_label(labels, r.anchor)),
                            )
                            for r in found
                        ]
                    ),
                )
                return
            data["rules"] = [*(data.get("rules") or []), setup_rules.rule_to_dict(rule)]
            data.pop("rule_pending", None)
            await self._show(inter, draft)

    async def on_rule_cancel(self, inter: Any) -> None:
        await inter.response.defer()
        async with guild_lock(inter.guild_id):
            draft = await self._draft(inter)
            if draft is None:
                return
            draft.data.pop("rule_pending", None)
            await self._show(inter, draft)

    async def on_rule_remove(self, inter: Any) -> None:
        await inter.response.defer()
        chosen = inter.values
        if not chosen:
            return
        async with guild_lock(inter.guild_id):
            draft = await self._draft(inter)
            if draft is None:
                return
            rules = list(draft.data.get("rules") or [])
            try:
                rules.pop(int(chosen[0]))
            except (ValueError, IndexError):
                await _private(inter, texts.SETUP_RULES_STALE)
                return
            draft.data["rules"] = rules
            await self._show(inter, draft)

    async def _update_draft(self, inter: Any, change: Callable[[dict[str, Any]], None]) -> None:
        await inter.response.defer()
        async with guild_lock(inter.guild_id):
            draft = await self._draft(inter)
            if draft is None:
                return
            change(draft.data)
            await self._show(inter, draft)

    async def on_mgmt_clear(self, inter: Any) -> None:
        def clear(data: dict[str, Any]) -> None:
            data.pop(MGMT_KEY, None)
            data.pop(MGMT_BACKFILL_KEY, None)

        await self._update_draft(inter, clear)

    async def on_ann_clear(self, inter: Any) -> None:
        await self._update_draft(inter, lambda data: data.pop(ANN_KEY, None))

    async def on_poster_toggle(self, inter: Any) -> None:
        await self._update_draft(
            inter, lambda data: data.__setitem__(POSTER_ON_KEY, not data.get(POSTER_ON_KEY))
        )

    async def on_devents_toggle(self, inter: Any) -> None:
        await self._update_draft(
            inter,
            lambda data: data.__setitem__(DISCORD_EVENTS_KEY, not data.get(DISCORD_EVENTS_KEY)),
        )

    async def on_dja_toggle(self, inter: Any) -> None:
        await self._update_draft(
            inter, lambda data: data.__setitem__(DJA_ENABLED_KEY, not data.get(DJA_ENABLED_KEY))
        )

    async def on_dja_review_toggle(self, inter: Any) -> None:
        await self._update_draft(
            inter,
            lambda data: data.__setitem__(DJA_REVIEW_KEY, not data.get(DJA_REVIEW_KEY, True)),
        )

    async def on_dja_clear(self, inter: Any) -> None:
        await self._update_draft(inter, lambda data: data.pop(DJA_CHANNEL_KEY, None))

    async def on_poster_clear(self, inter: Any) -> None:
        await self._update_draft(inter, lambda data: data.pop(POSTER_CHANNEL_KEY, None))

    async def on_mgmt_all(self, inter: Any) -> None:
        await self._update_draft(inter, lambda data: data.__setitem__(MGMT_BACKFILL_KEY, "all"))

    async def on_mgmt_new(self, inter: Any) -> None:
        await self._update_draft(inter, lambda data: data.__setitem__(MGMT_BACKFILL_KEY, "new"))

    async def on_activate(self, inter: Any) -> None:
        await inter.response.defer()
        await activate_from_draft(self.ctx, inter)

    async def on_save(self, inter: Any) -> None:
        await inter.response.defer()
        await save_from_draft(self.ctx, inter)

    async def on_change(self, inter: Any) -> None:
        await inter.response.defer()
        async with guild_lock(inter.guild_id):
            existing = await load_draft(_db(self.ctx), inter.guild_id)
            if existing is not None and existing.message_id != inter.message.id:
                await _private(
                    inter, texts.SETUP_ALREADY_OPEN.format(url=_jump_url(inter, existing))
                )
                return
            draft = existing or SetupDraft(
                inter.guild_id,
                inter.message.id,
                inter.channel_id,
                0,
                await prefilled_data(_db(self.ctx), inter.guild_id, inter.guild),
            )
            await self._show(inter, draft)


class ValuesModal(disnake.ui.Modal):
    """A popup with short text fields; valid input goes into the draft, nothing else."""

    def __init__(
        self,
        view: SetupWizardView,
        message_id: int,
        title: str,
        custom_id: str,
        fields: list[tuple[str, str, str]],
        parser: Callable[[dict[str, str]], tuple[dict[str, Any], list[str]]],
        max_length: int = 40,
        required: bool = True,
    ) -> None:
        self._wizard = view
        self._message_id = message_id
        self._parser = parser
        super().__init__(
            title=title,
            custom_id=custom_id,
            components=[
                disnake.ui.TextInput(
                    label=label,
                    custom_id=fid,
                    value=current,
                    max_length=max_length,
                    required=required,
                )
                for fid, label, current in fields
            ],
        )

    async def callback(self, inter: disnake.ModalInteraction) -> None:
        ctx = self._wizard.ctx
        if not await require_right(ctx, inter, "setup", non_admin_text=texts.SETUP_ONLY_ORGANIZERS):
            return
        parsed, errors = self._parser(dict(inter.text_values))
        if errors:
            await _private(inter, "\n".join(errors))
            return
        # Update the wizard message (the modal came from it) instead of posting a new one
        await inter.response.defer(with_message=False)
        guild_id: Any = inter.guild_id
        async with guild_lock(guild_id):
            draft = await load_draft(_db(ctx), guild_id)
            refusal = _refusal(draft, self._message_id)
            if refusal is not None or draft is None:
                await _private(inter, refusal or texts.SETUP_ALREADY_DONE)
                return
            draft.data.update(parsed)
            await self._wizard._show(inter, draft)


def registered_views(ctx: "BotContext") -> list[SetupWizardView]:
    """One view per step plus the entry view, for `bot.add_view` (persistence)."""
    views = [entry_view(ctx)]
    for step in range(len(STEPS)):
        # Control ids per step; the content is irrelevant for routing.
        probe = SetupDraft(0, 0, 0, step, {"rerun": step == len(STEPS) - 1})
        views.append(SetupWizardView(ctx, _layout(probe)))
    views.append(SetupWizardView(ctx, _layout(SetupDraft(0, 0, 0, len(STEPS) - 1, {}))))
    views.append(SetupWizardView(ctx, StepView("", [ID_LEGACY_EVENTS, ID_LEGACY_ZONE])))
    return views


def _layout(draft: SetupDraft) -> StepView:
    """Control ids of a step without any checks (no Discord or database access)."""
    key = step_key(draft.step)
    layouts: dict[str, list[str]] = {
        "welcome": [ID_NEXT],
        "dj_channel": [ID_DJ_CHANNEL, ID_BACK, ID_NEXT],
        "log_channel": [ID_LOG_CHANNEL, ID_BACK, ID_NEXT],
        "roles": [ID_DJ_ROLE, ID_INVITES_ROLE, ID_CREATE_ROLE, ID_BACK, ID_NEXT],
        "schedule": [ID_SCHEDULE_TOGGLE, ID_BACK, ID_NEXT],
        "rules": [ID_RULE_REMOVE, ID_RULE_START, ID_RULE_ADD, ID_RULE_CANCEL, ID_BACK, ID_NEXT],
        "invites": [ID_INVITES_TOGGLE, ID_INVITES_CHANGE, ID_BACK, ID_NEXT],
        "management_channel": [
            ID_MGMT_CHANNEL, ID_MGMT_CLEAR, ID_MGMT_ALL, ID_MGMT_NEW, ID_BACK, ID_NEXT,
        ],
        "announcement_channel": [ID_ANN_CHANNEL, ID_ANN_CLEAR, ID_BACK, ID_NEXT],
        "posters": [ID_POSTER_TOGGLE, ID_POSTER_CHANNEL, ID_POSTER_CLEAR, ID_BACK, ID_NEXT],
        "booking_rules": [
            ID_SLOT_LIMIT_TOGGLE, ID_CUTOFF_TOGGLE, ID_RULES_CHANGE, ID_BACK, ID_NEXT,
        ],
        "discord_events": [ID_DEVENTS_TOGGLE, ID_BACK, ID_NEXT],
        "dj_applications": [
            ID_DJA_TOGGLE, ID_DJA_CHANNEL, ID_DJA_CLEAR, ID_DJA_REVIEW_TOGGLE, ID_BACK, ID_NEXT,
        ],
        "summary": [ID_BACK, ID_SAVE if draft.data.get("rerun") else ID_ACTIVATE],
    }
    if key in VALUE_STEPS:
        return StepView("", [ID_VALUE, ID_OTHER, ID_BACK, ID_NEXT])
    return StepView("", layouts[key])


def entry_view(ctx: "BotContext") -> SetupWizardView:
    """The view of the "already active" message: only the Change settings button."""
    return SetupWizardView(ctx, StepView("", [ID_CHANGE]))


def _jump_url(inter: Any, draft: SetupDraft) -> str:
    return f"https://discord.com/channels/{inter.guild_id}/{draft.channel_id}/{draft.message_id}"


async def _private(inter: Any, text: str) -> None:
    try:
        if inter.response.is_done():
            await inter.followup.send(text, ephemeral=True)
        else:
            await inter.response.send_message(text, ephemeral=True)
    except disnake.HTTPException:
        logger.warning("Setup wizard: could not send a private reply", exc_info=True)


def _stored_int(raw: str | None, default: int, maximum: int | None = None) -> int:
    try:
        value = int(raw) if raw is not None else default
    except ValueError:
        return default
    if value < 1 or (maximum is not None and value > maximum):
        return default
    return value


async def prefilled_data(
    db: Any, guild_id: int, guild: Any = None, rerun: bool = True
) -> dict[str, Any]:
    """Draft data from every stored value (default where missing or invalid)."""
    data: dict[str, Any] = {
        "rerun": rerun,
        DRAFT_MARKER: True,
        STEPS_MARKER: True,
        STEPS_V4_MARKER: True,
        STEPS_V5_MARKER: True,
        STEPS_V6_MARKER: True,
        STEPS_V7_MARKER: True,
        STEPS_V8_MARKER: True,
        STEPS_V9_MARKER: True,
    }
    for key in (*CHANNEL_KEYS, *ROLE_KEYS):
        raw = await db_config.get_value(db, guild_id, key)
        if raw is not None:
            try:
                data[key] = int(raw)
            except ValueError:
                pass
    if guild is not None:
        # Servers set up before the wizard use the old role names
        from bot.services import roles

        if "dj_role_id" not in data:
            role = await roles.get_dj_role(db, guild)
            if role is not None:
                data["dj_role_id"] = role.id
        if "invites_role_id" not in data:
            role = await roles.get_invites_role(db, guild)
            if role is not None:
                data["invites_role_id"] = role.id
    for key in _INT_VALUE_KEYS:
        maximum = MAX_SLOTS if key == "slots_per_event" else None
        data[key] = _stored_int(
            await db_config.get_value(db, guild_id, key), DEFAULT_VALUES[key], maximum
        )
    start = parse_hhmm(await db_config.get_value(db, guild_id, "default_start_time") or "")
    data["default_start_time"] = start or DEFAULT_VALUES["default_start_time"]
    zone = await db_config.get_value(db, guild_id, "timezone")
    data["timezone"] = zone if zone and is_valid_timezone(zone) else DEFAULT_TIMEZONE
    data["orig_timezone"] = data["timezone"]
    raw_mgmt = await db_config.get_value(db, guild_id, MGMT_KEY)
    try:
        if raw_mgmt:
            data[MGMT_KEY] = int(raw_mgmt)
    except ValueError:
        pass
    data["orig_management_channel"] = data.get(MGMT_KEY)
    raw_ann = await db_config.get_value(db, guild_id, ANN_KEY)
    try:
        if raw_ann:
            data[ANN_KEY] = int(raw_ann)
    except ValueError:
        pass
    data.update(await _stored_poster_data(db, guild_id))
    data["orig_poster_enabled"] = data[POSTER_ON_KEY]
    data["orig_poster_channel"] = data.get(POSTER_CHANNEL_KEY)
    data.update(await _stored_devents_data(db, guild_id))
    data.update(await _stored_dja_data(db, guild_id))
    data["orig_invites_role_id"] = data.get("invites_role_id")
    data["outreach_enabled"] = parse_outreach_enabled(
        await db_config.get_value(db, guild_id, "outreach_enabled")
    )
    data["event_schedule_enabled"] = parse_outreach_enabled(
        await db_config.get_value(db, guild_id, "event_schedule_enabled")
    )
    first_date, _ = parse_choice(
        "first_event_date",
        await db_config.get_value(db, guild_id, "first_event_date") or "",
        _today_in(data["timezone"]),
    )
    data["first_event_date"] = first_date.get("first_event_date", "")
    data["orig_event_interval_days"] = data["event_interval_days"]
    data["orig_first_event_date"] = data["first_event_date"]
    data["default_genre"] = await db_rules.get_default(db, guild_id, "genre") or ""
    data["default_location"] = await db_rules.get_default(db, guild_id, "location") or ""
    data["rules"] = [
        setup_rules.rule_to_dict(r) for r in await db_rules.list_rules(db, guild_id)
    ]
    data.update(dataclasses.asdict(await load_rules(db, guild_id)))
    return data


async def _stored_poster_data(db: Any, guild_id: int) -> dict[str, Any]:
    """The stored poster switch and image channel as draft data (channel only if valid)."""
    raw_on = await db_config.get_value(db, guild_id, POSTER_ON_KEY)
    found: dict[str, Any] = {POSTER_ON_KEY: (raw_on or "").strip().lower() == "true"}
    raw_channel = await db_config.get_value(db, guild_id, POSTER_CHANNEL_KEY)
    try:
        if raw_channel:
            found[POSTER_CHANNEL_KEY] = int(raw_channel)
    except ValueError:
        pass
    return found


async def _stored_devents_data(db: Any, guild_id: int) -> dict[str, Any]:
    """The stored Discord events switch as draft data (a missing key means off)."""
    raw = await db_config.get_value(db, guild_id, DISCORD_EVENTS_KEY)
    return {DISCORD_EVENTS_KEY: (raw or "").strip().lower() == "true"}


async def _stored_dja_data(db: Any, guild_id: int) -> dict[str, Any]:
    """The stored DJ applications switch, channel and review mode as draft data."""
    on = await db_config.get_value(db, guild_id, DJA_ENABLED_KEY)
    review = await db_config.get_value(db, guild_id, DJA_REVIEW_KEY)
    found: dict[str, Any] = {
        DJA_ENABLED_KEY: (on or "").strip().lower() == "true",
        DJA_REVIEW_KEY: True if review is None else review.strip().lower() == "true",
    }
    raw_channel = await db_config.get_value(db, guild_id, DJA_CHANNEL_KEY)
    try:
        if raw_channel:
            found[DJA_CHANNEL_KEY] = int(raw_channel)
    except ValueError:
        pass
    return found


def _complete(data: dict[str, Any]) -> bool:
    return all(data.get(key) is not None for key in (*CHANNEL_KEYS, *ROLE_KEYS))


async def _write_all(db: Any, guild_id: int, data: dict[str, Any]) -> None:
    """Write every setting of the draft and apply the time zone."""
    v = values(data)
    for key in (*CHANNEL_KEYS, *ROLE_KEYS):
        await db_config.set_value(db, guild_id, key, str(data[key]))
    for key, value in v.items():
        if key in _SCHEDULE_TEXT_KEYS:
            continue
        text = ("true" if value else "false") if isinstance(value, bool) else str(value)
        await db_config.set_value(db, guild_id, key, text)
    if data.get(MGMT_KEY) is not None:
        await db_config.set_value(db, guild_id, MGMT_KEY, str(data[MGMT_KEY]))
    else:
        await db_config.delete_value(db, guild_id, MGMT_KEY)  # skipped or cleared: off
    if data.get(ANN_KEY) is not None:
        await db_config.set_value(db, guild_id, ANN_KEY, str(data[ANN_KEY]))
    else:
        await db_config.delete_value(db, guild_id, ANN_KEY)  # skipped or cleared: off
    await db_config.set_value(
        db, guild_id, POSTER_ON_KEY, "true" if data.get(POSTER_ON_KEY) else "false"
    )
    if data.get(POSTER_CHANNEL_KEY) is not None:
        await db_config.set_value(db, guild_id, POSTER_CHANNEL_KEY, str(data[POSTER_CHANNEL_KEY]))
    else:
        await db_config.delete_value(db, guild_id, POSTER_CHANNEL_KEY)  # skipped or cleared
    await db_config.set_value(
        db, guild_id, DISCORD_EVENTS_KEY, "true" if data.get(DISCORD_EVENTS_KEY) else "false"
    )
    # A feature with a required setting missing is stored as off (the admin page refuses too).
    dja_on = bool(data.get(DJA_ENABLED_KEY)) and not _dja_missing(data)
    await db_config.set_value(db, guild_id, DJA_ENABLED_KEY, "true" if dja_on else "false")
    if data.get(DJA_CHANNEL_KEY) is not None:
        await db_config.set_value(db, guild_id, DJA_CHANNEL_KEY, str(data[DJA_CHANNEL_KEY]))
    else:
        await db_config.delete_value(db, guild_id, DJA_CHANNEL_KEY)
    await db_config.set_value(
        db, guild_id, DJA_REVIEW_KEY, "true" if data.get(DJA_REVIEW_KEY, True) else "false"
    )
    await save_rules(db, guild_id, await draft_rules(db, guild_id, data))
    set_timezone(v["timezone"])


def _comparable(key: str, value: Any) -> Any:
    """A value of a draft or of stored data as it is compared for the history."""
    if key == "rules":
        return sorted(
            (r.get("field"), r.get("value"), r.get("every"), r.get("anchor"))
            for r in (value or [])
        )
    if isinstance(value, bool):
        return value
    return value if value not in ("", None) else None


def _changed_settings(before: dict[str, Any], data: dict[str, Any]) -> list[str]:
    """The names of the settings the draft would change from the stored data `before`.

    A key the draft does not carry (a draft from an older wizard) is left alone, except
    the optional channels: a missing one means off.
    """
    after = values(data)
    optional = (MGMT_KEY, ANN_KEY, POSTER_CHANNEL_KEY, DJA_CHANNEL_KEY)
    dja_on = bool(data.get(DJA_ENABLED_KEY)) and not _dja_missing(data)
    names: list[str] = []
    for key, label in SETTING_LABELS:
        if key == DJA_ENABLED_KEY:
            new: Any = dja_on
        elif key in after:
            new = after[key]
        elif key in data:
            new = data[key]
        elif key in optional:
            new = None
        else:
            continue
        if _comparable(key, before.get(key)) != _comparable(key, new):
            names.append(label)
    return names


def _setup_summary(names: list[str]) -> str:
    listed = shorten(", ".join(names), SUMMARY_NAMES_LIMIT)
    return f"changed {len(names)} setting(s) in the setup wizard: {listed}"


async def _record_setup(
    ctx: "BotContext", inter: Any, before: dict[str, Any] | None, data: dict[str, Any]
) -> None:
    """One history entry for a wizard save or activation that changed settings."""
    if before is None:
        return
    names = _changed_settings(before, data)
    if names:
        await record_for_user(ctx, inter.author, "setup", _setup_summary(names), count=len(names))


async def _stored_before(ctx: "BotContext", guild_id: int) -> dict[str, Any] | None:
    """The stored settings as draft data, for the history; None when they cannot be read."""
    try:
        return await prefilled_data(_db(ctx), guild_id)
    except Exception:
        logger.warning("Setup wizard: could not read the stored settings", exc_info=True)
        return None


def _grid_changed(data: dict[str, Any]) -> bool:
    """Whether the interval or the first date differ from the stored ones."""
    v = values(data)
    return (
        data.get("orig_event_interval_days", v["event_interval_days"]) != v["event_interval_days"]
        or data.get("orig_first_event_date", v["first_event_date"]) != v["first_event_date"]
    )


_ORIGIN_WINDOW = schedule_settings.ORIGIN_WINDOW  # the name the wizard tests use


def _draft_grid(data: dict[str, Any]) -> GridSettings:
    """The draft's schedule grid."""
    v = values(data)
    return GridSettings(
        enabled=bool(v["event_schedule_enabled"]),
        interval_days=v["event_interval_days"],
        first_date=_first_date(data),
        lookahead=v["event_lookahead_count"],
    )


async def _draft_rule_list(ctx: "BotContext", guild_id: int, data: dict[str, Any]) -> list[Rule]:
    """The draft's rules with their stored ids (None for new ones)."""
    if "rules" in data:
        return setup_rules.stored_rules(data)
    # A draft from before rules existed: the stored rules still move with the grid
    return await db_rules.list_rules(_db(ctx), guild_id)


async def _draft_schedule(
    ctx: "BotContext", guild_id: int, data: dict[str, Any]
) -> tuple[list[Rule] | None, str | None]:
    """The draft's rules to store, see `schedule_settings.prepare_rules`."""
    return await schedule_settings.prepare_rules(
        ctx,
        guild_id,
        await _draft_rule_list(ctx, guild_id, data),
        _draft_grid(data),
        _grid_changed(data),
    )


async def _store_draft_schedule(
    db: Any, guild_id: int, data: dict[str, Any], rules: list[Rule] | None
) -> None:
    """Replace the stored rules with the draft's and write the defaults (one transaction).

    A draft without a "rules" key (saved before rules existed) leaves the stored rules
    alone, unless the grid changed: then they are stored re-anchored. A missing default
    key leaves that stored default alone.
    """
    if rules is None:
        return
    replace = "rules" in data or _grid_changed(data)
    await schedule_settings.store_schedule(
        db, guild_id, rules if replace else None, schedule_settings.defaults_from(data)
    )


async def _offer_apply(ctx: "BotContext", inter: Any, guild_id: int) -> None:
    """Follow-up with the apply choice when the new rules change upcoming events."""
    service = ctx.schedule_service
    if service is None:
        return
    try:
        pending = await service.pending_changes(guild_id)
        if not pending:
            return
        view = ApplyChangesView(ctx, guild_id, inter.author.id, pending, opened_by="setup")
        view.origin = inter
        await inter.followup.send(
            view.content(texts.SETUP_APPLY_INTRO), view=view, ephemeral=True
        )
    except Exception:
        logger.warning("Setup wizard: could not offer the apply choice", exc_info=True)


async def activate_from_draft(ctx: "BotContext", inter: Any) -> None:
    """First activation: write the keys, set the flag, run the effects exactly once."""
    guild_id = inter.guild_id
    db = _db(ctx)
    if await refuse_in_maintenance(inter, ctx):
        return
    async with guild_lock(guild_id):
        if await refuse_in_maintenance(inter, ctx):  # started while this waited
            return
        draft = await load_draft(db, guild_id)
        refusal = _refusal(draft, inter.message.id)
        if refusal is None and draft is not None and draft.data.get("rerun"):
            refusal = texts.SETUP_ALREADY_DONE
        if refusal is not None or draft is None:
            await _private(inter, refusal or texts.SETUP_ALREADY_DONE)
            return
        if not _complete(draft.data):
            await _private(inter, texts.SETUP_MISSING_VALUES)
            return
        rules, refusal = await _draft_schedule(ctx, guild_id, draft.data)
        if refusal is not None:
            await _private(inter, refusal)
            return
        try:
            # An explicit "false" first: a failure below must not leave a half-written
            # setup that the legacy rule (both channels stored) would count as active.
            await db_config.set_value(db, guild_id, activation.ACTIVE_KEY, "false")
            before = await _stored_before(ctx, guild_id)
            await _apply_management_backfill(ctx, draft.data, "new")
            await _write_all(db, guild_id, draft.data)
            await _store_draft_schedule(db, guild_id, draft.data, rules)
            await activation.set_active(db, guild_id)
            created, posted = await _run_effects(ctx, guild_id)
            await delete_draft(db, guild_id)
            await _apply_management_backfill(ctx, draft.data, "all")
            await _poster_settings_changed(ctx, inter, draft.data)
            await _sync_dj_applications(ctx)
        except Exception:
            logger.exception("Setup wizard: activation failed")
            await _private(inter, texts.SETUP_ERROR)
            return
        await _record_setup(ctx, inter, before, draft.data)
        await inter.edit_original_message(
            content=texts.setup_active_message(
                created, posted, f"<#{draft.data['dj_channel']}>"
            )
            + _dja_note(draft.data),
            view=None,
        )


async def _apply_management_backfill(
    ctx: "BotContext", data: dict[str, Any], mode: Literal["all", "new"]
) -> None:
    """Run the one-time backfill the admin chose, if it is `mode`; never raises.

    "new" runs before the channel is stored (its suppressed records must exist before
    a poll could post those events); "all" runs after the channel is stored.
    """
    if data.get(MGMT_BACKFILL_KEY) != mode:
        return
    channel = data.get(MGMT_KEY)
    service = getattr(ctx, "management_lineup_service", None)
    if channel is None or service is None:
        return
    try:
        count = await service.backfill(mode, channel_id=int(channel))
        logger.info("Setup wizard: management lineup backfill %r handled %s events", mode, count)
    except Exception:
        logger.exception("Setup wizard: management lineup backfill %r failed", mode)


async def _poster_settings_changed(ctx: "BotContext", inter: Any, data: dict[str, Any]) -> None:
    """Start the poster channel scan like /poster channel does; never raises.

    Does nothing when neither the switch nor the channel differ from the stored state
    the draft started from (no stored state known: the first activation).
    """
    enabled = bool(data.get(POSTER_ON_KEY))
    channel = data.get(POSTER_CHANNEL_KEY)
    channel_changed = channel != data.get("orig_poster_channel")
    if not channel_changed and enabled == bool(data.get("orig_poster_enabled")):
        return
    try:
        cog = inter.bot.get_cog("PosterCog")
        if cog is not None:
            await cog._try_scan(force=channel_changed)
        service = getattr(ctx, "poster_service", None)
        if service is not None:
            service.notify_changed()
    except Exception:
        logger.warning("Setup wizard: could not start the poster scan", exc_info=True)


async def _sync_dj_applications(ctx: "BotContext") -> None:
    """Post or remove the Apply message and reconcile open applications; never raises."""
    service = getattr(ctx, "dj_application_service", None)
    if service is None:
        return
    for name in ("sync_apply_message", "reconcile"):
        try:
            await getattr(service, name)()
        except Exception:
            logger.warning("Setup wizard: DJ applications %s failed", name, exc_info=True)


async def _run_effects(ctx: "BotContext", guild_id: int) -> tuple[int, bool]:
    """Create the missing future events and post the first Lineup Update.

    The event list is loaded by replenish_events inside its lock, so a poll running at
    the same time cannot leave this call with a stale list. During maintenance (an
    import replaces the events) replenish_events creates nothing.
    Returns (events created, whether the Lineup Update was posted).
    """
    created = await replenish_events(ctx, guild_id)
    posted = False
    if ctx.lineup_service is not None:
        events = await db_events.list_events(_db(ctx))
        posted = bool(await ctx.lineup_service.refresh(events))
    return created, posted


async def save_from_draft(ctx: "BotContext", inter: Any) -> None:
    """Re-run: store the changed values; no events are created and nothing is reposted."""
    guild_id = inter.guild_id
    if await refuse_in_maintenance(inter, ctx):
        return
    async with guild_lock(guild_id):
        if await refuse_in_maintenance(inter, ctx):  # started while this waited
            return
        draft = await load_draft(_db(ctx), guild_id)
        refusal = _refusal(draft, inter.message.id)
        if refusal is None and draft is not None and not draft.data.get("rerun"):
            refusal = texts.SETUP_NOT_A_RERUN
        if refusal is not None or draft is None:
            await _private(inter, refusal or texts.SETUP_ALREADY_DONE)
            return
        if not _complete(draft.data):
            await _private(inter, texts.SETUP_MISSING_VALUES)
            return
        rules, refusal = await _draft_schedule(ctx, guild_id, draft.data)
        if refusal is not None:
            await _private(inter, refusal)
            return
        try:
            before = await _stored_before(ctx, guild_id)
            await _apply_management_backfill(ctx, draft.data, "new")
            await _write_all(_db(ctx), guild_id, draft.data)
            await _store_draft_schedule(_db(ctx), guild_id, draft.data, rules)
            await delete_draft(_db(ctx), guild_id)
            await _apply_management_backfill(ctx, draft.data, "all")
            await _poster_settings_changed(ctx, inter, draft.data)
            await _sync_dj_applications(ctx)
        except Exception:
            logger.exception("Setup wizard: saving failed")
            await _private(inter, texts.SETUP_ERROR)
            return
        await _record_setup(ctx, inter, before, draft.data)
        await inter.edit_original_message(
            content=texts.SETUP_SAVED + _dja_note(draft.data), view=None
        )
        if rules is not None:
            await _offer_apply(ctx, inter, guild_id)


_load_draft = load_draft  # the name the wizard code and its tests use
