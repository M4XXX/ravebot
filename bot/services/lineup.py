"""Lineup service: posts a Lineup Update for the next event with open slots.

A new post per change; the bot's previous post for the same event is deleted once the new
one is sent, if nobody has written in the channel since. The last posted state is kept as a
snapshot in config (`lineup_post_snapshot`) so a poll cycle and a debounced refresh never
post the same state twice. An upcoming event that changed but gets no new post (it became
fully booked, so the next open event is posted) has its latest post edited instead, before
the new post is sent.

With "clean old messages" on (config `lineup_clean_old`), only the newest lineup post stays
in the DJ channel: a background task deletes all others, whoever wrote in between. Posts the
bot has no record of are found in the channel history, once per channel.
"""
import asyncio
import datetime
import json
import logging
from typing import TYPE_CHECKING, Any

import disnake

from bot.db import events as db_events
from bot.db.config import delete_value, get_value, set_value
from bot.db.dj_channel_posts import (
    LineupPost,
    add_post,
    forget_posts,
    list_posts,
    set_snapshot,
)
from bot.guild import home_guild_id
from bot.notion.models import FINISHED_STATUSES, EventInfo
from bot.services import activation
from bot.services.fully_booked import is_fully_booked
from bot.timezone import local_today
from bot.ui import texts
from bot.ui.embeds import LineupUpdateEmbed

if TYPE_CHECKING:
    from bot.log import AdminLogService

logger = logging.getLogger(__name__)

LINEUP_DEBOUNCE_SECONDS = 45
SNAPSHOT_KEY = "lineup_post_snapshot"
CLEAN_KEY = "lineup_clean_old"
# The channel whose history was searched for lineup posts without a record
SEARCHED_KEY = "lineup_clean_searched"
BOOK_BUTTON_ID = "lineup:book_slot"  # under every lineup post (LineupPostView)

_SENT = "sent"
_NO_CONFIG = "no_config"
_FAILED = "failed"


def _today() -> datetime.date:
    return local_today()


def future_events(events: list[EventInfo], today: datetime.date) -> list[EventInfo]:
    """Events dated today or later, not Done/Canceled, sorted by date and start."""
    eligible = [
        e for e in events if e.date >= today and e.status not in FINISHED_STATUSES
    ]
    return sorted(eligible, key=lambda e: (e.date, e.start))


def upcoming_event(events: list[EventInfo], today: datetime.date) -> EventInfo | None:
    """The earliest eligible event, or None."""
    eligible = future_events(events, today)
    return eligible[0] if eligible else None


def open_event(events: list[EventInfo], today: datetime.date) -> EventInfo | None:
    """The earliest eligible event that is not fully booked, or None."""
    return next((e for e in future_events(events, today) if not is_fully_booked(e)), None)


def event_snapshot(event: EventInfo | None) -> str:
    """Content snapshot of an event's schedule and bookings; status is excluded."""
    if event is None:
        return "none"
    return json.dumps(
        {
            "page_id": event.page_id,
            "event_id": event.event_id,
            "date": event.date.isoformat(),
            "start": event.start.strftime("%H:%M"),
            "slot_minutes": event.slot_minutes,
            "slot_count": event.slot_count,
            "genre": event.genre,
            "location": event.location,
            "notes": event.notes,
            "slots": [
                [number, slot.dj_page_id] for number, slot in sorted(event.resolved_slots().items())
            ],
        }
    )


async def clean_old_enabled(db: Any, guild_id: int) -> bool:
    """Whether only the newest lineup post is kept in the DJ channel (default: off)."""
    return await get_value(db, guild_id, CLEAN_KEY) == "true"


async def set_clean_old(db: Any, guild_id: int, on: bool) -> None:
    """Store the switch; switching it on searches the channel history again."""
    if on:
        await delete_value(db, guild_id, SEARCHED_KEY)
    await set_value(db, guild_id, CLEAN_KEY, "true" if on else "false")


def is_lineup_post(message: Any, bot_id: int) -> bool:
    """True for a lineup post of the bot: its own message with the Book a slot button."""
    return message.author.id == bot_id and any(
        getattr(button, "custom_id", None) == BOOK_BUTTON_ID
        for row in message.components
        for button in getattr(row, "children", ())
    )


class LineupService:
    """Posts a LineupUpdateEmbed to the DJ channel when the upcoming event changes."""

    def __init__(
        self,
        bot: Any,
        db: Any,
        log_service: "AdminLogService",
        view: disnake.ui.View | None = None,
    ) -> None:
        self.bot = bot
        self.db = db
        self.log_service = log_service
        self.view = view
        self._lock = asyncio.Lock()
        self._pending = False
        self._task: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._clean_task: asyncio.Task[None] | None = None
        self._clean_wanted = False

    def _get_guild_id(self) -> int | None:
        guild_id = home_guild_id(self.bot)
        if guild_id is None:
            logger.warning("LineupService: no server to work on, skipping")
        return guild_id

    def notify_changed(self) -> None:
        """Schedule one debounced refresh; calls while one is waiting are merged."""
        if self._pending:
            return
        self._pending = True
        task = asyncio.get_running_loop().create_task(self._debounced_refresh())
        self._task = task
        self._tasks.add(task)  # strong reference until done
        task.add_done_callback(self._tasks.discard)

    async def _debounced_refresh(self) -> None:
        try:
            guild_id = self._get_guild_id()
            if guild_id is None or not await activation.is_active(self.db, guild_id):
                return  # idle: nothing is scheduled or posted
            await asyncio.sleep(LINEUP_DEBOUNCE_SECONDS)
            # Cleared before the refresh so a change during it schedules another one
            self._pending = False
            await self.refresh()
        except Exception:
            logger.exception("LineupService: debounced refresh failed")
        finally:
            self._pending = False

    async def refresh(self, events: list[EventInfo] | None = None) -> bool:
        """Post the next event with open slots if it differs from the last posted snapshot.

        Before that, the latest posts of the other upcoming events are brought up to date."""
        async with self._lock:
            guild_id = self._get_guild_id()
            if guild_id is None or not await activation.is_active(self.db, guild_id):
                return False
            loaded = events if events is not None else await db_events.list_events(self.db)
            upcoming = open_event(loaded, _today())
            snapshot = event_snapshot(upcoming)
            stored = await get_value(self.db, guild_id, SNAPSHOT_KEY)
            posting = upcoming if snapshot != stored else None
            await self._update_posts(guild_id, loaded, posting)
            if snapshot == stored:
                return False
            if upcoming is None:
                await set_value(self.db, guild_id, SNAPSHOT_KEY, snapshot)
                return False
            outcome = await self._send(guild_id, upcoming)
            if outcome == _SENT:
                await set_value(self.db, guild_id, SNAPSHOT_KEY, snapshot)
                return True
            if outcome == _NO_CONFIG:
                # Store anyway so the admin error is not repeated on every poll
                await set_value(self.db, guild_id, SNAPSHOT_KEY, snapshot)
            return False

    async def post_event(self, event: EventInfo) -> bool:
        """Post one event; store its snapshot if it is the next event with open slots."""
        async with self._lock:
            guild_id = self._get_guild_id()
            if guild_id is None or not await activation.is_active(self.db, guild_id):
                return False
            if await self._send(guild_id, event, report_error=False) != _SENT:
                return False
            try:
                current = open_event(await db_events.list_events(self.db), _today())
            except Exception:
                logger.warning("LineupService.post_event: could not load events", exc_info=True)
                return True
            if current is not None and current.page_id == event.page_id:
                await set_value(self.db, guild_id, SNAPSHOT_KEY, event_snapshot(event))
            return True

    async def _channel(self, guild_id: int) -> Any:
        """The DJ channel, or None when it is not set or not found."""
        channel_id = await get_value(self.db, guild_id, "dj_channel")
        return None if channel_id is None else self.bot.get_channel(int(channel_id))

    async def _posts(self, channel: Any) -> list[LineupPost]:
        """The recorded lineup posts of the channel, newest first; [] when unreadable."""
        try:
            return await list_posts(self.db, channel.id)
        except Exception:
            logger.warning("LineupService: reading the lineup posts failed", exc_info=True)
            return []

    async def _update_posts(
        self, guild_id: int, events: list[EventInfo], posting: EventInfo | None
    ) -> None:
        """Edit the latest post of every upcoming event that shows an old state, except
        `posting`, which gets a new post. Never raises; a failed edit is retried on the
        next refresh."""
        channel = await self._channel(guild_id)
        if channel is None:
            return
        latest: dict[str, LineupPost] = {}
        for post in await self._posts(channel):
            latest.setdefault(post.event_id, post)
        for event in future_events(events, _today()):
            shown = latest.get(event.page_id)
            snapshot = event_snapshot(event)
            if shown is None or shown.snapshot == snapshot:
                continue
            if posting is not None and posting.page_id == event.page_id:
                continue
            try:
                # The button under the post stays: only the embed is replaced
                message = channel.get_partial_message(shown.message_id)
                await message.edit(embed=LineupUpdateEmbed(event))
                await set_snapshot(self.db, shown.message_id, snapshot)
            except disnake.NotFound:
                await self._forget([shown.message_id])
            except Exception:
                logger.warning("LineupService: updating the lineup post of %s failed",
                               event.page_id, exc_info=True)

    async def _forget(self, message_ids: list[int]) -> None:
        try:
            await forget_posts(self.db, message_ids)
        except Exception:
            logger.warning("LineupService: dropping lineup post records failed", exc_info=True)

    async def _send(self, guild_id: int, event: EventInfo, report_error: bool = True) -> str:
        dj_channel_id = await get_value(self.db, guild_id, "dj_channel")
        if dj_channel_id is None:
            logger.warning("LineupService: dj_channel not configured, cannot post lineup")
            if report_error and self.log_service is not None:
                await self.log_service.log_attention(
                    texts.LOG_FAILED_TITLE,
                    "The lineup could not be posted because no DJ channel is set.",
                    texts.DJ_CHANNEL_TODO,
                )
            return _NO_CONFIG
        channel = self.bot.get_channel(int(dj_channel_id))
        if channel is None:
            logger.warning("LineupService: channel %s not found", dj_channel_id)
            return _FAILED
        posts = await self._posts(channel)
        record = posts[0] if posts else None
        # Read before sending: last_message_id moves to the new post once it is sent
        replace_old = (
            record is not None
            and record.event_id == event.page_id
            and getattr(channel, "last_message_id", None) == record.message_id
        )
        kwargs: dict[str, Any] = {"embed": LineupUpdateEmbed(event)}
        if self.view is not None:
            kwargs["view"] = self.view
        try:
            sent = await channel.send(**kwargs)
        except disnake.HTTPException as exc:
            logger.warning("LineupService: sending the lineup post failed: %s", exc)
            return _FAILED
        try:
            await add_post(self.db, channel.id, event.page_id, sent.id, event_snapshot(event))
        except Exception:
            logger.warning("LineupService: storing the last lineup post failed", exc_info=True)
            return _SENT
        if await self._cleaning(guild_id):
            self.schedule_clean()
        elif replace_old and record is not None:
            await self._delete(channel, record.message_id)
        return _SENT

    async def _delete(self, channel: Any, message_id: int) -> bool:
        """Delete one lineup post and its record; True once the message is gone."""
        try:
            await channel.get_partial_message(message_id).delete()
        except disnake.NotFound:
            logger.debug("LineupService: the old lineup post was already gone")
        except Exception:
            logger.warning("LineupService: deleting the old lineup post failed", exc_info=True)
            return False
        await self._forget([message_id])
        return True

    # --- clean old messages ---------------------------------------------------------

    async def _cleaning(self, guild_id: int) -> bool:
        try:
            return await clean_old_enabled(self.db, guild_id)
        except Exception:
            logger.warning("LineupService: reading the clean switch failed", exc_info=True)
            return False

    def schedule_clean(self) -> None:
        """Delete all lineup posts but the newest in the background. Deleting many messages
        takes minutes (Discord limits it), so new posts never wait for it; a call during a
        run starts another one after it."""
        self._clean_wanted = True
        if self._clean_task is None or self._clean_task.done():
            self._clean_task = asyncio.get_running_loop().create_task(self._clean_runs())

    async def _clean_runs(self) -> None:
        while self._clean_wanted:
            self._clean_wanted = False
            try:
                await self._clean()
            except Exception:
                logger.exception("LineupService: cleaning old lineup posts failed")

    async def _clean(self) -> None:
        guild_id = self._get_guild_id()
        if guild_id is None or not await activation.is_active(self.db, guild_id):
            return
        channel = await self._channel(guild_id)
        if channel is None:
            return
        recorded = [p.message_id for p in await list_posts(self.db, channel.id)]
        # One record or none: nothing recorded before the newest post (new or rebuilt database)
        search = (
            len(recorded) <= 1
            or await get_value(self.db, guild_id, SEARCHED_KEY) != str(channel.id)
        )
        found = await self._search(channel) if search else None
        if found is not None:
            # What the history lacks was deleted by hand: the newest one still there stays
            gone = [m for m in recorded if m not in found and m < max(found, default=0)]
            if gone:
                await self._forget(gone)
        complete = True
        for message_id in sorted(recorded if found is None else found)[:-1]:
            if not await self._cleaning(guild_id):
                return  # switched off meanwhile
            complete = await self._delete(channel, message_id) and complete
        if found is not None and complete:
            await set_value(self.db, guild_id, SEARCHED_KEY, str(channel.id))

    async def _search(self, channel: Any) -> set[int] | None:
        """The ids of all lineup posts in the channel history, or None when it cannot be
        read (the bot needs Read Message History); only recorded posts are deleted then."""
        try:
            return {
                message.id
                async for message in channel.history(limit=None)
                if is_lineup_post(message, self.bot.user.id)
            }
        except Exception as exc:
            logger.warning("LineupService: the DJ channel history cannot be read: %s", exc)
            return None

