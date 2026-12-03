"""Discord scheduled events: field building and the service that creates them.

One `tick` is a pipeline: gates (server active, setting on, no maintenance, permission),
then the reads (rows, upcoming events), then per-event steps. Today the only step is
creation: a fully booked upcoming event without a row is claimed, created on Discord and
recorded. Ticks are serialised by a lock, so a row still `claimed` when a tick starts is
stale: it is deleted and creation retried. A failed Discord call deletes the claim so a
later tick retries. Nothing here raises into the caller.
"""
import asyncio
import datetime
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import disnake

from bot.db import discord_events as db_discord_events
from bot.db import events as db_events
from bot.guild import home_guild
from bot.notion.models import FINISHED_STATUSES, STATUS_CANCELED, EventInfo
from bot.services import activation
from bot.services import discord_event_settings as settings_store
from bot.services.announcement_template import (
    DISCORD_EVENT,
    event_end,
    fit_description,
    fit_text,
    render,
)
from bot.services.announcements import digest
from bot.services.fully_booked import is_fully_booked
from bot.ui import texts

if TYPE_CHECKING:
    from bot.log import AdminLogService
    from bot.services.posters import PosterService

logger = logging.getLogger(__name__)

NAME_LIMIT = 100
LOCATION_LIMIT = 100
NO_LOCATION = "To be announced"


@dataclass(frozen=True)
class EventFields:
    name: str
    start: datetime.datetime
    end: datetime.datetime
    location: str
    description: str


def build_fields(event: EventInfo, template: str, now: datetime.datetime) -> EventFields:
    """The Discord event fields for `event`, each within Discord's limits (UTF-16 units)."""
    return EventFields(
        name=fit_text(event.event_id, NAME_LIMIT),
        start=event.slot_start(0),
        end=event_end(event),
        location=fit_text(event.location or NO_LOCATION, LOCATION_LIMIT),
        description=fit_description(render(template, event, DISCORD_EVENT, now)),
    )


def fields_digest(fields: EventFields, poster_id: int | None) -> str:
    """A stable hash of everything that is pushed to Discord, to skip no-op edits."""
    parts = [
        fields.name,
        fields.start.isoformat(),
        fields.end.isoformat(),
        fields.location,
        fields.description,
        "" if poster_id is None else str(poster_id),
    ]
    return digest("\x1f".join(parts))


class DiscordEventService:
    """Creates Discord scheduled events for fully booked upcoming events."""

    def __init__(
        self,
        bot: Any,
        db: Any,
        log_service: "AdminLogService | None",
        posters: "PosterService | None" = None,
        ctx: Any = None,
    ) -> None:
        self.bot = bot
        self.db = db
        self.log_service = log_service
        self.posters = posters
        self.ctx = ctx
        self._lock = asyncio.Lock()
        self._reported: set[tuple[Any, ...]] = set()
        # Events created on Discord in this process whose row could not be saved yet:
        # {event id: Discord event id}. Never recreated; set_created is retried each tick.
        self._unrecorded: dict[str, int] = {}

    async def tick(self, now: datetime.datetime | None = None) -> None:
        """Create due Discord events; never raises."""
        try:
            async with self._lock:
                await self._tick(now or datetime.datetime.now(datetime.UTC))
        except Exception:
            logger.exception("DiscordEventService: tick failed")

    async def _tick(self, now: datetime.datetime) -> None:
        guild = home_guild(self.bot)
        if guild is None or not await activation.is_active(self.db, guild.id):
            return
        settings = await settings_store.load(self.db, guild.id)
        if not settings.enabled:
            return
        if getattr(self.ctx, "maintenance", False):
            return
        if not settings_store.can_manage_events(guild):
            await self._report(
                ("permission",), texts.DISCORD_EVENT_PERMISSION_WHAT,
                texts.DISCORD_EVENT_PERMISSION_TODO,
            )
            return
        self._reported.discard(("permission",))  # losing it again logs again
        rows = await self._read_rows()
        events = await db_events.list_events(self.db)
        for event in events:
            await self._tick_event(guild, settings.template, event, rows, now)
        present = {e.page_id for e in events}
        for event_id in [i for i in self._unrecorded if i not in present]:
            del self._unrecorded[event_id]  # the bot event is gone: nothing to record

    async def _read_rows(self) -> dict[str, db_discord_events.DiscordEventRow]:
        """Rows by event id; a leftover claim is stale (ticks are serialised): dropped."""
        rows: dict[str, db_discord_events.DiscordEventRow] = {}
        for row in await db_discord_events.list_rows(self.db):
            if row.state == db_discord_events.CLAIMED and row.event_id in self._unrecorded:
                rows[row.event_id] = row  # created on Discord by this process: not stale
            elif row.state == db_discord_events.CLAIMED:
                await db_discord_events.delete_row(self.db, row.event_id)
            else:
                rows[row.event_id] = row
        return rows

    async def _tick_event(
        self,
        guild: Any,
        template: str,
        event: EventInfo,
        rows: dict[str, db_discord_events.DiscordEventRow],
        now: datetime.datetime,
    ) -> None:
        try:
            if event.page_id in self._unrecorded:
                fields = build_fields(event, template, now)
                await self._record(event, self._unrecorded[event.page_id], fields)
            elif event.page_id not in rows:
                await self._create(guild, template, event, now)
        except Exception:
            logger.exception("DiscordEventService: event %s failed", event.page_id)

    # --- creation -----------------------------------------------------------------

    async def _create(
        self, guild: Any, template: str, event: EventInfo, now: datetime.datetime
    ) -> None:
        if event.status == STATUS_CANCELED or event.status in FINISHED_STATUSES:
            return
        if not is_fully_booked(event):
            return
        fields = build_fields(event, template, now)
        if fields.start <= now:
            return
        if not await db_discord_events.claim(self.db, event.page_id):
            return
        try:
            discord_event = await guild.create_scheduled_event(
                name=fields.name,
                scheduled_start_time=fields.start,
                scheduled_end_time=fields.end,
                entity_type=disnake.GuildScheduledEventEntityType.external,
                entity_metadata=disnake.GuildScheduledEventMetadata(location=fields.location),
                privacy_level=disnake.GuildScheduledEventPrivacyLevel.guild_only,
                description=fields.description,
            )
        except Exception as exc:
            logger.warning("DiscordEventService: create failed for %s", event.page_id,
                           exc_info=True)
            try:
                await db_discord_events.delete_row(self.db, event.page_id)
            except Exception:
                logger.exception("DiscordEventService: could not release the claim")
            await self._report(
                ("create", type(exc).__name__), texts.discord_event_create_failed(exc),
                texts.DISCORD_EVENT_CREATE_TODO,
            )
            return
        await self._record(event, discord_event.id, fields)

    async def _record(self, event: EventInfo, discord_event_id: int, fields: EventFields) -> None:
        """Save the created Discord event; on failure remember it so it is never recreated."""
        try:
            await db_discord_events.set_created(
                self.db, event.page_id, discord_event_id, fields_digest(fields, None), None
            )
        except Exception:
            # The Discord event exists but is not recorded: retried on every tick.
            self._unrecorded[event.page_id] = discord_event_id
            logger.exception(
                "DiscordEventService: Discord event %s for %s was created but not recorded",
                discord_event_id, event.page_id,
            )
            await self._report(
                ("record", event.page_id),
                texts.discord_event_not_recorded(event.event_id),
                texts.DISCORD_EVENT_RECORD_TODO,
            )
        else:
            self._unrecorded.pop(event.page_id, None)

    async def _report(self, key: tuple[Any, ...], what: str, todo: str) -> None:
        """One admin log entry per cause per process."""
        if key in self._reported:
            return
        self._reported.add(key)
        logger.warning("DiscordEventService: %s", what)
        if self.log_service is None:
            return
        try:
            await self.log_service.log_attention(texts.LOG_FAILED_TITLE, what, todo)
        except Exception:
            logger.exception("DiscordEventService: admin log entry failed")
