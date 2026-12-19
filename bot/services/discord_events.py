"""Discord scheduled events: field building and the service that keeps them current.

One `tick` is a pipeline: gates (server active, setting on, no maintenance, permission),
then the reads (rows, events), then two passes. Creation: a fully booked upcoming event
without a row is claimed, created on Discord and recorded. Ticks are serialised by a
lock, so a row still `claimed` when a tick starts is stale: it is deleted and creation
retried. Before creating, the gateway cache is searched for exactly one live Discord
event of the bot with the same name and start that no row references: an earlier attempt
that reached Discord (a crash, an ambiguous failure, a restore) is adopted, not
duplicated, and edited once with the wanted cover. A failed Discord call deletes the claim
so a later tick retries. Follow-up: each `created` row is edited when its digest changed
(no start time once Discord runs the event, nothing after the end), or deleted with its
Discord event once the bot event is canceled or gone. Before any edit or delete the
Discord event is fetched: one that is missing, over or not created by the bot marks the
row `gone`, and a `gone` row is never touched again. The cover follows the poster approval
like the announcement picture; a cover Discord refuses is left out (once per version).
A shown cover is drawn again when its title or the cover font changed (the setting or,
without one, the title font of the poster template).
Nothing here raises into the caller.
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
from bot.poster.fonts import DEFAULT_FONT
from bot.poster.rules import picture_for_edit, picture_for_new
from bot.services import activation, poster_settings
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


@dataclass(frozen=True)
class _Created:
    """A Discord event created by this process whose row could not be saved yet."""

    discord_event_id: int
    fields: EventFields
    poster_id: int | None
    cover_font: str | None
    cover_title: str | None


def build_fields(event: EventInfo, template: str, now: datetime.datetime) -> EventFields:
    """The Discord event fields for `event`, each within Discord's limits (UTF-16 units)."""
    return EventFields(
        name=fit_text(texts.event_name(event), NAME_LIMIT),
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
    """Creates, updates and deletes Discord scheduled events for bot events."""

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
        self._poster_logged: set[tuple[Any, ...]] = set()
        self._posters_on: bool | None = False  # read once per tick; None: unreadable
        self._cover_font: str | None = None  # read once per tick; None: unreadable
        # Events created on Discord in this process whose row could not be saved yet,
        # by event id. Never recreated; set_created is retried each tick.
        self._unrecorded: dict[str, _Created] = {}
        # (event id, poster version) whose cover Discord refused: treated as no cover
        self._refused_covers: set[tuple[str, int]] = set()
        # Event ids of adopted Discord events whose cover is not known yet: the next
        # edit always sends the wanted cover (or None)
        self._cover_unknown: set[str] = set()

    async def tick(self, now: datetime.datetime | None = None) -> None:
        """Create, update and delete Discord events; never raises."""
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
        self._posters_on = await self._load_posters_on(guild.id)
        self._cover_font = await self._load_cover_font(settings.cover_font)
        rows = await self._read_rows()
        all_events = await db_events.list_events(self.db, include_past=True)
        known = {e.page_id: e for e in all_events}
        events = await db_events.list_events(self.db)
        referenced = {r.discord_event_id for r in rows.values() if r.discord_event_id}
        referenced |= {c.discord_event_id for c in self._unrecorded.values()}
        for event in events:
            if event.page_id in rows or event.page_id in self._unrecorded:
                continue
            try:
                await self._create(guild, settings.template, event, now, referenced)
            except Exception:
                logger.exception("DiscordEventService: event %s failed", event.page_id)
        for event_id in list(self._unrecorded):
            try:
                await self._follow_unrecorded(guild, event_id, known.get(event_id), now)
            except Exception:
                logger.exception("DiscordEventService: event %s failed", event_id)
        for row in rows.values():
            if row.state != db_discord_events.CREATED or row.event_id in self._unrecorded:
                continue  # `gone` rows are never touched again
            try:
                await self._follow(guild, settings.template, row, known.get(row.event_id), now)
            except Exception:
                logger.exception("DiscordEventService: event %s failed", row.event_id)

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

    # --- creation -----------------------------------------------------------------

    async def _create(
        self,
        guild: Any,
        template: str,
        event: EventInfo,
        now: datetime.datetime,
        referenced: set[int],
    ) -> None:
        """Create the Discord event (or adopt an earlier one); `referenced` holds the
        Discord event ids that rows already link to and grows with each new link."""
        if event.status == STATUS_CANCELED or event.status in FINISHED_STATUSES:
            return
        if not is_fully_booked(event):
            return
        fields = build_fields(event, template, now)
        if fields.start <= now:
            return
        if not await db_discord_events.claim(self.db, event.page_id):
            return
        adoptable = self._adoptable(guild, fields, referenced)
        if adoptable is not None:
            referenced.add(adoptable.id)
            await self._adopt(guild, template, event, adoptable, fields, now)
            return
        poster_id, image = await self._cover_choice(event, None)
        try:
            try:
                discord_event = await self._create_event(guild, fields, image)
            except disnake.HTTPException as exc:
                if image is None or exc.status != 400:
                    raise
                logger.warning("DiscordEventService: cover refused for %s, created without",
                               event.page_id, exc_info=True)
                discord_event = await self._create_event(guild, fields, None)
                assert poster_id is not None
                await self._cover_refused(event, poster_id)
                poster_id = None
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
        referenced.add(discord_event.id)
        await self._record(event, _Created(
            discord_event.id, fields, poster_id,
            None if poster_id is None else self._cover_font,
            None if poster_id is None else texts.event_name(event),
        ))

    @staticmethod
    async def _create_event(guild: Any, fields: EventFields, image: bytes | None) -> Any:
        cover: dict[str, Any] = {} if image is None else {"image": image}
        return await guild.create_scheduled_event(
            name=fields.name,
            scheduled_start_time=fields.start,
            scheduled_end_time=fields.end,
            entity_type=disnake.GuildScheduledEventEntityType.external,
            entity_metadata=disnake.GuildScheduledEventMetadata(location=fields.location),
            privacy_level=disnake.GuildScheduledEventPrivacyLevel.guild_only,
            description=fields.description,
            **cover,
        )

    def _adoptable(self, guild: Any, fields: EventFields, referenced: set[int]) -> Any:
        """The one live Discord event of the bot in the gateway cache (no API call) with
        this name and start that no row links to, else None (also when several match)."""
        live = (
            disnake.GuildScheduledEventStatus.scheduled,
            disnake.GuildScheduledEventStatus.active,
        )
        matches = [
            e for e in guild.scheduled_events
            if e.creator_id == self.bot.user.id
            and e.status in live
            and e.name == fields.name
            and e.scheduled_start_time == fields.start
            and e.id not in referenced
        ]
        return matches[0] if len(matches) == 1 else None

    async def _adopt(
        self,
        guild: Any,
        template: str,
        event: EventInfo,
        discord_event: Any,
        fields: EventFields,
        now: datetime.datetime,
    ) -> None:
        """Link an earlier attempt's Discord event instead of creating a duplicate, then
        edit it once with the wanted cover (its cover is unknown)."""
        logger.info("DiscordEventService: adopting Discord event %s for %s",
                    discord_event.id, event.page_id)
        self._cover_unknown.add(event.page_id)
        await self._record(event, _Created(discord_event.id, fields, None, None, None))
        if event.page_id in self._unrecorded:
            return  # the edit waits until the row is saved
        row = db_discord_events.DiscordEventRow(
            event.page_id, discord_event.id, db_discord_events.CREATED,
            fields_digest(fields, None), None,
        )
        await self._update(guild, template, event, row, now)

    async def _record(self, event: EventInfo, created: _Created) -> None:
        """Save the created Discord event; on failure remember it so it is never recreated.

        The digest is that of the fields and cover sent at creation, so a change since
        then is still edited once the row is saved."""
        try:
            await db_discord_events.set_created(
                self.db,
                event.page_id,
                created.discord_event_id,
                fields_digest(created.fields, created.poster_id),
                created.poster_id,
                created.cover_font,
                created.cover_title,
            )
        except Exception:
            # The Discord event exists but is not recorded: retried on every tick.
            self._unrecorded[event.page_id] = created
            logger.exception(
                "DiscordEventService: Discord event %s for %s was created but not recorded",
                created.discord_event_id, event.page_id,
            )
            await self._report(
                ("record", event.page_id),
                texts.discord_event_not_recorded(event.event_id),
                texts.DISCORD_EVENT_RECORD_TODO,
            )
        else:
            self._unrecorded.pop(event.page_id, None)

    # --- follow-up: update and delete ---------------------------------------------

    async def _follow_unrecorded(
        self, guild: Any, event_id: str, event: EventInfo | None, now: datetime.datetime
    ) -> None:
        """Delete it when the bot event is canceled or gone, else retry saving its row.
        Edits wait until the row is saved."""
        created = self._unrecorded[event_id]
        if event is not None and (event.status != STATUS_CANCELED or _ended(event, now)):
            await self._record(event, created)
            return
        name = event_id if event is None else event.event_id
        if await self._delete(guild, event_id, name, created.discord_event_id):
            self._unrecorded.pop(event_id, None)

    async def _follow(
        self,
        guild: Any,
        template: str,
        row: db_discord_events.DiscordEventRow,
        event: EventInfo | None,
        now: datetime.datetime,
    ) -> None:
        if row.discord_event_id is None or _ended(event, now):
            return  # after the end the bot no longer touches the Discord event
        if event is None or event.status == STATUS_CANCELED:
            name = row.event_id if event is None else event.event_id
            await self._delete(guild, row.event_id, name, row.discord_event_id)
            return
        await self._update(guild, template, event, row, now)

    async def _update(
        self,
        guild: Any,
        template: str,
        event: EventInfo,
        row: db_discord_events.DiscordEventRow,
        now: datetime.datetime,
    ) -> None:
        """Edit the Discord event when its fields or cover changed."""
        assert row.discord_event_id is not None
        fields = build_fields(event, template, now)
        wanted, image = await self._cover_choice(event, row)
        new_digest = fields_digest(fields, wanted)
        cover_unknown = row.event_id in self._cover_unknown
        redraw = image is not None and wanted == row.poster_id  # the font or name changed
        if new_digest == row.digest and not cover_unknown and not redraw:
            return
        # Kept when the shown cover is not touched
        font, title = (
            (self._cover_font, texts.event_name(event)) if image is not None
            else (row.cover_font, row.cover_title) if wanted else (None, None)
        )
        refused: int | None = None
        try:
            discord_event = await self._own_event(guild, row.event_id, row.discord_event_id)
            if discord_event is None:
                return
            changes: dict[str, Any] = {
                "name": fields.name,
                "scheduled_end_time": fields.end,
                "entity_metadata": disnake.GuildScheduledEventMetadata(
                    location=fields.location
                ),
                "description": fields.description,
            }
            # Discord refuses a new start once it runs the event
            if (
                discord_event.status == disnake.GuildScheduledEventStatus.scheduled
                and fields.start > now
            ):
                changes["scheduled_start_time"] = fields.start
            if cover_unknown or redraw or wanted != row.poster_id:
                changes["image"] = image  # None removes the cover
            try:
                await discord_event.edit(**changes)
            except disnake.HTTPException as exc:
                if image is None or exc.status != 400:
                    raise
                logger.warning("DiscordEventService: cover refused for %s, edited without",
                               row.event_id, exc_info=True)
                if cover_unknown or row.poster_id is not None:
                    changes["image"] = None  # the old cover goes too
                else:
                    del changes["image"]
                await discord_event.edit(**changes)
                refused, wanted, font, title = wanted, None, None, None
                new_digest = fields_digest(fields, None)
        except disnake.NotFound:
            await self._mark_gone(row.event_id, row.discord_event_id)
            return
        except Exception as exc:
            logger.warning("DiscordEventService: edit failed for %s", row.event_id,
                           exc_info=True)
            await self._report(
                ("update", type(exc).__name__),
                texts.discord_event_update_failed(event.event_id, exc),
                texts.DISCORD_EVENT_UPDATE_TODO,
            )
            return
        await db_discord_events.set_edited(
            self.db, row.event_id, new_digest, wanted, font, title
        )
        self._cover_unknown.discard(row.event_id)
        if refused is not None:
            await self._cover_refused(event, refused)

    async def _delete(self, guild: Any, event_id: str, name: str, discord_event_id: int) -> bool:
        """Delete the Discord event and the row. True when done (also when the Discord
        event was missing already or is not the bot's, which only marks the row gone)."""
        try:
            try:
                discord_event = await self._own_event(guild, event_id, discord_event_id)
            except disnake.NotFound:
                discord_event = None  # deleted already: nothing left to do on Discord
            else:
                if discord_event is None:
                    return True  # not the bot's: marked gone, never deleted
            if discord_event is not None:
                try:
                    await discord_event.delete()
                except disnake.NotFound:
                    pass
        except Exception as exc:
            logger.warning("DiscordEventService: delete failed for %s", event_id, exc_info=True)
            await self._report(
                ("delete", type(exc).__name__),
                texts.discord_event_delete_failed(name, exc),
                texts.DISCORD_EVENT_UPDATE_TODO,
            )
            return False
        await db_discord_events.delete_row(self.db, event_id)
        return True

    async def _own_event(self, guild: Any, event_id: str, discord_event_id: int) -> Any:
        """The Discord event if the bot created it and it is still live, else None (the
        row is then marked gone). NotFound and other errors are raised."""
        discord_event = await guild.fetch_scheduled_event(discord_event_id)
        if discord_event.creator_id != self.bot.user.id or discord_event.status in (
            disnake.GuildScheduledEventStatus.canceled,
            disnake.GuildScheduledEventStatus.completed,
        ):
            await self._mark_gone(event_id, discord_event_id)
            return None
        return discord_event

    async def _mark_gone(self, event_id: str, discord_event_id: int) -> None:
        logger.info(
            "DiscordEventService: Discord event %s for %s is gone or not the bot's; "
            "left alone from now on", discord_event_id, event_id,
        )
        await db_discord_events.set_state(self.db, event_id, db_discord_events.GONE)
        self._unrecorded.pop(event_id, None)
        self._cover_unknown.discard(event_id)

    async def _cover_refused(self, event: EventInfo, poster_id: int) -> None:
        """Discord refused this cover: the version counts as having none from now on."""
        self._refused_covers.add((event.page_id, poster_id))
        await self._report(
            ("cover", event.page_id, poster_id),
            texts.discord_event_cover_refused(event.event_id),
            texts.DISCORD_EVENT_COVER_TODO,
        )

    # --- cover ----------------------------------------------------------------------

    async def _load_posters_on(self, guild_id: int) -> bool | None:
        """Whether posters are on; None when the settings cannot be read."""
        if self.posters is None:
            return False
        try:
            settings = await poster_settings.load(self.db, guild_id, False)
        except Exception:
            self._poster_problem(("settings",), "loading the poster settings")
            return None
        self._poster_logged.discard(("settings",))
        return settings.enabled

    async def _load_cover_font(self, chosen: str) -> str | None:
        """The font covers are drawn with now; None when it cannot be read."""
        if self.posters is None or not self._posters_on:
            return None
        try:
            font = await self.posters.cover_font(chosen)
        except Exception:
            self._poster_problem(("font",), "loading the cover font")
            return None
        self._poster_logged.discard(("font",))
        return font

    async def _cover_choice(
        self, event: EventInfo, row: db_discord_events.DiscordEventRow | None
    ) -> tuple[int | None, bytes | None]:
        """(version, image): the poster version the Discord event should carry now, and
        its cover when that is a version it does not carry yet, or carries in another font
        or with another title (else None).

        Like the announcement picture: a version is added only while approved, fresh and
        its review open, and asked again right before. Unlike there, a shown version is
        kept only while it is the newest: a new version removes the cover until it is
        approved. Poster feature off: no cover (a shown one is removed). A poster error,
        unreadable poster settings or font included, changes nothing."""
        shown_id = None if row is None else row.poster_id
        if self.posters is None or self._posters_on is None:
            return shown_id, None
        if not self._posters_on:
            return None, None
        try:
            latest = await self.posters.state_for(event)
        except Exception:
            self._poster_problem(("state", event.page_id), f"poster state of {event.page_id}")
            return shown_id, None
        self._poster_logged.discard(("state", event.page_id))
        # The shown version counts only while it is the newest one
        shown = latest if latest is not None and latest.id == shown_id else None
        wanted = picture_for_edit(latest, shown)
        if wanted is None:
            return None, None
        font = self._cover_font
        if font is None:
            return shown_id, None  # unreadable: only a cover that must go is changed
        if row is not None and wanted == shown_id:
            same_font = (row.cover_font or DEFAULT_FONT) == font
            if same_font and row.cover_title == texts.event_name(event):
                return wanted, None
            # No new picture now (the poster is out of date, an error): keep the old one
            return wanted, await self._checked_cover(event, wanted, font)
        image = await self._checked_cover(event, wanted, font)
        return (None, None) if image is None else (wanted, image)

    async def _checked_cover(
        self, event: EventInfo, poster_id: int, font: str
    ) -> bytes | None:
        """The cover of a version that may be attached now: its state is asked again
        right before, and it must still be the event's newest version. A version whose
        cover Discord refused has none."""
        assert self.posters is not None
        if (event.page_id, poster_id) in self._refused_covers:
            return None
        try:
            state = await self.posters.state_for(event, poster_id)
            if picture_for_new(state) != poster_id:
                return None
            latest = await self.posters.state_for(event)
            if latest is None or latest.id != poster_id:
                return None
            image = await self.posters.cover_for(poster_id, event, font)
        except Exception:
            self._poster_problem(("cover", poster_id), f"cover {poster_id} for {event.page_id}")
            return None
        self._poster_logged.discard(("cover", poster_id))
        return image

    def _poster_problem(self, key: tuple[Any, ...], what: str) -> None:
        """Log a poster failure once per cause; the Discord event goes on without it."""
        if key in self._poster_logged:
            return
        self._poster_logged.add(key)
        logger.warning("DiscordEventService: %s failed, cover skipped", what, exc_info=True)

    # --- reports --------------------------------------------------------------------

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


def _ended(event: EventInfo | None, now: datetime.datetime) -> bool:
    """True once a known event is over (an unknown one has no end to tell)."""
    return event is not None and now >= event_end(event)
