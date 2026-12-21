"""Data service for the admin page: admins, Notion recovery, backup, Notion sync.

Backup import, rebuild and the upgrade import retry are serialised by bot/maintenance.py
(R20); the functions they call refuse with an ActionResult while another one runs, so
no lock is added here. Every database read uses short pool calls; no connection is held
across a long operation.
"""
import dataclasses
import datetime
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import disnake

from bot import maintenance as maintenance_ops
from bot.backup.export import export_database
from bot.backup.restore import import_database
from bot.context import BotContext, require_db
from bot.db import announcements as db_ann
from bot.db import config as config_db
from bot.db import dj_applications as db_dj_apps
from bot.db import events as db_events
from bot.db import history as db_history
from bot.db import issues, outbox
from bot.db.announcements import AnnouncementRule
from bot.db.djs import get_dj_row
from bot.db.issues import IssueRow
from bot.db.outbox import OutboxStats
from bot.guild import home_guild, home_guild_id
from bot.notion.models import EventInfo
from bot.policy import BookingRules, current_rules, parse_rules_form, save_rules
from bot.results import ActionResult as ActionResult  # re-export; lives in bot.results
from bot.results import Change, field_change, settings_change, state
from bot.services import announcement_settings as ann_settings
from bot.services import discord_event_settings as de_settings
from bot.services import dj_apply_settings, roles
from bot.services.admin_management import AdminManagementService, clean_name
from bot.services.admin_registry import AdminRegistry
from bot.services.admin_rights import RIGHTS, rights_version
from bot.services.announcement_settings import AnnouncementSettings
from bot.services.announcement_template import (
    DEFAULT_TEMPLATES,
    DISCORD_EVENT,
    GENERAL,
    START,
    TemplateCheck,
    check_template,
    event_end,
    fit_description,
    fit_text,
    sample_event,
)
from bot.services.discord_event_settings import DiscordEventSettings, can_manage_events
from bot.services.discord_events import (
    LOCATION_LIMIT as DISCORD_LOCATION_LIMIT,
)
from bot.services.discord_events import NAME_LIMIT as DISCORD_NAME_LIMIT
from bot.services.discord_events import NO_LOCATION
from bot.services.discord_lookup import find_member_by_username
from bot.services.dj_admin import parse_discord_id
from bot.services.history import channel_text, read_quietly
from bot.services.lineup import upcoming_event
from bot.services.management_lineup import MANAGEMENT_CHANNEL_KEY
from bot.sync.cycle import CONFIG_GUILD_ID, LAST_ERROR_KEY, LAST_RUN_KEY
from bot.sync.notion_import import (
    PG_TRUTH_IMPORTED_KEY,
    post_upgrade_result,
    run_upgrade_import_if_needed,
)
from bot.sync.rebuild import (
    post_rebuild_result,
    rebuild_from_notion,
    run_startup_rebuild_if_needed,
    run_startup_recovery,
)
from bot.timezone import get_timezone, local_today
from bot.ui import texts
from bot.ui.setup_options import parse_hhmm
from bot.ui.setup_wizard import missing_permissions
from bot.web.discord_markdown import Names, render_markdown
from bot.web.poster_service import PosterPageService

logger = logging.getLogger(__name__)

_OK_TTL = 300.0
_FAIL_TTL = 30.0
ACTOR = "the admin page"
FORMAT_MESSAGE = "Please enter a Discord user ID (17 to 20 digits)."
ISSUE_CHOICES = ("postgres", "notion", "resynced")
SYNC_OFF = "The Notion sync is not running, so nothing was changed."
NO_ISSUE = "This conflict or warning is no longer open."
RESYNC_NOTHING = "The Notion mirror is not running, so nothing was queued."
IMPORT_FAILED = "The import failed. Nothing was changed. Check the bot log."
REBUILD_ERROR = "The rebuild failed. Check the bot log and the admin channel."
RETRY_NOTHING = "There is no failed import from Notion to retry."
RETRY_NO_NOTION = "Notion is not set up, so there is nothing to import."
RETRY_DONE = "The import from Notion worked. Booking and the Notion sync run again."
RETRY_FAILED = "The import from Notion failed again: {problem}"
RETRY_ERROR = "The import from Notion failed. Check the bot log."
RIGHTS_STALE = "The page is out of date, reload it."
ANN_KINDS = (GENERAL, START)
ANN_MAX_DAYS = 365
DJA_SAVED = "The DJ application settings are saved."
DJA_MISSING_ROLE = "the DJ role"
DJA_MISSING_CHANNEL = "the application channel"
DJA_MISSING_MANAGEMENT = "the DJ management channel"
DJA_CHANNEL_GONE = "The application channel no longer exists on the server."
_DJA_PERMISSIONS = (("view_channel", "View Channel"), ("send_messages", "Send Messages"))


def dja_still_off(missing: list[str]) -> str:
    return (
        "Saved. DJ applications are still off, missing: " + ", ".join(missing) + "."
    )


def dja_saved_but_missing(missing: list[str]) -> str:
    return DJA_SAVED + " Warning: DJ applications are on but missing: " + ", ".join(missing) + "."


async def dj_apply_missing(
    db: Any, guild: Any, channel_id: int | None, review: bool
) -> list[str]:
    """The required settings that are not set (DJ role, channel, management channel)."""
    missing: list[str] = []
    if await roles.get_dj_role(db, guild) is None:
        missing.append(DJA_MISSING_ROLE)
    if channel_id is None:
        missing.append(DJA_MISSING_CHANNEL)
    if review and not await config_db.get_value(db, guild.id, MANAGEMENT_CHANNEL_KEY):
        missing.append(DJA_MISSING_MANAGEMENT)
    return missing


def dja_channel_unusable(name: str, missing: list[str]) -> str:
    return f"The bot cannot use #{name}. Missing permission: {', '.join(missing)}."


ANN_SETTINGS_SAVED = "The announcement settings are saved."
ANN_SETTINGS_RULE = (
    "The announcement settings are saved. The general announcement had no rules, so "
    "a default rule was created: 3 days before at 18:00."
)
ANN_RULE_ADDED = "The announcement rule was added."
ANN_RULE_UPDATED = "The announcement rule was updated."
ANN_RULE_REMOVED = "The announcement rule was removed."
ANN_RULE_NOT_FOUND = "This rule no longer exists."
ANN_CHANNEL_FORMAT = (
    "Enter the channel ID (17 to 20 digits), or leave it empty to clear the channel."
)
ANN_NO_TEXT_CHANNEL = "There is no text channel with this ID on the server."
ANN_UNKNOWN_KIND = "There is no announcement type with this name."
ANN_SAVE_FAILED = "The change could not be saved. Please try again."
ANN_EMPTY_WARNING = (
    "The text is empty: saving it resets to the default template. "
    "The preview shows the default template."
)
DE_SETTINGS_SAVED = "The Discord events setting is saved."
DE_TEMPLATE_SAVED = "The Discord event template is saved."
DE_TEMPLATE_RESET = "The Discord event template is back to the default."
DE_FONT_SAVED = "The font of the Discord event picture is saved."
DE_FONT_RESET = "The Discord event picture uses the poster title font again."
DE_FONT_UNKNOWN = "This font does not exist any more. Choose another one."
# sync issue choice -> what the admin history says was kept
_ISSUE_KEPT = {
    "postgres": "kept the bot's value",
    "notion": "kept the Notion value",
    "resynced": "wrote the bot's data to Notion again",
}
_OPERATIONS = {
    "upgrade": "The import from Notion is running.",
    "rebuild": "A rebuild from Notion is running.",
    "import": "A backup import is running.",
    "dj import": "A DJ import is running.",
}


@dataclass(frozen=True)
class UserInfo:
    user_id: int
    name: str | None
    avatar_url: str | None
    on_server: bool


@dataclass(frozen=True)
class DiscordCheck:
    """A Discord user as the Add a DJ page's Check button shows them."""

    info: UserInfo
    sees_channel: bool | None  # can see the DJ management channel; None: not a member / unknown
    channel_name: str | None
    already_dj: bool = False  # name lookup only: this member is a DJ already


@dataclass(frozen=True)
class ServerInfo:
    guild_id: int
    name: str
    icon_url: str | None


@dataclass(frozen=True)
class AdminRow:
    info: UserInfo
    is_owner: bool
    custom: bool = False  # an added admin with their own rights set (else the defaults)


@dataclass(frozen=True)
class SyncStatus:
    """What the admin page shows about data operations and the Notion sync.

    ``enabled`` is True while a Notion client is attached (Notion configured and its
    databases usable); without it the page hides the Notion card (decision 10).
    ``maintenance`` names a running import or rebuild, or the pause text.
    ``can_retry`` is True while the startup import from Notion failed and Notion is
    configured, also when its databases could not be reached (no client attached).
    """

    enabled: bool
    last_run: datetime.datetime | None
    last_error: str | None
    outbox: OutboxStats
    issues: list[IssueRow]
    problem: str | None
    maintenance: str | None
    can_retry: bool = False


@dataclass(frozen=True)
class AnnouncementPageData:
    """What the Announcements page shows; ``event`` fills the preview (None: sample)."""

    settings: AnnouncementSettings
    rules: list[AnnouncementRule]
    event: EventInfo | None
    channel_name: str | None = None
    names: Names | None = None  # what mentions show in the preview


@dataclass(frozen=True)
class DeclinedRow:
    """One declined DJ application: ``name`` is the member's name or the id."""

    application_id: int
    name: str
    decided_by: str
    date: str


@dataclass(frozen=True)
class DjApplicationsPageData:
    """What the DJ applications page shows."""

    settings: dj_apply_settings.DjApplySettings
    open_count: int
    declined: list[DeclinedRow]
    missing: list[str]  # required settings that are not set
    channel_problems: list[str]  # bot permissions missing in the application channel


@dataclass(frozen=True)
class DiscordEventsPageData:
    """What the Discord events page shows; ``event`` fills the preview (None: sample)."""

    settings: DiscordEventSettings
    permission_ok: bool
    event: EventInfo | None
    poster_font: str = ""  # name of the poster title font, used without an own choice
    fonts: dict[str, str] = dataclasses.field(default_factory=dict)  # id -> name
    names: Names | None = None  # what mentions show in the preview


HISTORY_PAGE_SIZE = 25


@dataclass(frozen=True)
class HistoryPageData:
    """One page of the admin history; ``next_before`` is set when older entries exist."""

    entries: list[db_history.Entry]
    next_before: int | None


@dataclass(frozen=True)
class DiscordEventPreview:
    """The fields of a Discord event as they would be sent, for the live preview."""

    ok: bool
    problems: list[str]
    name: str
    when: str
    location: str
    description: str
    description_html: str  # the description as Discord shows it, escaped


class GuildNames:
    """The role, channel and member names of the server, for mentions in a preview."""

    def __init__(self, guild: disnake.Guild) -> None:
        self._guild = guild

    def role(self, role_id: int) -> tuple[str, str | None] | None:
        role = self._guild.get_role(role_id)
        if role is None:
            return None
        value = role.color.value
        return role.name, f"#{value:06X}" if value else None

    def channel(self, channel_id: int) -> str | None:
        channel = self._guild.get_channel(channel_id)
        return channel.name if channel is not None else None

    def user(self, user_id: int) -> str | None:
        member = self._guild.get_member(user_id)
        return member.display_name if member is not None else None


def ann_template_saved(kind: str) -> str:
    return f"The {kind} template is saved."


def ann_template_reset(kind: str) -> str:
    return f"The {kind} template is back to the default."


def normalize_newlines(text: str) -> str:
    """Browser textareas post CRLF; store LF only. Nothing else is stripped."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _parse_rule_form(raw: dict[str, str]) -> tuple[int, datetime.time] | str:
    """Days (0 to 365) and HH:MM, or the error text."""
    errors = []
    days_text = (raw.get("days") or "").strip()
    is_number = days_text.isascii() and days_text.isdigit() and len(days_text) <= 3
    days = int(days_text) if is_number else -1
    if not 0 <= days <= ANN_MAX_DAYS:
        errors.append(texts.ANNOUNCE_RULE_DAYS_INVALID)
    clean = parse_hhmm(raw.get("time") or "")
    if clean is None:
        errors.append(texts.ANNOUNCE_RULE_TIME_INVALID)
    if errors:
        return " ".join(errors)
    assert clean is not None
    return days, datetime.time(int(clean[:2]), int(clean[3:]))


def _merge_checks(real: TemplateCheck, sample: TemplateCheck) -> TemplateCheck:
    """The check with the next event, plus the problems only the sample event has."""
    extra = [f"With the sample event: {p}" for p in sample.problems if p not in real.problems]
    warnings = real.warnings + [w for w in sample.warnings if w not in real.warnings]
    problems = real.problems + extra
    return TemplateCheck(not problems, problems, warnings, real.length, real.preview)


def _hhmm(value: datetime.time) -> str:
    return f"{value.hour:02d}:{value.minute:02d}"


def _rule_line(rule: AnnouncementRule) -> str:
    return texts.announce_rule_line(rule.id, rule.days_before, _hhmm(rule.post_time))


def _changed_switches(before: dict[str, bool], after: dict[str, bool]) -> int:
    """How many rights switches differ between two full sets."""
    return sum(1 for key, on in after.items() if before.get(key, False) != on)


def _with(result: ActionResult, change: Change | None) -> ActionResult:
    """``result`` carrying ``change`` when it succeeded (a refusal changed nothing)."""
    return dataclasses.replace(result, change=change) if result.ok else result


def _parse_time(raw: str | None) -> datetime.datetime | None:
    if not raw:
        return None
    try:
        return datetime.datetime.fromisoformat(raw)
    except ValueError:
        return None


def _parse_issue_id(raw: str) -> int | None:
    raw = raw.strip()
    if not raw.isdigit() or len(raw) > 18:
        return None
    return int(raw)


def _parse_id(raw: str) -> int | None:
    return parse_discord_id(raw)


def _avatar_url(obj: Any) -> str | None:
    avatar = getattr(obj, "display_avatar", None)
    return avatar.with_size(64).url if avatar is not None else None


class AdminPageService:
    def __init__(
        self,
        ctx: BotContext,
        bot: Any,
        clock: Callable[[], float] = time.monotonic,
        history: Callable[..., Awaitable[None]] | None = None,
    ) -> None:
        if ctx.admins is None:
            raise RuntimeError("The admin page needs the admin registry")
        self._ctx = ctx
        self._history = history
        self._registry: AdminRegistry = ctx.admins
        self._management = AdminManagementService(ctx, bot)
        self._bot = bot
        self._clock = clock
        self._cache: dict[int, tuple[float, UserInfo]] = {}
        self.poster = PosterPageService(ctx, bot)

    async def record_history(self, actor: Any, action: str, summary: str, **kw: Any) -> None:
        """Write one admin history entry (the routes call it after a change succeeded).

        Nothing happens without a recorder; never raises.
        """
        if self._history is None:
            return
        try:
            await self._history(actor, action, summary, **kw)
        except Exception:
            logger.exception("History: recording %r failed", action)

    def notion_problem(self) -> str | None:
        """Why the Notion databases are unusable, or None when they are fine."""
        return self._ctx.notion_problem

    def maintenance(self) -> str | None:
        """The text for refused writes while an import replaces the data, else None."""
        return self._ctx.maintenance

    async def notion_import_pending(self) -> bool:
        """True while the one-time import from Notion after the update has not run."""
        db = self._ctx.db
        if db is None:
            return False
        try:
            return await config_db.get_value(db, CONFIG_GUILD_ID, PG_TRUTH_IMPORTED_KEY) != "1"
        except Exception:
            logger.exception("Reading the Notion import mark failed")
            return True

    async def recreate_notion(self) -> ActionResult:
        recover = self._ctx.notion_recover
        if self._ctx.notion_problem is None or recover is None:
            return ActionResult(False, "The Notion databases are fine. Nothing was changed.")
        error = await recover()
        if error is not None:
            return ActionResult(
                False,
                "Creating the new databases failed. Check that the Notion page is shared "
                f"with the integration, then try again. ({error[:200]})",
            )
        return ActionResult(
            True,
            "New Notion databases were created. Changes reach Notion again. The old "
            "data stays in the old databases.",
            change=Change("created new Notion databases"),
        )

    # --- data and backup, Notion sync ---

    def notion_enabled(self) -> bool:
        return self._ctx.notion_client is not None

    async def sync_status(self) -> SyncStatus:
        ctx = self._ctx
        running = maintenance_ops.running()
        busy = _OPERATIONS.get(running, ctx.maintenance) if running else ctx.maintenance
        can_retry = bool(ctx.sync_problem) and ctx.db is not None and (
            self.notion_enabled() or getattr(ctx, "notion_connect", None) is not None
        )
        if not self.notion_enabled() or ctx.db is None:
            return SyncStatus(
                False, None, None, OutboxStats(0, None, None), [], ctx.sync_problem, busy,
                can_retry,
            )
        db = ctx.db
        last_run = await config_db.get_value(db, CONFIG_GUILD_ID, LAST_RUN_KEY)
        last_error = await config_db.get_value(db, CONFIG_GUILD_ID, LAST_ERROR_KEY)
        return SyncStatus(
            enabled=True,
            last_run=_parse_time(last_run),
            last_error=last_error or None,  # "" means the last cycle had no error
            outbox=await outbox.stats(db),
            issues=await issues.list_open(db),
            problem=ctx.sync_problem,
            maintenance=busy,
            can_retry=can_retry,
        )

    async def export_backup(self) -> bytes:
        """The gzip JSON export of the whole database (raises when it fails)."""
        return await export_database(require_db(self._ctx))

    async def import_backup(self, data: bytes) -> ActionResult:
        try:
            return await import_database(self._ctx, data)
        except Exception:
            logger.exception("The backup import from the admin page failed")
            return ActionResult(False, IMPORT_FAILED)

    async def rebuild_from_notion(self) -> ActionResult:
        # The counts are read before ``post_rebuild_result`` posts and clears the report;
        # only a report this call left behind is used and posted (a refusal leaves none).
        waiting = self._ctx.rebuild_report
        try:
            result = await rebuild_from_notion(self._ctx, post_result=False)
        except Exception:
            logger.exception("The rebuild from Notion from the admin page failed")
            return ActionResult(False, REBUILD_ERROR)
        own = self._ctx.rebuild_report
        report = None
        if own is not None and own is not waiting:
            report = getattr(own, "result", None)
            await post_rebuild_result(self._ctx)
        events = getattr(report, "events", None)
        slots = getattr(report, "slots", None)
        djs = getattr(report, "djs", None)
        if isinstance(events, int) and isinstance(slots, int) and isinstance(djs, int):
            change = Change(
                f"rebuilt the data from Notion: {events} events, {slots} slots, {djs} DJs",
                count=events + slots + djs,
            )
        else:
            change = Change("rebuilt the data from Notion")
        return _with(result, change)

    async def open_issue(self, raw_id: str) -> IssueRow | None:
        issue_id = _parse_issue_id(raw_id)
        if issue_id is None or self._ctx.db is None:
            return None
        return next((i for i in await issues.list_open(self._ctx.db) if i.id == issue_id), None)

    async def resolve_issue(self, raw_id: str, choice: str) -> ActionResult:
        issue_id = _parse_issue_id(raw_id)
        if issue_id is None:
            return ActionResult(False, NO_ISSUE)
        if choice not in ISSUE_CHOICES:
            return ActionResult(False, texts.SYNC_WRONG_CHOICE)
        cycle = self._ctx.sync_cycle
        if cycle is None:
            return ActionResult(False, SYNC_OFF)
        result = await cycle.resolve_issue(issue_id, choice)
        return _with(result, Change(f"resolved sync conflict #{issue_id}: {_ISSUE_KEPT[choice]}"))

    async def resync_all(self) -> ActionResult:
        ctx = self._ctx
        if ctx.maintenance or maintenance_ops.running():
            return ActionResult(False, texts.MAINTENANCE)
        if ctx.sync_cycle is None:
            return ActionResult(False, SYNC_OFF)
        count = await ctx.sync_cycle.resync_all()
        if count == 0:
            return ActionResult(False, RESYNC_NOTHING)
        return ActionResult(
            True, f"{count} records are queued and written to Notion again.",
            change=Change("queued all records for Notion again", count=count),
        )

    async def retry_import(self) -> ActionResult:
        """Run the startup import from Notion again after it failed; start the mirror.

        Same order as startup and ``recover_notion`` (bot/main.py): an empty Postgres is
        rebuilt (R19), else the upgrade import runs. When that ends the pause, the mirror
        and the sync cycle start through ``ctx.notion_start_mirror``, then the startup
        recovery checks run.
        """
        ctx = self._ctx
        connect = ctx.notion_connect
        if ctx.db is None or (ctx.notion_client is None and connect is None):
            return ActionResult(False, RETRY_NO_NOTION)
        if not ctx.sync_problem:
            return ActionResult(False, RETRY_NOTHING)
        if maintenance_ops.running():
            return ActionResult(False, texts.OPERATION_BUSY)
        if ctx.notion_client is None and connect is not None:
            # The databases could not be read at startup: try them again first.
            try:
                error = await connect()
            except Exception:
                logger.exception("Connecting to Notion for the import retry failed")
                return ActionResult(False, RETRY_ERROR)
            if error is not None or ctx.notion_client is None:
                return ActionResult(
                    False, RETRY_FAILED.format(problem=(error or RETRY_ERROR)[:300])
                )
        try:
            trigger = texts.REBUILD_TRIGGER_RETRY
            if not await run_startup_rebuild_if_needed(ctx, trigger=trigger):
                await run_upgrade_import_if_needed(ctx)
            await post_upgrade_result(ctx)
            if ctx.maintenance is None and ctx.sync_problem is None:
                start = ctx.notion_start_mirror
                if start is not None:
                    await start()
                await run_startup_recovery(ctx, trigger=trigger)
            await post_rebuild_result(ctx)
        except Exception:
            logger.exception("Retrying the import from Notion failed")
            return ActionResult(False, RETRY_ERROR)
        if ctx.sync_problem:
            return ActionResult(False, RETRY_FAILED.format(problem=ctx.sync_problem[:300]))
        if ctx.maintenance:
            return ActionResult(False, RETRY_ERROR)
        return ActionResult(True, RETRY_DONE, change=Change("retried the import from Notion"))

    @property
    def djs(self) -> Any:
        """The DJ list service (add, edit, delete)."""
        if self._ctx.dj_admin_service is None:
            raise RuntimeError("The DJ list service is not ready")
        return self._ctx.dj_admin_service

    @property
    def transfer(self) -> Any:
        """The DJ export and import service (bot/services/dj_transfer.py)."""
        if self._ctx.dj_transfer_service is None:
            raise RuntimeError("The DJ transfer service is not ready")
        return self._ctx.dj_transfer_service

    @property
    def schedule(self) -> Any:
        """The schedule page service (defaults, rules, event values, apply)."""
        from bot.web.schedule_page import SchedulePageService

        return SchedulePageService(self._ctx, self._bot)

    @property
    def events(self) -> Any:
        """The event overview service (table data, admin book and cancel)."""
        from bot.web.events_overview import EventsOverviewService

        return EventsOverviewService(self._ctx, self.cached_name)

    def cached_name(self, user_id: int) -> str | None:
        """The Discord name from a described user or the member cache; never asks Discord."""
        cached = self._cache.get(user_id)
        if cached is not None and cached[0] > self._clock() and cached[1].name:
            return cached[1].name
        try:
            guild = home_guild(self._bot)
            member = guild.get_member(user_id) if guild is not None else None
        except Exception:
            logger.warning("Could not read the member cache for the admin page", exc_info=True)
            return None
        return clean_name(member.display_name) if member is not None else None

    async def booking_rules(self) -> BookingRules:
        """The stored booking rules of the first server, or the defaults."""
        return await current_rules(self._ctx.db, self._bot)

    async def set_booking_rules(self, raw: dict[str, str]) -> ActionResult:
        """Validate the form values and store the rules; errors come back as the message."""
        rules, errors = parse_rules_form(raw)
        if rules is None:
            return ActionResult(False, " ".join(errors))
        guild_id = home_guild_id(self._bot)
        if guild_id is None or self._ctx.db is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        before = await read_quietly(lambda: current_rules(self._ctx.db, self._bot))
        try:
            await save_rules(self._ctx.db, guild_id, rules)
        except Exception:
            logger.exception("Could not save the booking rules")
            return ActionResult(False, "The booking rules could not be saved. Please try again.")
        if before is None:
            unknown = Change("changed the booking rules")  # the old rules could not be read
            return ActionResult(True, "Booking rules saved.", change=unknown)
        change = settings_change([
            ("the slot limit switch", before.slot_limit_enabled, rules.slot_limit_enabled),
            ("the slots per DJ and event", before.slot_limit_max, rules.slot_limit_max),
            ("the cancel cutoff switch", before.cancel_cutoff_enabled,
             rules.cancel_cutoff_enabled),
            ("the cancel cutoff minutes", before.cancel_cutoff_minutes,
             rules.cancel_cutoff_minutes),
        ])
        return ActionResult(True, "Booking rules saved.", change=change)

    # --- event announcements ---

    def _ann_target(self) -> tuple[Any, int] | None:
        """(db, guild id) of the bot's server, or None while the bot is not ready."""
        guild_id = home_guild_id(self._bot)
        if guild_id is None or self._ctx.db is None:
            return None
        return self._ctx.db, guild_id

    def _names(self) -> Names | None:
        guild = home_guild(self._bot)
        return GuildNames(guild) if guild is not None else None

    async def _next_event(self) -> EventInfo | None:
        """The next upcoming event that is not finished, for the check and the preview."""
        db = self._ctx.db
        if db is None:
            return None
        try:
            return upcoming_event(await db_events.list_events(db), local_today())
        except Exception:
            logger.warning("Could not read the events for the template preview", exc_info=True)
            return None

    def _channel_name(self, channel_id: int | None) -> str | None:
        guild = home_guild(self._bot)
        if channel_id is None or guild is None:
            return None
        channel = guild.get_channel(channel_id)
        name = getattr(channel, "name", None)
        return name if isinstance(name, str) else None

    async def announcements(self) -> AnnouncementPageData | None:
        """Settings, rules and the preview event, or None while the bot is not ready."""
        target = self._ann_target()
        if target is None:
            return None
        db, guild_id = target
        current = await ann_settings.load_settings(db, guild_id)
        return AnnouncementPageData(
            settings=current,
            rules=await db_ann.list_rules(db, guild_id),
            event=await self._next_event(),
            channel_name=self._channel_name(current.channel_id),
            names=self._names(),
        )

    def _check_channel(self, raw: str, stored: int | None = None) -> int | None | str:
        """The channel id (None clears it), or the error text.

        The channel the settings already hold is not checked for permissions again, so a
        switch can still be turned off after that channel is gone.
        """
        text = raw.strip()
        if not text:
            return None
        channel_id = parse_discord_id(text)
        if channel_id is None:
            return ANN_CHANNEL_FORMAT
        if channel_id == stored:
            return channel_id
        guild = home_guild(self._bot)
        channel = guild.get_channel(channel_id) if guild is not None else None
        if guild is None or not isinstance(channel, disnake.TextChannel):
            return ANN_NO_TEXT_CHANNEL
        missing = missing_permissions(channel, guild.me)
        if missing:
            return texts.announce_channel_unusable(f"#{channel.name}", missing)
        return channel_id

    async def save_announcement_settings(self, raw: dict[str, str]) -> ActionResult:
        """Channel id (empty clears it, absent keeps it), the two kind switches and the
        publish switch (a key present means on).

        ``set_enabled`` runs only when a switch changes, so a repeated "on" keeps the
        moment the general announcement was switched on.
        """
        target = self._ann_target()
        if target is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        db, guild_id = target
        try:
            current = await ann_settings.load_settings(db, guild_id)
        except Exception:
            logger.exception("Could not save the announcement settings")
            return ActionResult(False, ANN_SAVE_FAILED)
        channel = self._check_channel(raw.get("channel") or "", current.channel_id)
        if isinstance(channel, str):
            return ActionResult(False, channel)
        wanted = {GENERAL: GENERAL in raw, START: START in raw}
        try:
            if "channel" in raw and channel != current.channel_id:
                await ann_settings.set_channel(db, guild_id, channel)
            if ("publish" in raw) != current.publish:
                await ann_settings.set_publish(db, guild_id, "publish" in raw)
            stored = {GENERAL: current.general_enabled, START: current.start_enabled}
            rule_created = False
            for kind in ANN_KINDS:
                if wanted[kind] == stored[kind]:
                    continue
                had_rules = bool(await db_ann.list_rules(db, guild_id)) if wanted[kind] else True
                await ann_settings.set_enabled(db, guild_id, kind, wanted[kind])
                if kind == GENERAL and not had_rules:
                    rule_created = bool(await db_ann.list_rules(db, guild_id))
        except Exception:
            logger.exception("Could not save the announcement settings")
            return ActionResult(False, ANN_SAVE_FAILED)
        guild = home_guild(self._bot)
        new_channel = channel if "channel" in raw else current.channel_id
        change = settings_change([
            ("the announcement channel", channel_text(guild, current.channel_id),
             channel_text(guild, new_channel)),
            ("the general announcement", current.general_enabled, wanted[GENERAL]),
            ("the start announcement", current.start_enabled, wanted[START]),
            ("publishing announcements to following servers", current.publish,
             "publish" in raw),
        ])
        message = ANN_SETTINGS_RULE if rule_created else ANN_SETTINGS_SAVED
        return ActionResult(True, message, change=change)

    async def get_announcement_rule(self, rule_id: int) -> AnnouncementRule | None:
        target = self._ann_target()
        if target is None:
            return None
        rules = await db_ann.list_rules(*target)
        return next((r for r in rules if r.id == rule_id), None)

    async def add_rule(self, raw: dict[str, str]) -> ActionResult:
        parsed = _parse_rule_form(raw)
        if isinstance(parsed, str):
            return ActionResult(False, parsed)
        target = self._ann_target()
        if target is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        try:
            added = await db_ann.add_rule(*target, *parsed)
        except Exception:
            logger.exception("Could not add an announcement rule")
            return ActionResult(False, ANN_SAVE_FAILED)
        return ActionResult(
            True, ANN_RULE_ADDED, change=Change(f"added announcement rule {_rule_line(added)}")
        )

    async def edit_rule(self, rule_id: int, raw: dict[str, str]) -> ActionResult:
        parsed = _parse_rule_form(raw)
        if isinstance(parsed, str):
            return ActionResult(False, parsed)
        target = self._ann_target()
        if target is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        stored = await read_quietly(lambda: self.get_announcement_rule(rule_id))
        try:
            saved = await db_ann.update_rule(*target, rule_id, *parsed)
        except Exception:
            logger.exception("Could not change an announcement rule")
            return ActionResult(False, ANN_SAVE_FAILED)
        if saved is None:
            return ActionResult(False, ANN_RULE_NOT_FOUND)
        change: Change | None = Change(f"changed announcement rule {_rule_line(saved)}")
        if stored is not None:
            change = field_change(
                [
                    ("days before", str(stored.days_before), str(saved.days_before)),
                    ("time", _hhmm(stored.post_time), _hhmm(saved.post_time)),
                ],
                f"announcement rule {_rule_line(saved)}",
            )
        return ActionResult(True, ANN_RULE_UPDATED, change=change)

    async def remove_rule(self, rule_id: int) -> ActionResult:
        target = self._ann_target()
        if target is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        stored = await read_quietly(lambda: self.get_announcement_rule(rule_id))
        try:
            removed = await db_ann.delete_rule(*target, rule_id)
        except Exception:
            logger.exception("Could not remove an announcement rule")
            return ActionResult(False, ANN_SAVE_FAILED)
        if not removed:
            return ActionResult(False, ANN_RULE_NOT_FOUND)
        line = _rule_line(stored) if stored is not None else f"#{rule_id}"
        return ActionResult(
            True, ANN_RULE_REMOVED, change=Change(f"removed announcement rule {line}")
        )

    async def check_template(self, kind: str, text: str) -> TemplateCheck:
        """The same check a save runs, with the next event (or the sample) as preview."""
        if kind not in ANN_KINDS:
            raise ValueError(f"Unknown announcement kind: {kind!r}")
        text = normalize_newlines(text)
        event = await self._next_event()
        if not text.strip():
            check = check_template(DEFAULT_TEMPLATES[kind], kind, event)
            return TemplateCheck(
                check.ok, check.problems, [ANN_EMPTY_WARNING, *check.warnings],
                check.length, check.preview,
            )
        sample = check_template(text, kind, None)
        if event is None:
            return sample
        return _merge_checks(check_template(text, kind, event), sample)

    async def save_template(self, kind: str, text: str) -> ActionResult:
        """Check and store a template; an invalid one is refused, empty text resets it."""
        if kind not in ANN_KINDS:
            return ActionResult(False, ANN_UNKNOWN_KIND)
        target = self._ann_target()
        if target is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        text = normalize_newlines(text)
        event = await self._next_event()
        current = await read_quietly(lambda: ann_settings.load_settings(*target))
        try:
            check = await ann_settings.save_template(*target, kind, text, event=event)
        except Exception:
            logger.exception("Could not save the %s announcement template", kind)
            return ActionResult(False, ANN_SAVE_FAILED)
        if not check.ok:
            return ActionResult(False, "The template was not saved: " + " ".join(check.problems))
        old = None
        if current is not None:
            old = current.general_template if kind == GENERAL else current.start_template
        change = _template_change(f"the {kind} announcement template", old, text, kind)
        if not text.strip():
            return ActionResult(True, ann_template_reset(kind), change=change)
        message = ann_template_saved(kind)
        if check.warnings:
            message += " " + " ".join(check.warnings)
        return ActionResult(True, message, change=change)

    # --- admin history ---

    async def history_page(self, before_id: int | None) -> HistoryPageData | None:
        """25 entries older than ``before_id``, or None while the bot is not ready."""
        target = self._ann_target()
        if target is None:
            return None
        db, guild_id = target
        rows = await db_history.list_page(db, guild_id, before_id, HISTORY_PAGE_SIZE + 1)
        shown = rows[:HISTORY_PAGE_SIZE]
        more = len(rows) > HISTORY_PAGE_SIZE
        return HistoryPageData(shown, shown[-1].id if more else None)

    # --- Discord scheduled events ---

    async def discord_events(self) -> DiscordEventsPageData | None:
        """Setting, permission and the preview event, or None while the bot is not ready."""
        target = self._ann_target()
        if target is None:
            return None
        poster_font, fonts = await self.poster.cover_fonts()
        return DiscordEventsPageData(
            settings=await de_settings.load(*target),
            permission_ok=can_manage_events(home_guild(self._bot)),
            event=await self._next_event(),
            poster_font=poster_font,
            fonts=fonts,
            names=self._names(),
        )

    async def save_discord_event_font(self, font_id: str) -> ActionResult:
        """The font of all Discord event pictures; "" goes back to the poster title font.
        The poster template is never changed."""
        target = self._ann_target()
        if target is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        poster_font, fonts = await self.poster.cover_fonts()
        if font_id and font_id not in fonts:
            return ActionResult(False, DE_FONT_UNKNOWN)
        try:
            old = (await de_settings.load(*target)).cover_font
            if old != font_id:
                await de_settings.set_cover_font(*target, font_id)
        except Exception:
            logger.exception("Could not save the Discord event picture font")
            return ActionResult(False, ANN_SAVE_FAILED)
        change = None
        if old != font_id:
            default = f"poster title font ({poster_font})"
            change = Change(
                "changed the font of the Discord event picture" if font_id
                else "reset the font of the Discord event picture to the poster title font",
                fonts.get(old, "a removed font") if old else default,
                fonts[font_id] if font_id else default,
            )
        return ActionResult(True, DE_FONT_SAVED if font_id else DE_FONT_RESET, change=change)

    async def save_discord_events_enabled(self, raw: dict[str, str]) -> ActionResult:
        """The on/off switch: the key ``enabled`` present means on."""
        target = self._ann_target()
        if target is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        wanted = "enabled" in raw
        try:
            was = (await de_settings.load(*target)).enabled
            if was != wanted:
                await de_settings.set_enabled(*target, wanted)
        except Exception:
            logger.exception("Could not save the Discord events setting")
            return ActionResult(False, ANN_SAVE_FAILED)
        change = None
        if was != wanted:
            change = Change(f"switched Discord events {state(wanted)}", state(was), state(wanted))
        return ActionResult(True, DE_SETTINGS_SAVED, change=change)

    async def check_discord_event_template(self, text: str) -> TemplateCheck:
        """The same check a save runs, with the next event (or the sample) as preview."""
        text = normalize_newlines(text)
        event = await self._next_event()
        if not text.strip():
            check = check_template(DEFAULT_TEMPLATES[DISCORD_EVENT], DISCORD_EVENT, event)
            return TemplateCheck(
                check.ok, check.problems, [ANN_EMPTY_WARNING, *check.warnings],
                check.length, check.preview,
            )
        sample = check_template(text, DISCORD_EVENT, None)
        if event is None:
            return sample
        return _merge_checks(check_template(text, DISCORD_EVENT, event), sample)

    async def preview_discord_event(self, text: str) -> DiscordEventPreview:
        """The Discord event for the next event (or the sample) filled from ``text``.

        Read-only: the same check and fitting a save and the event service use. An empty
        text previews the default template.
        """
        text = normalize_newlines(text)
        event = await self._next_event() or sample_event()
        check = check_template(text if text.strip() else DEFAULT_TEMPLATES[DISCORD_EVENT],
                               DISCORD_EVENT, event)
        start, end = event.slot_start(0), event_end(event)
        description = fit_description(check.preview)
        when = f"{start:%a %d %b %Y, %H:%M} - {end:%H:%M}"
        return DiscordEventPreview(
            ok=check.ok,
            problems=list(check.problems),
            name=fit_text(texts.event_name(event), DISCORD_NAME_LIMIT),
            when=when,
            location=fit_text(event.location or NO_LOCATION, DISCORD_LOCATION_LIMIT),
            description=description,
            description_html=render_markdown(description, self._names()),
        )

    async def save_discord_event_template(self, text: str) -> ActionResult:
        """Check and store the template; an invalid one is refused, empty text resets it."""
        target = self._ann_target()
        if target is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        text = normalize_newlines(text)
        event = await self._next_event()
        stored = await read_quietly(lambda: de_settings.load(*target))
        old = stored.template if stored is not None else None
        try:
            check = await de_settings.save_template(*target, text, event=event)
        except Exception:
            logger.exception("Could not save the Discord event template")
            return ActionResult(False, ANN_SAVE_FAILED)
        if not check.ok:
            return ActionResult(False, "The template was not saved: " + " ".join(check.problems))
        change = _template_change("the Discord event template", old, text, DISCORD_EVENT)
        if not text.strip():
            return ActionResult(True, DE_TEMPLATE_RESET, change=change)
        message = DE_TEMPLATE_SAVED
        if check.warnings:
            message += " " + " ".join(check.warnings)
        return ActionResult(True, message, change=change)

    # --- DJ applications ---

    def _member_name(self, guild: Any, user_id: int) -> str:
        member = guild.get_member(user_id) if guild is not None else None
        name = getattr(member, "display_name", None) or getattr(member, "name", None)
        return name if isinstance(name, str) and name else str(user_id)

    async def dj_applications(self) -> DjApplicationsPageData | None:
        """Settings, open count, declined list and missing settings, or None (not ready)."""
        target = self._ann_target()
        guild = home_guild(self._bot)
        if target is None or guild is None:
            return None
        db, guild_id = target
        current = await dj_apply_settings.load(db, guild_id)
        zone = get_timezone()
        declined = [
            DeclinedRow(
                application_id=app.id,
                name=self._member_name(guild, app.user_id),
                decided_by=(
                    "unknown" if app.decided_by is None
                    else self._member_name(guild, app.decided_by)
                ),
                date=app.created_at.astimezone(zone).strftime("%d.%m.%Y"),
            )
            for app in await db_dj_apps.list_declined(db, guild_id)
        ]
        problems: list[str] = []
        if current.channel_id is not None:
            channel = guild.get_channel(current.channel_id)
            if channel is None:
                problems.append(DJA_CHANNEL_GONE)
            else:
                perms = channel.permissions_for(guild.me)
                problems = [
                    label for attr, label in _DJA_PERMISSIONS if not getattr(perms, attr, False)
                ]
        return DjApplicationsPageData(
            settings=current,
            open_count=await db_dj_apps.count_open(db, guild_id),
            declined=declined,
            missing=await dj_apply_missing(db, guild, current.channel_id, current.review),
            channel_problems=problems,
        )

    def _check_apply_channel(self, raw: str, stored: int | None) -> int | None | str:
        """The application channel id (None clears it), or the error text."""
        text = raw.strip()
        if not text:
            return None
        channel_id = parse_discord_id(text)
        if channel_id is None:
            return ANN_CHANNEL_FORMAT
        if channel_id == stored:
            return channel_id
        guild = home_guild(self._bot)
        channel = guild.get_channel(channel_id) if guild is not None else None
        if guild is None or not isinstance(channel, disnake.TextChannel):
            return ANN_NO_TEXT_CHANNEL
        perms = channel.permissions_for(guild.me)
        missing = [label for attr, label in _DJA_PERMISSIONS if not getattr(perms, attr, False)]
        if missing:
            return dja_channel_unusable(channel.name, missing)
        return channel_id

    async def save_dj_applications(self, raw: dict[str, str]) -> ActionResult:
        """The page form: the keys ``enabled``, ``review`` and ``text`` present mean on."""
        target = self._ann_target()
        guild = home_guild(self._bot)
        if target is None or guild is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        db, guild_id = target
        try:
            current = await dj_apply_settings.load(db, guild_id)
            channel = self._check_apply_channel(raw.get("channel") or "", current.channel_id)
            if isinstance(channel, str):
                return ActionResult(False, channel)
            wanted, review, text = "enabled" in raw, "review" in raw, "text" in raw
            missing = await dj_apply_missing(db, guild, channel, review) if wanted else []
            # Only the flip from off to on is refused; the other values are saved anyway.
            refused = wanted and not current.enabled and bool(missing)
            enabled = wanted and not refused
            if channel != current.channel_id:
                await dj_apply_settings.set_channel(db, guild_id, channel)
            if review != current.review:
                await dj_apply_settings.set_review(db, guild_id, review)
            if text != current.text:
                await dj_apply_settings.set_text(db, guild_id, text)
            if enabled != current.enabled:
                await dj_apply_settings.set_enabled(db, guild_id, enabled)
        except Exception:
            logger.exception("Could not save the DJ application settings")
            return ActionResult(False, ANN_SAVE_FAILED)
        await self._dj_apply_sync()
        # A refused switch still saves the channel and the review: those are recorded
        change = settings_change([
            ("the DJ application switch", current.enabled, enabled),
            ("the DJ application channel", channel_text(guild, current.channel_id),
             channel_text(guild, channel)),
            ("the DJ application review", current.review, review),
            ("the DJ application text", current.text, text),
        ])
        if refused:
            return ActionResult(False, dja_still_off(missing), change=change)
        if enabled and missing:
            return ActionResult(True, dja_saved_but_missing(missing), change=change)
        return ActionResult(True, DJA_SAVED, change=change)

    async def _dj_apply_sync(self) -> None:
        """Update the Apply message and the reviews; a failure is logged, never shown."""
        service = getattr(self._ctx, "dj_application_service", None)
        if service is None:
            return
        for step in (service.sync_apply_message, service.reconcile):
            try:
                await step()
            except Exception:
                logger.exception("DJ applications: %s failed after saving", step.__name__)

    async def clear_dj_decline(self, application_id: int) -> ActionResult:
        """Clear a declined application from the owner-only page (logged, no right check)."""
        service = getattr(self._ctx, "dj_application_service", None)
        if service is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        reply = await service.clear_from_page(application_id)
        subject = getattr(reply, "subject", None)
        change = Change(f"cleared the decline of {subject}") if subject else None
        return ActionResult(reply == texts.DJ_REVIEW_CLEARED_REPLY, str(reply), change=change)

    async def overview(self) -> Any:
        """The values behind the landing page tiles and permission list."""
        from bot.web.overview import gather_facts

        try:
            dj_count: int | None = len(await self.djs.list_djs())
        except Exception:
            logger.warning("Could not count the DJs for the landing page", exc_info=True)
            dj_count = None
        return await gather_facts(self._ctx, self._bot, dj_count)

    def server_info(self) -> ServerInfo | None:
        guild = home_guild(self._bot)
        if guild is None:
            return None
        icon = getattr(guild, "icon", None)
        return ServerInfo(guild.id, guild.name, icon.url if icon else None)

    async def describe(self, user_id: int) -> UserInfo:
        cached = self._cache.get(user_id)
        if cached is not None and cached[0] > self._clock():
            return cached[1]
        try:
            info = await self._lookup(user_id)
            ttl = _OK_TTL
        except Exception:
            logger.warning("Could not look up a Discord user for the admin page", exc_info=True)
            info = UserInfo(user_id, None, None, False)
            ttl = _FAIL_TTL
        self._cache[user_id] = (self._clock() + ttl, info)
        return info

    async def _lookup(self, user_id: int, strict: bool = False) -> UserInfo:
        guild = home_guild(self._bot)
        if guild is not None:
            member = guild.get_member(user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(user_id)
                except disnake.NotFound:
                    member = None
                except disnake.HTTPException:
                    if strict:  # a temporary error does not mean "not on the server"
                        raise
                    member = None
            if member is not None:
                return UserInfo(
                    user_id,
                    clean_name(member.display_name),
                    _avatar_url(member),
                    True,
                )
        user = await self._bot.fetch_user(user_id)
        name = clean_name(getattr(user, "global_name", None)) or clean_name(user.name)
        return UserInfo(user_id, name, _avatar_url(user), False)

    async def check_discord_user(self, user_id: int) -> DiscordCheck | None:
        """Look the user up (not cached). None: no Discord user has this ID.

        Other lookup errors are raised. For a member of the server, `sees_channel` says
        whether they can view the DJ management channel (None when none is set).
        """
        try:
            info = await self._lookup(user_id, strict=True)
        except disnake.NotFound:
            return None
        guild = home_guild(self._bot)
        if not info.on_server or guild is None:
            return DiscordCheck(info, None, None)
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except (disnake.NotFound, disnake.HTTPException):
                member = None
        return await self._member_check(guild, member, info)

    async def check_discord_name(self, name: str) -> DiscordCheck | None:
        """Look a member of the server up by their account name (normalized, see
        normalize_discord_name). None: no member has this name.

        Lookup errors are raised, also when there is no home server to look in.
        """
        guild = home_guild(self._bot)
        if guild is None:
            raise RuntimeError("no home server")
        member = await find_member_by_username(guild, name)
        if member is None:
            return None
        info = UserInfo(
            int(member.id), clean_name(member.display_name), _avatar_url(member), True
        )
        found = await self._member_check(guild, member, info)
        if await self._is_dj(info.user_id):
            found = dataclasses.replace(found, already_dj=True)
        return found

    async def _is_dj(self, user_id: int) -> bool:
        """Whether a DJ has this Discord user ID (False without a database or on error)."""
        if self._ctx.db is None:
            return False
        try:
            return await get_dj_row(self._ctx.db, user_id) is not None
        except Exception:
            logger.warning("Could not look up the DJ of a Discord user", exc_info=True)
            return False

    async def _member_check(self, guild: Any, member: Any, info: UserInfo) -> DiscordCheck:
        """The check result for a member: can they see the DJ management channel."""
        channel = await self._management_channel(guild)
        if channel is None or member is None:
            return DiscordCheck(info, None, None)
        name = getattr(channel, "name", None)
        seen = bool(channel.permissions_for(member).view_channel)
        return DiscordCheck(info, seen, name if isinstance(name, str) else None)

    async def _management_channel(self, guild: Any) -> Any:
        if self._ctx.db is None:
            return None
        try:
            raw = await config_db.get_value(self._ctx.db, guild.id, MANAGEMENT_CHANNEL_KEY)
            return guild.get_channel(int(raw)) if raw else None
        except (ValueError, TypeError):
            return None
        except Exception:
            logger.warning("Could not read the DJ management channel", exc_info=True)
            return None

    async def list_admins(self) -> list[AdminRow]:
        registry = self._registry
        await registry.ensure_loaded()
        return [
            AdminRow(
                await self.describe(uid),
                registry.is_owner(uid),
                registry.custom(uid) is not None,
            )
            for uid in self._ctx.admin_ids()
        ]

    async def admin_row(self, raw_id: str) -> AdminRow | None:
        """The row for a valid id that is an owner or an added admin, else None."""
        try:
            user_id = _parse_id(raw_id)
            if user_id is None:
                return None
            registry = self._registry
            await registry.ensure_loaded()
            is_owner = registry.is_owner(user_id)
            if not is_owner and user_id not in registry.added:
                return None
            custom = registry.custom(user_id) is not None
            return AdminRow(await self.describe(user_id), is_owner, custom)
        except Exception:
            logger.warning("Could not look up an admin for the admin page", exc_info=True)
            return None

    async def add_admin(self, raw_id: str) -> ActionResult:
        await self._registry.ensure_loaded()
        user_id = _parse_id(raw_id)
        if user_id is None:
            return ActionResult(False, FORMAT_MESSAGE)
        change = await self._management.add(user_id, ACTOR)
        done = Change(f"added admin {change.name}") if change.ok and change.name else None
        return ActionResult(change.ok, change.message, change=done)

    async def remove_admin(self, raw_id: str) -> ActionResult:
        await self._registry.ensure_loaded()
        user_id = _parse_id(raw_id)
        if user_id is None:
            return ActionResult(False, FORMAT_MESSAGE)
        change = await self._management.remove(user_id, ACTOR)
        done = Change(f"removed admin {change.name}") if change.ok and change.name else None
        return ActionResult(change.ok, change.message, change=done)

    # --- admin rights ---

    async def default_rights(self) -> dict[str, bool] | None:
        """The stored default rights, or None while they cannot be read."""
        registry = self._registry
        await registry.ensure_loaded()
        return registry.defaults() if registry.rights_loaded else None

    def custom_rights(self, user_id: int) -> dict[str, bool] | None:
        """The custom set of an added admin, or None when they follow the defaults."""
        return self._registry.custom(user_id)

    async def save_admin_rights(
        self, raw_id: str, keys: list[str], version: str
    ) -> ActionResult:
        """Store the full set from the edit form: the given right keys on, all others off."""
        user_id = _parse_id(raw_id)
        if user_id is None:
            return ActionResult(False, FORMAT_MESSAGE)
        if version != rights_version():
            return ActionResult(False, RIGHTS_STALE)
        before = await self._effective_rights(user_id)
        values = full_rights(keys)
        change = await self._management.save_rights(user_id, values, ACTOR)
        count = _changed_switches(before, values) if before is not None else None
        done = None
        if change.ok and count != 0:
            done = Change(f"changed the rights of {change.name or user_id}", count=count)
        return ActionResult(change.ok, change.message, change=done)

    async def _effective_rights(self, user_id: int) -> dict[str, bool] | None:
        """The rights an added admin has now (own set or the defaults), None if unknown."""
        registry = self._registry
        await registry.ensure_loaded()
        if not registry.rights_loaded:
            return None
        return registry.custom(user_id) or registry.defaults()

    async def use_default_rights(self, raw_id: str) -> ActionResult:
        user_id = _parse_id(raw_id)
        if user_id is None:
            return ActionResult(False, FORMAT_MESSAGE)
        await self._registry.ensure_loaded()
        custom = self._registry.custom(user_id)
        defaults = self._registry.defaults() if self._registry.rights_loaded else None
        change = await self._management.clear_rights(user_id, ACTOR)
        done = None
        if change.ok and custom is not None:  # following the defaults already: no change
            count = _changed_switches(custom, defaults) if defaults is not None else None
            done = Change(
                f"reset the rights of {change.name or user_id} to the default rights",
                count=count or None,
            )
        return ActionResult(change.ok, change.message, change=done)

    async def save_default_rights(self, keys: list[str], version: str) -> ActionResult:
        if version != rights_version():
            return ActionResult(False, RIGHTS_STALE)
        await self._registry.ensure_loaded()
        before = self._registry.defaults() if self._registry.rights_loaded else None
        values = full_rights(keys)
        change = await self._management.save_default_rights(values, ACTOR)
        count = _changed_switches(before, values) if before is not None else None
        done = None
        if change.ok and count != 0:
            done = Change("changed the default rights", count=count)
        return ActionResult(change.ok, change.message, change=done)


def full_rights(keys: list[str]) -> dict[str, bool]:
    """Every right: on when its key was sent, off otherwise. Unknown keys are ignored."""
    sent = set(keys)
    return {right.key: right.key in sent for right in RIGHTS}


def _template_change(label: str, old: str | None, text: str, kind: str) -> Change | None:
    """The entry of a template save: old and new text (the recorder shortens both); an
    empty text resets to the default. None when the template in effect is the same; an
    old text that could not be read (None) counts as changed."""
    new = text if text.strip() else DEFAULT_TEMPLATES[kind]
    if new == old:
        return None
    if not text.strip():
        return Change(f"reset {label} to the default", old, new)
    return Change(f"changed {label}", old, new)
