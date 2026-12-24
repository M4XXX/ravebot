"""Admin cog: the admin slash commands (admin only, gated while the bot is idle).

Command tree (disnake nesting, spaces are levels):
  /config show
  /create event
  /post lineup update
  /book dj slot
  /cancel dj slot
  /cancel event
  /invite dj
  /dj add, /dj edit, /dj remove
  /list all djs
  /automatic dj booking
(/setup lives in bot/cogs/setup.py.)

[Source: architecture.md#Admin Whitelist: disnake Check Decorator]
"""
import logging
import weakref
from datetime import date
from datetime import time as time_of_day

import disnake
from disnake.ext import commands

from bot.cogs import SERVER_ONLY
from bot.context import BotContext
from bot.db import config as db_config
from bot.db import events as db_events
from bot.db.djs import get_all_djs, get_dj_by_discord_id
from bot.db.manual_events import mark_manual
from bot.guild import NOT_HOME_TEXT, is_home
from bot.policy import load_rules, rules_summary
from bot.services import activation, announcement_settings, poster_settings
from bot.services.admin_rights import OWNER_ONLY_COMMANDS
from bot.services.dj_admin import UNKNOWN_DJ, is_guest
from bot.services.event_defaults import (
    DEFAULT_SLOT_COUNT,
    DEFAULT_SLOT_MINUTES,
    DEFAULT_START,
    INVALID_DATE,
    default_event_shape,
    validate_event_draft,
)
from bot.services.event_names import FALLBACK_NAME, dated_id, default_name
from bot.services.event_replenish import mirror_new_event, replenish_guard
from bot.services.history import record_for_user
from bot.services.lineup import future_events, is_fully_booked, open_event, upcoming_event
from bot.services.logo import MAX_LOGO_BYTES
from bot.services.management_lineup import MANAGEMENT_CHANNEL_KEY, notify_management
from bot.services.outreach import parse_outreach_enabled
from bot.services.roles import DJ_ROLE_KEY, INVITES_ROLE_KEY
from bot.services.schedule import UNSET, clean_value
from bot.timezone import DEFAULT_TIMEZONE, local_today
from bot.ui import texts
from bot.ui.embeds import EmbedColors
from bot.ui.gates import ADMIN_IDLE_REPLY, has_right, refuse_in_maintenance, require_right
from bot.ui.setup_options import FIELD_LABELS, LIMITS, parse_hhmm

logger = logging.getLogger(__name__)

# Server only: Discord hides the command in private messages

# Leaf commands that work while the bot is idle (identified by qualified name)
IDLE_EXEMPT_COMMANDS = frozenset({"setup", "config show"})


def _schedule_on(raw: str | None) -> bool:
    """Missing or anything other than "false" means on."""
    return raw is None or raw.strip().lower() != "false"


def _today() -> date:
    return local_today()


class NotOwner(commands.CheckFailure):
    """A non-owner tried an owner-only command (OWNER_ONLY_COMMANDS)."""


# Interactions that passed admin_command_check: disnake runs the cog check at every
# nesting level of one command, and the levels below the first skip the work.
_PASSED: "weakref.WeakSet[disnake.ApplicationCommandInteraction]" = weakref.WeakSet()

_NESTING = (disnake.OptionType.sub_command_group, disnake.OptionType.sub_command)


def leaf_command_name(inter: disnake.ApplicationCommandInteraction) -> str | None:
    """The invoked leaf ("book dj slot") from the interaction data, None if unreadable.

    The data holds the top-level name; a sub-command group and a sub-command are nested
    options of type sub_command_group / sub_command. inter.application_command is the level
    being checked (a parent at the first level), so it is not used.
    """
    data = getattr(inter, "data", None)
    name = getattr(data, "name", None)
    if not isinstance(name, str):
        return None
    parts = [name]
    options = getattr(data, "options", None)
    while isinstance(options, list):
        nested = next((o for o in options if getattr(o, "type", None) in _NESTING), None)
        if nested is None:
            break
        parts.append(nested.name)
        options = nested.options
    return " ".join(parts)


def _is_owner(ctx: BotContext, user_id: int) -> bool:
    """Owners from the registry; without a registry nobody (owner-only fails closed)."""
    admins = getattr(ctx, "admins", None)
    return admins is not None and admins.is_owner(user_id)


async def admin_command_check(
    ctx: BotContext, inter: disnake.ApplicationCommandInteraction
) -> bool:
    """The gate of every admin slash command (AdminCog, SetupCog and the cogs that share it).

    In this order: server only, the home server (GUILD_ID), the admin list (with a retry
    load), the admin right of the invoked leaf (owner-only leaves refuse non-owners), then
    the idle rule. The leaf comes from the interaction data, so the first nesting level
    already decides for the leaf and no group callback runs before a refusal.
    Returning False raises CheckFailure, handled in cog_slash_command_error; a refusal that
    answered here leaves the response done.
    [Source: architecture.md#Admin Whitelist: disnake Check Decorator]
    [Source: epics.md#FR41, NFR6]
    """
    if inter in _PASSED:
        return True
    if inter.guild_id is None:
        # Private message: the same answer for everyone (no information leak)
        await inter.response.send_message(texts.ADMIN_SERVER_ONLY, ephemeral=True)
        return False
    if not is_home(inter.bot, inter.guild_id):
        # Another server (GUILD_ID, bot/guild.py): nothing is read or changed there
        await inter.response.send_message(NOT_HOME_TEXT, ephemeral=True)
        return False
    user_id = inter.author.id
    admins = getattr(ctx, "admins", None)
    if admins is not None and (not admins.is_admin(user_id) or not admins.rights_loaded):
        # The added admins or their rights may not be loaded yet (database hiccup at start)
        try:
            await admins.ensure_loaded()
        except Exception:
            logger.warning("Loading the admin list failed", exc_info=True)
    if not ctx.is_admin(user_id):
        return False
    # An unreadable leaf is a key no admin holds: only owners pass
    key = leaf_command_name(inter) or ""
    if key in OWNER_ONLY_COMMANDS:
        if not _is_owner(ctx, user_id):
            logger.info("Admin %s was refused the owner-only command %r", user_id, key)
            raise NotOwner("owner only")
    elif not await require_right(ctx, inter, key, retry=False):  # loaded above
        return False
    if key not in IDLE_EXEMPT_COMMANDS:
        # Idle: every other command gets the admin idle text (the answer is sent here)
        active = ctx.db is not None and await activation.is_active(ctx.db, inter.guild_id)
        if not active:
            await inter.response.send_message(ADMIN_IDLE_REPLY, ephemeral=True)
            return False
    _PASSED.add(inter)
    return True


class AdminCog(commands.Cog):
    """Admin slash commands — whitelist-gated via cog_slash_command_check."""

    def __init__(self, ctx: BotContext) -> None:
        self.ctx = ctx

    async def cog_slash_command_check(
        self, inter: disnake.ApplicationCommandInteraction
    ) -> bool:
        """Admin whitelist, server and idle checks: see admin_command_check."""
        return await admin_command_check(self.ctx, inter)

    async def cog_slash_command_error(
        self,
        inter: disnake.ApplicationCommandInteraction,
        error: Exception,
    ) -> None:
        """Respond with a permission denial when cog_slash_command_check returns False.

        Non-CheckFailure errors are logged and a generic ephemeral reply is sent
        so the user is never left without a response.
        [Source: epics.md#Story 1.4 AC3 — user sees "You don't have permission to use this command"]
        """
        if isinstance(error, commands.CheckFailure):
            if inter.response.is_done():
                return  # the check already answered (idle reply)
            await inter.response.send_message(
                "You don't have permission to use this command.",
                ephemeral=True,
            )
        else:
            logger.error(
                "Unexpected error in AdminCog slash command: %s", error, exc_info=True
            )
            if not inter.response.is_done():
                await inter.response.send_message(
                    "Something went wrong. Please try again in a moment.",
                    ephemeral=True,
                )
            else:
                try:
                    await inter.followup.send(
                        "Something went wrong. Please try again in a moment.",
                        ephemeral=True,
                    )
                except disnake.HTTPException:
                    logger.warning(
                        "AdminCog: could not send the error followup", exc_info=True
                    )

    @commands.slash_command(
        name="config", description="Show the bot settings (admin only)", contexts=SERVER_ONLY
    )
    async def config_base(self, inter: disnake.ApplicationCommandInteraction) -> None:
        """Top-level /config command."""
        pass

    @config_base.sub_command(name="show", description="Show all current bot settings")
    async def config_show(self, inter: disnake.ApplicationCommandInteraction) -> None:
        """List every setting with the stored value or the default, then the /setup hint."""
        guild_id = inter.guild_id
        if guild_id is None:
            await inter.response.send_message(texts.SETUP_NOT_IN_GUILD, ephemeral=True)
            return
        db = self.ctx.db
        if db is None:
            logger.error("AdminCog: DB pool is None in config_show")
            await inter.response.send_message(
                "The bot is not ready yet. Please try again in a moment.", ephemeral=True
            )
            return

        async def stored(key: str) -> str | None:
            return await db_config.get_value(db, guild_id, key)

        def shown(raw: str | None, default: str) -> str:
            return raw if raw else f"{default} (default)"

        def channel(raw: str | None) -> str:
            return f"<#{raw}>" if raw else "not set"

        def role(raw: str | None, fallback: str) -> str:
            return f"<@&{raw}>" if raw else f"{fallback} (default)"

        raw_enabled = await stored("outreach_enabled")
        channel_id: int | None = None
        general_on = start_on = False
        try:
            loaded = await announcement_settings.load_settings(db, guild_id)
            channel_id, general_on = loaded.channel_id, loaded.general_enabled
            start_on = loaded.start_enabled
        except Exception:
            logger.warning("AdminCog: could not read the announcement settings", exc_info=True)
        poster_on = False
        poster_channel: int | None = None
        try:
            posters = await poster_settings.load(db, guild_id, self.ctx.poster_intent)
            poster_on, poster_channel = posters.enabled, posters.channel_id
        except Exception:
            logger.warning("AdminCog: could not read the poster settings", exc_info=True)
        active = await activation.is_active(db, guild_id)
        lines = [
            "**Bot settings**",
            f"DJ channel: {channel(await stored('dj_channel'))}",
            f"Log channel: {channel(await stored('log_channel'))}",
            f"DJ Management channel: {channel(await stored(MANAGEMENT_CHANNEL_KEY))}",
            *texts.announcement_summary_lines(channel_id, general_on, start_on),
            *texts.poster_summary_lines(poster_on, poster_channel),
            f"DJ role: {role(await stored(DJ_ROLE_KEY), 'DJ')}",
            f"Invites role: {role(await stored(INVITES_ROLE_KEY), 'Active Booking')}",
            f"Time zone: {shown(await stored('timezone'), DEFAULT_TIMEZONE)}",
            f"Slots per event: {shown(await stored('slots_per_event'), '6')}",
            f"Start time (local): {shown(await stored('default_start_time'), '20:00')}",
            f"Slot length (minutes): {shown(await stored('slot_duration_minutes'), '60')}",
            *rules_summary(await load_rules(db, guild_id)),
            "Scheduled events: "
            f"{'on' if _schedule_on(await stored('event_schedule_enabled')) else 'off'}",
            f"One event every (days): {shown(await stored('event_interval_days'), '7')}",
            f"First event date: {await stored('first_event_date') or 'not set'}",
            f"Future events kept ready: {shown(await stored('event_lookahead_count'), '6')}",
            f"Automatic invites: {'on' if parse_outreach_enabled(raw_enabled) else 'off'}",
            "Start asking (days before an event): "
            f"{shown(await stored('outreach_days_before'), '14')}",
            "Wait between two invites to the same DJ (hours): "
            f"{shown(await stored('outreach_cooldown_hours'), '12')}",
            f"Bot status: {'active' if active else 'idle'}",
        ]
        if not active:
            lines.insert(0, texts.SETUP_NOT_FINISHED)
        lines.append("")
        lines.append(texts.CONFIG_SHOW_HINT)
        await inter.response.send_message("\n".join(lines), ephemeral=True)

    @commands.slash_command(
        name="create", description="Create things by hand (admin only)", contexts=SERVER_ONLY
    )
    async def create_base(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @create_base.sub_command(
        name="event", description="Manually create a new event"
    )
    async def create_event(
        self,
        inter: disnake.ApplicationCommandInteraction,
        date_str: str = commands.Param(
            name="date", description="Event date in YYYY-MM-DD format"
        ),
        slots: int | None = commands.Param(
            None,
            description="Number of slots (default from setup)",
            ge=1,
            le=LIMITS["slots_per_event"],
        ),
        start: str | None = commands.Param(
            None, description="Start time HH:MM (default from setup)"
        ),
        slot_minutes: int | None = commands.Param(
            None,
            description="Slot length in minutes (default from setup)",
            ge=1,
            le=LIMITS["slot_duration_minutes"],
        ),
        genre: str | None = commands.Param(None, description="Genre of the event"),
        location: str | None = commands.Param(None, description="Location of the event"),
        note: str | None = commands.Param(None, description="Note shown with the event"),
        name: str | None = commands.Param(
            None, description="Name of the event (default from the schedule page)"
        ),
    ) -> None:
        """Create a new event (Postgres, mirrored to Notion) on the specified future date.

        Validates date format and that it is strictly in the future.
        The event ID is the date and the name (the option, else the default name); start,
        slot length and slot count come from the optional options, else from default_event_shape()
        (config). The event is recorded as manual: the event scheduler ignores it.
        Protected by cog_slash_command_check — admin-only.

        [Source: epics.md#Story 7.1 AC5, AC6, AC7 — FR40]
        """
        if await refuse_in_maintenance(inter, self.ctx):
            return
        if self.ctx.db is None:
            await inter.response.send_message(
                "The bot is not ready yet. Please try again in a moment.", ephemeral=True
            )
            return

        try:
            event_date = date.fromisoformat(date_str)
        except ValueError:
            await inter.response.send_message(INVALID_DATE, ephemeral=True)
            return

        start_errors = []
        start_time = None
        if start is not None:
            normalized = parse_hhmm(start)
            if normalized is None:
                label = FIELD_LABELS["default_start_time"]
                start_errors.append(f"Invalid {label}: use a time like 21:30.")
            else:
                start_time = time_of_day.fromisoformat(normalized)
        # Options left out take the setup defaults, which are valid by construction
        given = db_events.EventDraft(
            event_id=dated_id(event_date, name or FALLBACK_NAME),
            date=event_date,
            start=start_time if start_time is not None else DEFAULT_START,
            slot_minutes=slot_minutes if slot_minutes is not None else DEFAULT_SLOT_MINUTES,
            slot_count=slots if slots is not None else DEFAULT_SLOT_COUNT,
        )
        errors = validate_event_draft(given, today=_today()) + start_errors
        values = {"genre": genre, "location": location, "note": note}
        for kind, raw in {"name": name, **values}.items():
            try:
                clean_value(kind, raw)
            except ValueError as exc:
                errors.append(str(exc))
        if errors:
            await inter.response.send_message("\n".join(errors), ephemeral=True)
            return

        assert inter.guild_id is not None
        # Creating the event and its slot rows can exceed Discord's 3 s deadline.
        await inter.response.defer(ephemeral=True)
        shape = await default_event_shape(self.ctx.db, inter.guild_id)
        own_name = clean_value("name", name)
        event_id = dated_id(
            event_date, own_name or await default_name(self.ctx.db, inter.guild_id)
        )
        # Hold the replenish lock until the event is marked manual: a poll in between would
        # count the new event as scheduled.
        async with replenish_guard():
            event_start = start_time if start_time is not None else shape.start
            slot_count = slots if slots is not None else shape.slot_count
            slot_length = slot_minutes if slot_minutes is not None else shape.slot_minutes
            draft = db_events.EventDraft(
                event_id=event_id,
                date=event_date,
                start=event_start,
                slot_minutes=slot_length,
                slot_count=slot_count,
                name_by_hand=own_name is not None,
            )
            try:
                # Writes the event and its slot rows in one transaction
                event = await db_events.insert_event(self.ctx.db, draft)
            except db_events.DuplicateEventError:
                await inter.followup.send(
                    texts.NAME_TAKEN, ephemeral=True
                )
                return
            except Exception:
                logger.exception("create_event: insert_event() failed for %s", event_date)
                await inter.followup.send(
                    "Could not create the event. Please try again in a moment.",
                    ephemeral=True,
                )
                return
            # Manual events are ignored by the event scheduler
            marked = True
            try:
                await mark_manual(self.ctx.db, event.page_id)
            except Exception:
                marked = False
                logger.warning(
                    "create_event: could not record %r as manual", event_id, exc_info=True
                )

        await record_for_user(
            self.ctx, inter.author, "create event",
            f"created event {texts.event_name(event)} on {event_date.isoformat()}",
        )
        notify_management(self.ctx)
        given_values = {k: v for k, v in values.items() if clean_value(k, v) is not None}
        values_saved = True
        if given_values:
            try:
                if self.ctx.schedule_service is None:
                    raise RuntimeError("schedule service is not ready")
                event = await self.ctx.schedule_service.set_event_values(
                    inter.guild_id, event.page_id, **given_values
                )
            except Exception:
                values_saved = False
                logger.warning(
                    "create_event: could not set the values of %r", event_id, exc_info=True
                )
        mirror_new_event(self.ctx, event)
        note_text = ("" if marked else texts.CREATE_EVENT_NOT_MARKED) + (
            "" if values_saved else texts.CREATE_EVENT_VALUES_NOT_SAVED
        )
        await inter.followup.send(
            f"Event created for {texts.slot_when(event, 0)}.{note_text}",
            ephemeral=True
        )

    @commands.slash_command(
        name="edit", description="Edit things by hand (admin only)", contexts=SERVER_ONLY
    )
    async def edit_base(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @edit_base.sub_command(
        name="event", description="Set name, genre, location or note of an event"
    )
    async def edit_event(
        self,
        inter: disnake.ApplicationCommandInteraction,
        event: str = commands.Param(description="The event (pick one from the list)"),
        genre: str | None = commands.Param(None, description="Genre of the event"),
        location: str | None = commands.Param(None, description="Location of the event"),
        note: str | None = commands.Param(None, description="Note shown with the event"),
        clear: str | None = commands.Param(
            None,
            description="Remove a value (the default name or the rules apply again)",
            choices=["name", "genre", "location", "note"],
        ),
        name: str | None = commands.Param(None, description="The event's own name"),
    ) -> None:
        """Set or clear an event's name, genre, location and note through ScheduleService."""
        if await refuse_in_maintenance(inter, self.ctx):
            return
        service = self.ctx.schedule_service
        if self.ctx.db is None or service is None or inter.guild_id is None:
            await inter.response.send_message(texts.SCHEDULE_NOT_READY, ephemeral=True)
            return
        given = {"name": name, "genre": genre, "location": location, "note": note}
        if clear is None and all(v is None for v in given.values()):
            await inter.response.send_message(texts.EDIT_EVENT_NEEDS_OPTION, ephemeral=True)
            return
        if clear is not None and given[clear] is not None:
            await inter.response.send_message(texts.EDIT_EVENT_CLEAR_CONFLICT, ephemeral=True)
            return
        values = {k: (UNSET if v is None else v) for k, v in given.items()}
        if clear is not None:
            values[clear] = None
        await inter.response.defer(ephemeral=True)
        try:
            found = next(
                (e for e in await db_events.list_events(self.ctx.db) if e.event_id == event),
                None,
            )
            if found is None:
                raise LookupError(event)
            updated = await service.set_event_values(inter.guild_id, found.page_id, **values)
        except ValueError as exc:
            await inter.followup.send(str(exc), ephemeral=True)
            return
        except LookupError:
            await inter.followup.send(texts.EDIT_EVENT_NOT_FOUND, ephemeral=True)
            return
        changed = [
            (label, getattr(found, attr), getattr(updated, attr))
            for label, attr in (("genre", "genre"), ("location", "location"), ("note", "notes"))
            if getattr(found, attr) != getattr(updated, attr)
        ]
        if found.event_id != updated.event_id:
            changed.insert(0, ("name", texts.event_name(found), texts.event_name(updated)))
        if changed:
            await record_for_user(
                self.ctx, inter.author, "edit event",
                f"changed {', '.join(c[0] for c in changed)} of {updated.event_id}",
                old=changed[0][1] if len(changed) == 1 else None,
                new=changed[0][2] if len(changed) == 1 else None,
            )
        await inter.followup.send(texts.edit_event_done(updated), ephemeral=True)

    @edit_event.autocomplete("event")
    async def edit_event_autocomplete(
        self, inter: disnake.ApplicationCommandInteraction, user_input: str
    ) -> list[str]:
        return await self.future_event_autocomplete(inter, user_input, key="edit event")

    @commands.slash_command(
        name="post", description="Post to the DJ channel (admin only)", contexts=SERVER_ONLY
    )
    async def post_base(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @post_base.sub_command_group(name="lineup", description="Lineup posts (admin only)")
    async def post_lineup_group(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @post_lineup_group.sub_command(
        name="update",
        description="Post the lineup of the next open event (or a chosen future event)",
    )
    async def post_lineup_update(
        self,
        inter: disnake.ApplicationCommandInteraction,
        event: str | None = commands.Param(
            default=None,
            description="Event ID (default: the next event with open slots)",
        ),
    ) -> None:
        """Post a new lineup message. Admin-only through the cog check."""
        if self.ctx.db is None or self.ctx.lineup_service is None:
            await inter.response.send_message(
                "Bot is not ready. Please try again.", ephemeral=True
            )
            return

        await inter.response.defer(ephemeral=True)

        try:
            events = await db_events.list_events(self.ctx.db)
        except Exception:
            logger.exception("post_lineup_update: list_events() failed")
            await inter.followup.send(
                "Could not fetch the events. Please try again.", ephemeral=True
            )
            return

        today = _today()
        if event is None:
            chosen = open_event(events, today)
            if chosen is None:
                full = upcoming_event(events, today) is not None
                await inter.followup.send(
                    texts.NO_OPEN_LINEUP if full else texts.NO_LINEUP, ephemeral=True
                )
                return
        else:
            wanted = event.strip().casefold()
            chosen = next(
                (e for e in future_events(events, today) if e.event_id.casefold() == wanted),
                None,
            )
            if chosen is None:
                await inter.followup.send(
                    "That event is not available. Pick one from the list.", ephemeral=True
                )
                return

        try:
            posted = await self.ctx.lineup_service.post_event(chosen)
        except Exception:
            logger.exception("post_lineup_update: post_event failed")
            posted = False

        if posted:
            await record_for_user(
                self.ctx, inter.author, "post lineup update",
                f"posted the lineup update for {chosen.event_id}",
            )
            await inter.followup.send("Lineup posted.", ephemeral=True)
        else:
            await inter.followup.send(
                "Could not post the lineup. Check that the DJ channel is set and the bot "
                "can write there.",
                ephemeral=True,
            )

    @post_lineup_update.autocomplete("event")
    async def post_event_autocomplete(
        self, inter: disnake.ApplicationCommandInteraction, user_input: str
    ) -> list[str]:
        return await self.future_event_autocomplete(inter, user_input, key="post lineup update")

    async def future_event_autocomplete(
        self, inter: disnake.ApplicationCommandInteraction, user_input: str, *, key: str
    ) -> list[str]:
        """Event IDs of future events matching the typed text (max 25).

        disnake runs no cog check for autocomplete and passes the top-level command only:
        the wrapper names its leaf `key`; admins with that right only, nothing while idle.
        """
        if not await has_right(self.ctx, inter.author.id, key):
            return []
        guild_id = inter.guild_id
        if (
            self.ctx.db is None
            or guild_id is None
            or not await activation.is_active(self.ctx.db, guild_id)
        ):
            return []
        try:
            events = await db_events.list_events(self.ctx.db)
        except Exception:
            logger.warning("event autocomplete: list_events() failed", exc_info=True)
            return []
        needle = user_input.strip().casefold()
        ids = [e.event_id for e in future_events(events, _today())]
        return [i for i in ids if needle in i.casefold()][:25]

    @commands.slash_command(
        name="book", description="Book DJs (admin only)", contexts=SERVER_ONLY
    )
    async def book_base(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @book_base.sub_command_group(name="dj", description="Book a DJ (admin only)")
    async def book_dj_group(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @commands.slash_command(
        name="cancel", description="Cancel bookings or events (admin only)", contexts=SERVER_ONLY
    )
    async def cancel_base(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @cancel_base.sub_command_group(name="dj", description="Cancel a DJ (admin only)")
    async def cancel_dj_group(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @book_dj_group.sub_command(
        name="slot", description="Force-book a DJ into an event slot (bypasses confirmation)"
    )
    async def book_dj_slot(
        self,
        inter: disnake.ApplicationCommandInteraction,
        event: str = commands.Param(description="Event ID (pick one from the list)"),
        slot: int = commands.Param(ge=1, description="Slot number (1 = first slot of event)"),
        dj: disnake.Member | None = commands.Param(
            default=None, description="The DJ to book (a server member)"
        ),
        guest: str | None = commands.Param(
            default=None, description="Or a DJ from the DJ list (guests without Discord)"
        ),
    ) -> None:
        """Force-book a DJ into a slot in Postgres without confirmation.

        Uses AdminBookingService.book_slot_override().
        Protected by cog_slash_command_check — admin-only.

        [Source: epics.md#Story 6.3 AC1, AC4]
        [Source: bot/services/admin_booking.py -- AdminBookingService.book_slot_override()]
        """
        if await refuse_in_maintenance(inter, self.ctx):
            return
        if self.ctx.admin_booking_service is None:
            await inter.response.send_message(
                "The bot is not ready yet. Please try again in a moment.", ephemeral=True
            )
            return
        # The database work can exceed Discord's 3 s response deadline: defer first.
        await inter.response.defer(ephemeral=True)
        target = await self._resolve_dj(inter, dj, guest)
        if target is None:
            return
        dj_id, dj_name, dj_mention = target
        success, msg = await self.ctx.admin_booking_service.book_slot_override(
            admin_name=inter.author.name,
            dj_id=dj_id,
            dj_name=dj_name,
            event_name=event,
            slot_num=slot,
        )
        if success:
            await record_for_user(
                self.ctx, inter.author, "book dj slot",
                f"booked {dj_name} into slot {slot} of {event}",
            )
            await inter.followup.send(
                f"Done. {dj_mention} is booked into slot {slot} of '{event}'.",
                ephemeral=True,
            )
        else:
            await inter.followup.send(msg, ephemeral=True)

    @book_dj_slot.autocomplete("guest")
    async def book_guest_autocomplete(
        self, inter: disnake.ApplicationCommandInteraction, user_input: str
    ) -> list[str]:
        return await self.dj_name_autocomplete(inter, user_input, key="book dj slot")

    @book_dj_slot.autocomplete("event")
    async def book_event_autocomplete(
        self, inter: disnake.ApplicationCommandInteraction, user_input: str
    ) -> list[str]:
        return await self.future_event_autocomplete(inter, user_input, key="book dj slot")

    @cancel_dj_group.sub_command(
        name="slot", description="Force-cancel a DJ's event booking"
    )
    async def cancel_dj_slot(
        self,
        inter: disnake.ApplicationCommandInteraction,
        event: str = commands.Param(description="Event ID (pick one from the list)"),
        slot: int = commands.Param(ge=1, description="Slot number (1 = first slot of event)"),
        dj: disnake.Member | None = commands.Param(
            default=None, description="The DJ whose booking to cancel (a server member)"
        ),
        guest: str | None = commands.Param(
            default=None, description="Or a DJ from the DJ list (guests without Discord)"
        ),
    ) -> None:
        """Force-cancel a DJ's booking, freeing the slot in Postgres.

        Uses AdminBookingService.cancel_slot_override().
        Returns 'No booking found' if the slot is not held by this DJ (AC3).
        Protected by cog_slash_command_check — admin-only.

        [Source: epics.md#Story 6.3 AC2, AC3, AC4]
        [Source: bot/services/admin_booking.py -- AdminBookingService.cancel_slot_override()]
        """
        if await refuse_in_maintenance(inter, self.ctx):
            return
        if self.ctx.admin_booking_service is None:
            await inter.response.send_message(
                "The bot is not ready yet. Please try again in a moment.", ephemeral=True
            )
            return
        # The database work can exceed Discord's 3 s response deadline: defer first.
        await inter.response.defer(ephemeral=True)
        target = await self._resolve_dj(inter, dj, guest)
        if target is None:
            return
        dj_id, dj_name, dj_mention = target
        success, msg = await self.ctx.admin_booking_service.cancel_slot_override(
            admin_name=inter.author.name,
            dj_id=dj_id,
            dj_name=dj_name,
            event_name=event,
            slot_num=slot,
        )
        if success:
            await record_for_user(
                self.ctx, inter.author, "cancel dj slot",
                f"cancelled {dj_name} from slot {slot} of {event}",
            )
            await inter.followup.send(
                f"Done. {dj_mention}'s booking in slot {slot} of '{event}' is cancelled.",
                ephemeral=True,
            )
        else:
            await inter.followup.send(msg, ephemeral=True)

    @cancel_dj_slot.autocomplete("guest")
    async def cancel_guest_autocomplete(
        self, inter: disnake.ApplicationCommandInteraction, user_input: str
    ) -> list[str]:
        return await self.dj_name_autocomplete(inter, user_input, key="cancel dj slot")

    @cancel_dj_slot.autocomplete("event")
    async def cancel_event_autocomplete(
        self, inter: disnake.ApplicationCommandInteraction, user_input: str
    ) -> list[str]:
        return await self.future_event_autocomplete(inter, user_input, key="cancel dj slot")

    @cancel_base.sub_command(
        name="event", description="Cancel an upcoming event and tell its DJs"
    )
    async def cancel_event(
        self,
        inter: disnake.ApplicationCommandInteraction,
        event: str = commands.Param(description="The event to cancel (pick one from the list)"),
    ) -> None:
        """Ask for confirmation, then cancel the event through EventCancelService.

        Nothing is changed or sent before the admin presses "Cancel event".
        """
        if await refuse_in_maintenance(inter, self.ctx):
            return
        service = self.ctx.event_cancel_service
        if service is None:
            await inter.response.send_message(
                "The bot is not ready yet. Please try again in a moment.", ephemeral=True
            )
            return
        await inter.response.defer(ephemeral=True)
        preview = await service.preview(event)
        if preview is None:
            await inter.followup.send(texts.EVENT_NOT_CANCELABLE, ephemeral=True)
            return
        told = [
            texts.dj_line(dj.name, preview.event, dj.slot_indexes)
            for dj in preview.djs
            if dj.reachable
        ]
        by_hand = [dj.name for dj in preview.djs if not dj.reachable]
        view = _ConfirmCancelEvent(
            self.ctx, service, preview.event.event_id, inter.author.id, inter
        )
        await inter.followup.send(
            texts.cancel_event_confirm(preview.event, told, by_hand), view=view, ephemeral=True
        )

    @cancel_event.autocomplete("event")
    async def cancel_whole_event_autocomplete(
        self, inter: disnake.ApplicationCommandInteraction, user_input: str
    ) -> list[str]:
        return await self.future_event_autocomplete(inter, user_input, key="cancel event")

    @commands.slash_command(
        name="invite", description="Invite DJs to events (admin only)", contexts=SERVER_ONLY
    )
    async def invite_base(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @invite_base.sub_command(
        name="dj", description="Ask one DJ by DM to take a slot of an event"
    )
    async def invite_dj(
        self,
        inter: disnake.ApplicationCommandInteraction,
        event: str = commands.Param(description="An event with open slots (pick from the list)"),
        dj: disnake.Member = commands.Param(description="The DJ to invite"),
    ) -> None:
        if await refuse_in_maintenance(inter, self.ctx):
            return
        service = self.ctx.outreach_service
        if service is None:
            await inter.response.send_message(
                "The bot is not ready yet. Please try again in a moment.", ephemeral=True
            )
            return
        await inter.response.defer(ephemeral=True)
        result = await service.invite_dj(event, dj, inter.author.display_name, self.ctx)
        if result.summary is not None:
            await record_for_user(self.ctx, inter.author, "invite dj", result.summary)
        await inter.followup.send(result.reply, ephemeral=True)

    @invite_dj.autocomplete("event")
    async def invite_event_autocomplete(
        self, inter: disnake.ApplicationCommandInteraction, user_input: str
    ) -> list[str]:
        """Upcoming events that still have an open slot."""
        if not await has_right(self.ctx, inter.author.id, "invite dj"):
            return []
        if (
            self.ctx.db is None
            or inter.guild_id is None
            or not await activation.is_active(self.ctx.db, inter.guild_id)
        ):
            return []
        try:
            events = await db_events.list_events(self.ctx.db)
        except Exception:
            logger.warning("invite event autocomplete failed", exc_info=True)
            return []
        needle = user_input.strip().casefold()
        return [
            e.event_id
            for e in future_events(events, _today())
            if not is_fully_booked(e) and needle in e.event_id.casefold()
        ][:25]

    @commands.slash_command(
        name="automatic", description="Automatic bookings (admin only)", contexts=SERVER_ONLY
    )
    async def automatic_base(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @automatic_base.sub_command_group(name="dj", description="DJ settings (admin only)")
    async def automatic_dj_group(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @automatic_dj_group.sub_command(
        name="booking",
        description="Turn automatic booking invites on or off for a DJ",
    )
    async def automatic_dj_booking(
        self,
        inter: disnake.ApplicationCommandInteraction,
        dj: disnake.Member = commands.Param(description="The DJ to update"),
        enabled: bool = commands.Param(
            description="on = add to the booking pool, off = remove"
        ),
    ) -> None:
        """Set active_booking in DB and sync the Active Booking Discord role.

        Uses AdminBookingService.set_dj_active_status().
        Protected by cog_slash_command_check — admin-only.

        [Source: epics.md#Story 6.4 AC1, AC2, AC3, AC4]
        [Source: bot/services/admin_booking.py -- AdminBookingService.set_dj_active_status()]
        """
        if self.ctx.admin_booking_service is None:
            await inter.response.send_message(
                "The bot is not ready yet. Please try again in a moment.", ephemeral=True
            )
            return
        before: bool | None = None  # the booking state before; None when unknown
        try:
            row = await get_dj_by_discord_id(self.ctx.db, dj.id) if self.ctx.db else None
            before = bool(row["active_booking"]) if row is not None else None
        except Exception:
            logger.warning("automatic dj booking: reading the old state failed", exc_info=True)
        success, msg = await self.ctx.admin_booking_service.set_dj_active_status(
            inter.guild_id,
            dj.id,
            dj.display_name,
            enabled,
        )
        if success and before is not enabled:
            state = "on" if enabled else "off"
            await record_for_user(
                self.ctx, inter.author, "automatic dj booking",
                f"switched automatic booking {state} for {dj.display_name}",
                old=None if before is None else ("on" if before else "off"),
                new=state,
            )
        if success:
            if enabled:
                reply = f"{dj.mention} is now active in the booking pool."
            else:
                reply = f"{dj.mention} has been removed from the booking pool."
            await inter.response.send_message(reply, ephemeral=True)
        else:
            await inter.response.send_message(msg, ephemeral=True)

    @commands.slash_command(
        name="list", description="Lists (admin only)", contexts=SERVER_ONLY
    )
    async def list_base(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @list_base.sub_command_group(name="all", description="Lists (admin only)")
    async def list_all_group(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @list_all_group.sub_command(
        name="djs", description="List all registered DJs and their booking status"
    )
    async def list_all_djs(
        self,
        inter: disnake.ApplicationCommandInteraction,
    ) -> None:
        """Query djs table and display all registered DJs with active status.

        Uses NEBULA_WHITE embed (plain list style).
        Protected by cog_slash_command_check — admin-only.

        [Source: epics.md#Story 6.5 AC3, AC4, AC5 — FR39]
        """
        if self.ctx.db is None:
            await inter.response.send_message(
                "The bot is not ready yet. Please try again in a moment.", ephemeral=True
            )
            return

        djs = await get_all_djs(self.ctx.db)

        if not djs:
            await inter.response.send_message("No DJs registered yet.", ephemeral=True)
            return

        lines = [
            (
                f"{dj['dj_name']} · Guest (no Discord)"
                if is_guest(dj["discord_user_id"])
                else f"<@{dj['discord_user_id']}> · {dj['dj_name']} · "
                f"{'Active' if dj['active_booking'] else 'Inactive'}"
            )
            for dj in djs
        ]
        # An embed holds at most 4096 characters and a message at most 10 embeds
        pages: list[list[str]] = [[]]
        for line in lines:
            line = line[:500]
            if sum(len(x) + 1 for x in pages[-1]) + len(line) > 4000:
                pages.append([])
            pages[-1].append(line)
        embeds = [
            disnake.Embed(
                title="📋 Registered DJs" if i == 0 else None,
                description="\n".join(page),
                color=EmbedColors.NEBULA_WHITE,
            )
            for i, page in enumerate(pages)
        ]
        shown = embeds[:10]
        footer = f"{len(djs)} DJ(s) registered"
        if len(embeds) > 10:
            footer += " (list cut, too long for one message)"
        shown[-1].set_footer(text=footer)
        await inter.response.send_message(embeds=shown, ephemeral=True)


    # ------------------------------------------------------------------ /dj

    async def dj_name_autocomplete(
        self, inter: disnake.ApplicationCommandInteraction, user_input: str, *, key: str
    ) -> list[str]:
        """DJ names from the DJ list matching the typed text (max 25).

        Admins with the right of the wrapper's leaf `key` only (no cog check runs here).
        """
        if not await has_right(self.ctx, inter.author.id, key):
            return []
        service = self.ctx.dj_admin_service
        if service is None:
            return []
        if (
            self.ctx.db is None
            or inter.guild_id is None
            or not await activation.is_active(self.ctx.db, inter.guild_id)
        ):
            return []
        try:
            rows = await service.list_djs()
        except Exception:
            logger.warning("DJ name autocomplete failed", exc_info=True)
            return []
        needle = user_input.strip().casefold()
        return [r["dj_name"] for r in rows if needle in r["dj_name"].casefold()][:25]

    async def _resolve_dj(
        self,
        inter: disnake.ApplicationCommandInteraction,
        member: disnake.Member | None,
        guest_name: str | None,
    ) -> tuple[int, str, str] | None:
        """(id, name, mention text) for /book and /cancel; answers the admin and returns
        None when the choice is invalid."""
        if (member is None) == (guest_name is None):
            await inter.followup.send(
                "Pick exactly one: the dj option (a server member) or the guest option "
                "(a DJ from the DJ list).",
                ephemeral=True,
            )
            return None
        if member is not None:
            return member.id, member.display_name, member.mention
        service = self.ctx.dj_admin_service
        row = await service.find_by_name(guest_name or "") if service is not None else None
        if row is None:
            await inter.followup.send(UNKNOWN_DJ, ephemeral=True)
            return None
        return row["discord_user_id"], row["dj_name"], f"**{row['dj_name']}**"

    async def _read_logo(
        self, inter: disnake.ApplicationCommandInteraction, logo: disnake.Attachment | None
    ) -> tuple[bool, bytes | None]:
        """(ok, bytes). On a bad file the admin is answered and ok is False."""
        if logo is None:
            return True, None
        if logo.size > MAX_LOGO_BYTES:
            await inter.followup.send(
                "The logo is too big. Use a PNG or JPEG under 5 MB.", ephemeral=True
            )
            return False, None
        try:
            return True, await logo.read()
        except disnake.HTTPException:
            await inter.followup.send("The logo could not be downloaded.", ephemeral=True)
            return False, None

    @commands.slash_command(
        name="dj", description="Manage the DJ list (admin only)", contexts=SERVER_ONLY
    )
    async def dj_base(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @dj_base.sub_command(
        name="add",
        description="Add a DJ to the DJ list (also DJs who are not on the server)",
    )
    async def dj_add(
        self,
        inter: disnake.ApplicationCommandInteraction,
        name: str = commands.Param(description="DJ name"),
        link: str = commands.Param(description="Stream link"),
        backup_link: str | None = commands.Param(default=None, description="Backup stream link"),
        vrchat_name: str | None = commands.Param(default=None, description="VRChat name"),
        logo: disnake.Attachment | None = commands.Param(
            default=None, description="Logo (PNG or JPEG, up to 5 MB)"
        ),
        discord_user: disnake.User | None = commands.Param(
            default=None, description="The DJ's Discord account. Leave empty for a guest."
        ),
    ) -> None:
        if await refuse_in_maintenance(inter, self.ctx):
            return
        service = self.ctx.dj_admin_service
        if service is None:
            await inter.response.send_message(
                "The bot is not ready yet. Please try again in a moment.", ephemeral=True
            )
            return
        await inter.response.defer(ephemeral=True)
        ok, image = await self._read_logo(inter, logo)
        if not ok:
            return
        result = await service.add_dj(
            admin_name=inter.author.name,
            name=name,
            link=link,
            alt_link=backup_link,
            vrchat=vrchat_name,
            discord_id=discord_user.id if discord_user is not None else None,
            logo=image,
        )
        if result.ok and result.dj_name:
            await record_for_user(
                self.ctx, inter.author, "dj add", f"added DJ {result.dj_name}"
            )
        await inter.followup.send(result.reply_text(), ephemeral=True)

    @dj_base.sub_command(name="edit", description="Change a DJ on the DJ list")
    async def dj_edit(
        self,
        inter: disnake.ApplicationCommandInteraction,
        dj: str = commands.Param(description="The DJ to change"),
        name: str | None = commands.Param(default=None, description="New DJ name"),
        link: str | None = commands.Param(default=None, description="New stream link"),
        backup_link: str | None = commands.Param(
            default=None, description="New backup link (send - to remove it)"
        ),
        vrchat_name: str | None = commands.Param(
            default=None, description="New VRChat name (send - to remove it)"
        ),
        logo: disnake.Attachment | None = commands.Param(
            default=None, description="New logo (PNG or JPEG, up to 5 MB)"
        ),
    ) -> None:
        if await refuse_in_maintenance(inter, self.ctx):
            return
        service = self.ctx.dj_admin_service
        if service is None:
            await inter.response.send_message(
                "The bot is not ready yet. Please try again in a moment.", ephemeral=True
            )
            return
        await inter.response.defer(ephemeral=True)
        row = await service.find_by_name(dj)
        if row is None:
            await inter.followup.send(UNKNOWN_DJ, ephemeral=True)
            return
        ok, image = await self._read_logo(inter, logo)
        if not ok:
            return
        fields: dict[str, str | None] = {}
        for key, value in (
            ("name", name), ("link", link), ("alt_link", backup_link), ("vrchat", vrchat_name),
        ):
            if value is not None:
                fields[key] = "" if value.strip() == "-" else value
        result = await service.edit_dj(
            admin_name=inter.author.name,
            dj_id=row["discord_user_id"],
            fields=fields,
            logo=image,
        )
        if result.ok and result.changes:
            labels = [change[0] for change in result.changes]
            await record_for_user(
                self.ctx, inter.author, "dj edit",
                f"changed {', '.join(labels)} of DJ {result.dj_name}",
                old=result.changes[0][1] if len(labels) == 1 else None,
                new=result.changes[0][2] if len(labels) == 1 else None,
            )
        await inter.followup.send(result.reply_text(), ephemeral=True)

    @dj_base.sub_command(name="remove", description="Delete a DJ from the DJ list")
    async def dj_remove(
        self,
        inter: disnake.ApplicationCommandInteraction,
        dj: str = commands.Param(description="The DJ to delete"),
    ) -> None:
        if await refuse_in_maintenance(inter, self.ctx):
            return
        service = self.ctx.dj_admin_service
        if service is None:
            await inter.response.send_message(
                "The bot is not ready yet. Please try again in a moment.", ephemeral=True
            )
            return
        await inter.response.defer(ephemeral=True)
        row = await service.find_by_name(dj)
        if row is None:
            await inter.followup.send(UNKNOWN_DJ, ephemeral=True)
            return
        try:
            bookings = await service.future_bookings(row["discord_user_id"])
        except Exception:
            logger.warning("dj remove: listing the bookings failed", exc_info=True)
            await inter.followup.send(texts.GENERIC_ERROR, ephemeral=True)
            return
        text = f"Delete the DJ **{row['dj_name']}**?"
        if bookings:
            text += "\nTheir upcoming bookings are cancelled:\n" + "\n".join(
                texts.dj_booking_line(event, index) for event, index in bookings[:15]
            )
        view = _ConfirmDelete(self.ctx, service, row["discord_user_id"], inter.author.id)
        await inter.followup.send(text, view=view, ephemeral=True)

    @dj_edit.autocomplete("dj")
    async def dj_edit_autocomplete(
        self, inter: disnake.ApplicationCommandInteraction, user_input: str
    ) -> list[str]:
        return await self.dj_name_autocomplete(inter, user_input, key="dj edit")

    @dj_remove.autocomplete("dj")
    async def dj_remove_autocomplete(
        self, inter: disnake.ApplicationCommandInteraction, user_input: str
    ) -> list[str]:
        return await self.dj_name_autocomplete(inter, user_input, key="dj remove")


class _ConfirmDelete(disnake.ui.View):
    """Delete / Keep buttons for /dj remove. Admin only, expires after two minutes."""

    def __init__(self, ctx: BotContext, service, dj_id: int, admin_id: int) -> None:
        super().__init__(timeout=120)
        self._ctx = ctx
        self._service = service
        self._dj_id = dj_id
        self._admin_id = admin_id

    async def interaction_check(self, inter: disnake.MessageInteraction) -> bool:
        if inter.author.id != self._admin_id:
            return False  # the answer is private: only its admin sees the buttons
        return await require_right(self._ctx, inter, "dj remove")

    @disnake.ui.button(label="Delete", style=disnake.ButtonStyle.danger)
    async def confirm(
        self, button: disnake.ui.Button, inter: disnake.MessageInteraction
    ) -> None:
        self.stop()
        if await refuse_in_maintenance(inter, self._ctx):
            return
        await inter.response.defer()
        try:
            result = await self._service.delete_dj(
                admin_name=inter.author.name, dj_id=self._dj_id
            )
            text = result.message
            if result.ok and result.dj_name:
                await record_for_user(
                    self._ctx, inter.author, "dj remove", f"removed DJ {result.dj_name}",
                    count=result.count or None,
                )
        except Exception:
            logger.exception("dj remove: delete failed")
            text = texts.GENERIC_ERROR
        await inter.edit_original_message(content=text, view=None)

    @disnake.ui.button(label="Keep", style=disnake.ButtonStyle.secondary)
    async def keep(self, button: disnake.ui.Button, inter: disnake.MessageInteraction) -> None:
        self.stop()
        await inter.response.edit_message(content="Nothing was deleted.", view=None)


class _ConfirmCancelEvent(disnake.ui.View):
    """Cancel event / Keep event buttons for /cancel event.

    Only the admin who ran the command; expires after two minutes without a change.
    """

    def __init__(
        self,
        ctx: BotContext,
        service,
        event_name: str,
        admin_id: int,
        inter: disnake.ApplicationCommandInteraction,
    ) -> None:
        super().__init__(timeout=120)
        self._ctx = ctx
        self._service = service
        self._event_name = event_name
        self._admin_id = admin_id
        self._inter = inter  # the command interaction, to edit the question on timeout

    async def interaction_check(self, inter: disnake.MessageInteraction) -> bool:
        if inter.author.id != self._admin_id:
            return False  # the answer is private: only its admin sees the buttons
        return await require_right(self._ctx, inter, "cancel event")

    async def on_timeout(self) -> None:
        try:
            await self._inter.edit_original_message(content=texts.EVENT_CANCEL_KEPT, view=None)
        except Exception:
            logger.debug("cancel event: could not edit the expired question", exc_info=True)

    @disnake.ui.button(label="Cancel event", style=disnake.ButtonStyle.danger)
    async def confirm(
        self, button: disnake.ui.Button, inter: disnake.MessageInteraction
    ) -> None:
        self.stop()
        if await refuse_in_maintenance(inter, self._ctx):
            return
        await inter.response.defer()
        try:
            result = await self._service.cancel_event(
                admin_name=inter.author.name, event_name=self._event_name
            )
            text = result.message
            if result.ok and result.event_id:
                await record_for_user(
                    self._ctx, inter.author, "cancel event",
                    f"cancelled event {result.event_id}", count=result.count or None,
                )
        except Exception:
            logger.exception("cancel event: the service raised")
            text = texts.GENERIC_ERROR
        await inter.edit_original_message(content=text, view=None)

    @disnake.ui.button(label="Keep event", style=disnake.ButtonStyle.secondary)
    async def keep(self, button: disnake.ui.Button, inter: disnake.MessageInteraction) -> None:
        self.stop()
        await inter.response.edit_message(content=texts.EVENT_CANCEL_KEPT, view=None)
