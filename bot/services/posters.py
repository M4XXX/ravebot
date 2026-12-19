"""Event posters: one poster per fully booked event, reviewed in the DJ management channel.

`reconcile` compares the content digest of every upcoming fully booked event with
its newest stored poster version. No version: a background is taken and the first
version rendered. Digest changed: a new version is rendered with the stored copy
of the same background and starts without votes. Both wait until the content has
stayed the same for POSTER_SETTLE_SECONDS (quick successive changes give one
version); New background renders at once. Every open version without a
review message (new, deleted by hand, bot restarted before posting) gets one in
the configured management channel.

Closing: a superseded version loses its buttons and says it is outdated, unless a
posted announcement still shows it (it keeps Accept and Block so it can still be
blocked). Reviews of canceled, done or past events are closed. Images of events
older than PURGE_AFTER_DAYS are removed.

reconcile and new_background run under one lock: creating a version is not safe
for concurrent calls. vote runs without it (it creates no version), so a block
never waits behind a long pass. Rendering runs in a thread, one at a time. A
poster failure is logged and never raises into the caller.
"""
import asyncio
import datetime
import hashlib
import io
import logging
import time
from dataclasses import dataclass, replace
from typing import Any

import disnake

from bot.db import announcements as db_ann
from bot.db import config as db_config
from bot.db import djs as db_djs
from bot.db import events as db_events
from bot.db import posters as db_posters
from bot.db.posters import Poster
from bot.guild import home_guild
from bot.notion.models import FINISHED_STATUSES, EventInfo
from bot.poster.cover import render_cover, title_font
from bot.poster.data import (
    ASSET_KEYS,
    PosterData,
    build_poster_data,
    image_key,
    input_digest,
)
from bot.poster.fonts import DEFAULT_FONT, FontLibrary
from bot.poster.render import render
from bot.poster.rules import PosterState, is_approved
from bot.poster.template import Template, TemplateError, default_template, from_json
from bot.services import activation, poster_settings
from bot.services.announcement_template import event_end
from bot.services.fully_booked import is_fully_booked
from bot.services.history import Reply
from bot.services.management_lineup import MANAGEMENT_CHANNEL_KEY
from bot.services.poster_backgrounds import BackgroundService
from bot.services.poster_settings import PosterSettings
from bot.timezone import get_timezone, local_today
from bot.ui import texts

logger = logging.getLogger(__name__)

POSTER_DEBOUNCE_SECONDS = 10
# A changed poster content is rendered once it stayed the same this long, so quick
# successive changes (a lineup being filled, a typo fixed) give one new version.
POSTER_SETTLE_SECONDS = 30
PURGE_AFTER_DAYS = 7
# Reviews of events older than this are not looked at again (votes there are refused).
CLOSE_WINDOW_DAYS = 30
VOTES = ("accept", "block")
# Accept, Block and New background all need this right when pressed (see BUTTON_RIGHTS)
REVIEW_RIGHT = "button:poster-review"
POSTED = "posted"
CLAIMED = "claimed"
ENDED = "ended"  # a final announcement: never edited again, but its picture is public
FILENAME = "poster.jpg"

_MISSING = "missing"
_FORBIDDEN = "forbidden"
_PRESENT = "present"
_GONE = "gone"
_UNKNOWN = "unknown"
# Result of _edit_review
_EDIT_OK = "ok"
_EDIT_RETRY = "retry"
_EDIT_FORBIDDEN = "forbidden"

# Rendering needs a lot of memory: one poster at a time in the whole process.
_RENDER_LIMIT = asyncio.Semaphore(1)


def _today() -> datetime.date:
    return local_today()


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _clock() -> float:
    return time.monotonic()


def _ended(event: EventInfo, today: datetime.date) -> bool:
    """Done, canceled or dated before today: no new versions."""
    return event.status in FINISHED_STATUSES or event.date < today


def _over(event: EventInfo, now: datetime.datetime) -> bool:
    """Done, canceled or past its end: reviews close and votes are refused.

    An event running past midnight stays open until its last slot ends, because
    its start announcement (and its picture) is edited until then.
    """
    return event.status in FINISHED_STATUSES or event_end(event) <= now


def _eligible(event: EventInfo, today: datetime.date, now: datetime.datetime) -> bool:
    return not _ended(event, today) and not _over(event, now) and is_fully_booked(event)


@dataclass(frozen=True)
class _Inputs:
    """Everything besides the event that goes into a poster."""

    template: Template
    assets: dict[str, bytes]
    fonts: FontLibrary
    zone: str


class PosterService:
    def __init__(
        self,
        ctx: Any,
        bot: Any,
        backgrounds: BackgroundService,
        view: disnake.ui.View | None = None,
    ) -> None:
        self.ctx = ctx
        self.bot = bot
        self.backgrounds = backgrounds
        self.view = view
        self._lock = asyncio.Lock()
        self._pending = False
        self._tasks: set[asyncio.Task[None]] = set()
        self._reported: set[tuple[Any, ...]] = set()
        # Review messages sent whose id could not be stored: stored on the next pass
        # instead of sending the review again.
        self._unsaved: dict[int, tuple[int, int]] = {}
        self._fonts: tuple[tuple[tuple[str, str], ...], FontLibrary] | None = None
        self._purged_on: datetime.date | None = None
        self._edit_failed: set[int] = set()  # posters whose failed edit was logged
        self._lookup_failed: set[int] = set()  # channels whose failed lookup was logged
        # Review messages known to exist in this gateway session: deletes of these
        # arrive as events, so they are not fetched again.
        self._verified: set[int] = set()
        self._check_failed: set[int] = set()  # messages whose failed check was logged
        # ctx.maintenance_starts when the caches above were last checked against it
        self._maintenance_seen = getattr(ctx, "maintenance_starts", 0)
        # event -> (digest waiting to be rendered, when it was first seen)
        self._settling: dict[str, tuple[str, float]] = {}

    @property
    def db(self) -> Any:
        return self.ctx.db

    # --- scheduling ---------------------------------------------------------

    def _guild(self) -> Any:
        return home_guild(self.bot)

    def notify_changed(self) -> None:
        """Schedule one debounced reconcile; calls while one is waiting are merged."""
        if self._pending:
            return
        self._pending = True
        self._spawn(self._debounced())

    def _spawn(self, coro: Any) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)  # strong reference until done
        task.add_done_callback(self._tasks.discard)

    async def _debounced(self) -> None:
        try:
            await asyncio.sleep(POSTER_DEBOUNCE_SECONDS)
            # Cleared before the run so a change during it schedules another one
            self._pending = False
            await self.reconcile()
        finally:
            self._pending = False

    def _schedule_tick(self) -> None:
        """Let the announcements follow a vote soon; never raises."""
        try:
            service = getattr(self.ctx, "announcement_service", None)
            if service is not None:
                self._spawn(service.tick())
        except Exception:
            logger.exception("PosterService: scheduling an announcement tick failed")

    def _drop_stale_caches(self) -> None:
        """After a maintenance (a backup import replaces the rows), forget what is
        keyed by poster or message ids: those ids may now name other rows."""
        starts = getattr(self.ctx, "maintenance_starts", 0)
        if starts == self._maintenance_seen:
            return
        self._maintenance_seen = starts
        self._unsaved.clear()
        self._verified.clear()
        self._edit_failed.clear()
        self._check_failed.clear()
        self._reported = {k for k in self._reported if k[:1] != ("unblockable",)}

    async def _settings(self, guild: Any) -> PosterSettings | None:
        """The settings when posters can work now (active, enabled, ready), else None."""
        if getattr(self.ctx, "maintenance", None):
            return None
        if not await activation.is_active(self.db, guild.id):
            return None
        settings = await poster_settings.load(self.db, guild.id, self.ctx.poster_intent)
        if not settings.enabled:
            self._forget_inactive()
            return None
        missing = await poster_settings.missing_requirements(self.db, guild, settings)
        if missing:  # switched on but stopped: told once per distinct list
            await self._report(
                ("inactive", *missing),
                texts.LOG_POSTER_INACTIVE_TITLE,
                texts.log_poster_inactive_text(missing),
                texts.LOG_POSTER_INACTIVE_TODO,
            )
            return None
        self._forget_inactive()
        if settings.channel_id is None:
            return None
        return settings

    def _forget_inactive(self) -> None:
        """Requirements met or posters off: a later stop is logged again."""
        self._reported = {k for k in self._reported if k[:1] != ("inactive",)}

    # --- reconcile ----------------------------------------------------------

    async def reconcile(self) -> None:
        """Create, renew, post and close poster reviews; never raises."""
        try:
            async with self._lock:
                guild = self._guild()
                if guild is None or getattr(self.ctx, "maintenance", None):
                    return
                self._drop_stale_caches()
                await self._purge()  # also while posters are off or not ready
                settings = await self._settings(guild)
                if settings is None:
                    return
                await self._reconcile(guild, settings)
        except Exception:
            logger.exception("PosterService: reconcile failed")

    async def _reconcile(self, guild: Any, settings: PosterSettings) -> None:
        today = _today()
        now = _now()
        events = await db_events.list_events(self.db, include_past=True)
        inputs = await self._inputs(guild.id)
        configured = await self._management_channel(guild.id)
        posts = await db_ann.list_posts(self.db)
        assigned = await self._assigned(events, today)
        window = today - datetime.timedelta(days=CLOSE_WINDOW_DAYS)
        lookups: dict[int, tuple[str, Any]] = {}  # one channel lookup per pass
        for event in events:
            if event.date < window:
                continue
            try:
                if _eligible(event, today, now):
                    await self._renew(guild, settings, event, inputs, assigned)
                else:
                    self._settling.pop(event.page_id, None)
                await self._close_reviews(event, now, posts)
                if not _over(event, now):
                    await self._forget_lost(event, lookups)
                    await self._post_missing(event, configured)
            except Exception:
                logger.exception("PosterService: event %s failed", event.page_id)

    async def _renew(
        self,
        guild: Any,
        settings: PosterSettings,
        event: EventInfo,
        inputs: _Inputs,
        assigned: dict[str, int],
    ) -> None:
        """Make sure the newest version shows the event as it is now."""
        data, digest = await self._content(event, inputs)
        latest = await db_posters.latest_poster(self.db, event.page_id)
        if latest is not None and latest.digest == digest and not latest.review_closed:
            self._settling.pop(event.page_id, None)
            return
        if not self._settled(event.page_id, digest):
            return  # rendered on a later pass once the content stopped changing
        background = None
        if latest is not None:
            background_id = latest.background_id
            background = await db_posters.get_background_copy(self.db, latest.id)
        if background is None:
            channel_id = settings.channel_id
            if channel_id is None:  # _settings returns settings with a channel only
                return
            others = {b for e, b in assigned.items() if e != event.page_id}
            taken = await self.backgrounds.take(guild.id, channel_id, set(), others)
            if taken is None:
                if self.backgrounds.scanning(channel_id):
                    return  # the history is still being read
                await self._report(
                    ("no_background",),
                    texts.LOG_POSTER_NO_BACKGROUND_TITLE,
                    texts.log_poster_no_background_text(event),
                    texts.LOG_POSTER_NO_BACKGROUND_TODO,
                )
                return
            self._reported.discard(("no_background",))
            background_id, background = taken
        poster = await self._create(event, data, digest, background_id, background, inputs)
        if poster is not None:
            self._settling.pop(event.page_id, None)
            assigned[event.page_id] = poster.background_id

    def _settled(self, event_id: str, digest: str) -> bool:
        """True once this content was seen unchanged for POSTER_SETTLE_SECONDS."""
        now = _clock()
        seen = self._settling.get(event_id)
        if seen is None or seen[0] != digest:
            seen = (digest, now)
            self._settling[event_id] = seen
        return now - seen[1] >= POSTER_SETTLE_SECONDS

    async def _assigned(self, events: list[EventInfo], today: datetime.date) -> dict[str, int]:
        """Background of the newest version of every upcoming event, by event."""
        found: dict[str, int] = {}
        for event in events:
            if _ended(event, today):
                continue
            latest = await db_posters.latest_poster(self.db, event.page_id)
            if latest is not None:
                found[event.page_id] = latest.background_id
        return found

    async def _create(
        self,
        event: EventInfo,
        data: PosterData,
        digest: str,
        background_id: int,
        background: bytes,
        inputs: _Inputs,
    ) -> Poster | None:
        """Render and store a new version; None (logged once) if rendering fails."""
        key = ("render", event.page_id)
        try:
            async with _RENDER_LIMIT:
                image = await asyncio.to_thread(
                    render, data, inputs.template, background, inputs.assets, inputs.fonts
                )
        except Exception:
            logger.warning("PosterService: rendering %s failed", event.page_id, exc_info=True)
            await self._report(
                key,
                texts.LOG_POSTER_RENDER_TITLE,
                texts.log_poster_render_text(event),
                texts.LOG_POSTER_RENDER_TODO,
            )
            return None
        self._reported.discard(key)
        return await db_posters.create_poster(
            self.db, event.page_id, digest, background_id, background, image
        )

    async def _close_reviews(
        self, event: EventInfo, now: datetime.datetime, posts: list[Any]
    ) -> None:
        """Close outdated and ended reviews; reopen an outdated one that became public.

        A post being sent ("claimed") that carries a version shows it, too: the
        version may become public any moment and must stay blockable. So does a
        final ("ended") post, such as a general post after the event start: its
        picture is removed on a block until the event is over.
        """
        versions = await db_posters.list_posters(self.db, event.page_id)
        if not versions:
            return
        ended = _over(event, now)
        mine = [p for p in posts if p.event_id == event.page_id and p.poster_id is not None]
        posted = {p.poster_id for p in mine if p.state in (POSTED, ENDED)}
        shown = posted | {p.poster_id for p in mine if p.state == CLAIMED}
        latest_id = versions[-1].id
        for poster in versions:
            if poster.review_closed:
                if not ended and poster.id in posted:
                    await self._reopen(poster, event)
                continue
            if ended:
                reason = texts.POSTER_REVIEW_ENDED
            elif poster.id != latest_id and poster.id not in shown:
                reason = texts.POSTER_REVIEW_OUTDATED
            else:
                continue
            # Closed first: from now on votes are refused even if the edit fails
            await db_posters.close_review(self.db, poster.id)
            closed = replace(poster, review_closed=True)
            unsaved = self._unsaved.pop(poster.id, None)
            if unsaved is not None:  # sent, id never stored: its buttons go too
                closed = replace(closed, review_channel_id=unsaved[0], review_message_id=unsaved[1])
            await self._edit_review(closed, event, reason)

    async def _reopen(self, poster: Poster, event: EventInfo) -> None:
        """Make a closed version that a posted announcement shows blockable again.

        The buttons are restored first and the review is marked open afterwards:
        whatever fails or is cancelled in between, the version is still closed in
        the database and the next pass tries again. Votes are refused until then.
        """
        result = await self._edit_review(replace(poster, review_closed=False), event)
        if result == _EDIT_FORBIDDEN:
            await self._report(
                ("unblockable", poster.id),
                texts.LOG_POSTER_UNBLOCKABLE_TITLE,
                texts.log_poster_unblockable_text(event, poster.review_channel_id or 0),
                texts.LOG_POSTER_UNBLOCKABLE_TODO,
            )
        if result != _EDIT_OK:
            return
        self._reported.discard(("unblockable", poster.id))
        await db_posters.reopen_review(self.db, poster.id)

    async def _forget_lost(
        self, event: EventInfo, lookups: dict[int, tuple[str, Any]]
    ) -> None:
        """Forget the review message of an open version whose channel or message is
        gone although no delete event arrived (bot offline, disconnected, or the
        handler failed), so _post_missing posts it again.

        Each channel is resolved once per pass, which costs no API call while it is
        cached. Each message is fetched once per gateway session. Only Discord's
        NotFound counts as gone; a failed or forbidden lookup keeps the message.
        """
        for poster in await db_posters.list_posters(self.db, event.page_id):
            message_id, channel_id = poster.review_message_id, poster.review_channel_id
            if poster.review_closed or message_id is None or channel_id is None:
                continue
            if channel_id not in lookups:
                lookups[channel_id] = await self._resolve_channel(channel_id)
            state, channel = lookups[channel_id]
            if state == _GONE or (
                channel is not None and not await self._message_exists(channel, message_id)
            ):
                await db_posters.clear_review_message(self.db, poster.id, message_id)

    async def _message_exists(self, channel: Any, message_id: int) -> bool:
        """False only when Discord says the message is deleted. Fetched once per
        session; a forbidden fetch is not asked again, other errors next pass."""
        if message_id in self._verified:
            return True
        try:
            await channel.fetch_message(message_id)
        except disnake.NotFound:
            return False
        except Exception as exc:
            if isinstance(exc, disnake.Forbidden):
                self._verified.add(message_id)
            if message_id not in self._check_failed:
                self._check_failed.add(message_id)
                logger.warning(
                    "PosterService: checking review message %s failed", message_id, exc_info=True
                )
            return True
        self._check_failed.discard(message_id)
        self._verified.add(message_id)
        return True

    async def _post_missing(self, event: EventInfo, configured: int | None) -> None:
        """Post the review of every open version that has no review message."""
        for poster in await db_posters.list_posters(self.db, event.page_id):
            if not poster.review_closed and poster.review_message_id is None:
                await self._post_review(poster, event, configured)

    async def _purge(self) -> None:
        """Once a day: drop the images of events older than PURGE_AFTER_DAYS.

        Runs whether posters are on or not; a failure is logged and retried next time.
        """
        today = _today()
        if self._purged_on == today:
            return
        try:
            events = await db_events.list_events(self.db, include_past=True)
            limit = today - datetime.timedelta(days=PURGE_AFTER_DAYS)
            old = [e.page_id for e in events if e.date < limit]
            if old:
                await db_posters.purge_images(self.db, old)
        except Exception:
            logger.exception("PosterService: purging old poster images failed")
            return
        self._purged_on = today

    # --- poster content -----------------------------------------------------

    async def _inputs(self, guild_id: int, template: Template | None = None) -> _Inputs:
        if template is None:
            template = await self._template(guild_id)
        assets: dict[str, bytes] = {}
        uploads: dict[str, bytes] = {}
        for asset in await db_posters.load_assets(self.db, guild_id):
            if asset.kind in ASSET_KEYS:
                assets[asset.kind] = asset.data
            elif asset.kind == "image":
                assets[image_key(asset.id)] = asset.data
            elif asset.kind == "font":
                uploads[f"upload:{asset.id}"] = asset.data
        fonts = await self._font_library(uploads)
        return _Inputs(template, assets, fonts, get_timezone().key)

    async def _template(self, guild_id: int) -> Template:
        """The stored template; an unreadable one falls back to the default (logged once)."""
        raw = await db_posters.get_template(self.db, guild_id)
        if not raw:
            return default_template()
        try:
            return from_json(raw)
        except TemplateError:
            key = ("template", hashlib.sha256(raw.encode()).hexdigest())
            if key not in self._reported:
                logger.warning("PosterService: stored template unreadable, default used")
            await self._report(
                key,
                texts.LOG_POSTER_TEMPLATE_TITLE,
                texts.LOG_POSTER_TEMPLATE_TEXT,
                texts.LOG_POSTER_TEMPLATE_TODO,
            )
            return default_template()

    async def _font_library(self, uploads: dict[str, bytes]) -> FontLibrary:
        """One library per set of uploads: reading fonts is slow."""
        key = tuple(
            sorted((font_id, hashlib.sha256(data).hexdigest()) for font_id, data in uploads.items())
        )
        if self._fonts is not None and self._fonts[0] == key:
            return self._fonts[1]
        library = await asyncio.to_thread(FontLibrary, uploads)
        self._fonts = (key, library)
        return library

    async def _content(self, event: EventInfo, inputs: _Inputs) -> tuple[PosterData, str]:
        """Poster data of the event (DJ names and logos read now) and its digest."""
        user_ids: list[int] = []
        for slot in event.resolved_slots().values():
            uid = slot.discord_id
            if slot.dj_page_id is not None and uid is not None and uid not in user_ids:
                user_ids.append(uid)
        details = await db_djs.get_dj_details(self.db, user_ids) if user_ids else {}
        names = {uid: d["dj_name"] for uid, d in details.items() if d.get("dj_name")}
        logos: dict[int, bytes] = {}
        for uid in user_ids:
            logo = await db_djs.get_logo_image(self.db, uid)
            if logo:
                logos[uid] = logo
        data = build_poster_data(event, names, logos, inputs.template, inputs.zone)
        digest = input_digest(data, inputs.template, inputs.assets, inputs.fonts)
        return data, digest

    async def _digest(self, event: EventInfo) -> str | None:
        """The digest of the event now, None if it cannot be computed."""
        try:
            guild = self._guild()
            if guild is None:
                return None
            _data, digest = await self._content(event, await self._inputs(guild.id))
            return digest
        except Exception:
            logger.warning("PosterService: digest of %s failed", event.page_id, exc_info=True)
            return None

    # --- review messages ----------------------------------------------------

    async def _management_channel(self, guild_id: int) -> int | None:
        value = await db_config.get_value(self.db, guild_id, MANAGEMENT_CHANNEL_KEY)
        try:
            return int(value) if value else None
        except ValueError:
            return None

    async def _resolve_channel(self, channel_id: int) -> tuple[str, Any]:
        """(_PRESENT, channel), (_GONE, None) once Discord says it is deleted, or
        (_UNKNOWN, None) when that cannot be told yet."""
        channel = self.bot.get_channel(channel_id)
        if channel is not None:
            return _PRESENT, channel
        if not self.bot.is_ready():
            return _UNKNOWN, None
        try:
            channel = await self.bot.fetch_channel(channel_id)
        except disnake.NotFound:
            return _GONE, None
        except Exception:
            if channel_id not in self._lookup_failed:  # once until a lookup works
                self._lookup_failed.add(channel_id)
                logger.warning(
                    "PosterService: channel %s lookup failed", channel_id, exc_info=True
                )
            return _UNKNOWN, None
        self._lookup_failed.discard(channel_id)
        return _PRESENT, channel

    def _review_text(self, poster: Poster, event: EventInfo, closed: str | None = None) -> str:
        accepted = [a for a, v in poster.votes.items() if v == "accept" and self.ctx.is_admin(a)]
        blocked = [a for a, v in poster.votes.items() if v == "block" and self.ctx.is_admin(a)]
        return texts.poster_review_text(event, poster.version, accepted, blocked, closed)

    async def _post_review(self, poster: Poster, event: EventInfo, configured: int | None) -> None:
        unsaved = self._unsaved.get(poster.id)
        if unsaved is not None:  # sent before, only the id is missing
            await db_posters.set_review_message(self.db, poster.id, *unsaved)
            self._unsaved.pop(poster.id, None)
            return
        if configured is None:
            return
        state, channel = await self._resolve_channel(configured)
        if state == _GONE:
            await self._report_channel(configured, _MISSING)
            return
        if channel is None:
            return  # unknown yet: try again later
        image = await db_posters.get_image(self.db, poster.id)
        if image is None:
            return
        try:
            message = await channel.send(
                content=self._review_text(poster, event),
                file=disnake.File(io.BytesIO(image), filename=FILENAME),
                view=self.view,
                allowed_mentions=disnake.AllowedMentions.none(),
            )
        except disnake.Forbidden:
            await self._report_channel(configured, _FORBIDDEN)
            return
        except Exception:
            logger.exception("PosterService: posting the review of %s failed", event.page_id)
            return
        self._unsaved[poster.id] = (channel.id, message.id)
        self._verified.add(message.id)
        await db_posters.set_review_message(self.db, poster.id, channel.id, message.id)
        self._unsaved.pop(poster.id, None)

    async def _edit_review(
        self, poster: Poster, event: EventInfo, closed: str | None = None
    ) -> str:
        """Show the current votes; a closed review loses its buttons. Never raises.

        _EDIT_OK when the message shows this state now or is gone: a deleted message
        or channel is forgotten, so an open review is posted again in the configured
        channel. _EDIT_FORBIDDEN when the bot may not edit it, _EDIT_RETRY when it
        may work later. A failure is logged once per poster until an edit works.
        """
        if poster.review_message_id is None or poster.review_channel_id is None:
            return _EDIT_OK
        try:
            state, channel = await self._resolve_channel(poster.review_channel_id)
            if state == _GONE:
                await self._forget_message(poster)
                return _EDIT_OK
            if channel is None:
                return _EDIT_RETRY
            kwargs: dict[str, Any] = {
                "content": self._review_text(poster, event, closed),
                "allowed_mentions": disnake.AllowedMentions.none(),
            }
            if poster.review_closed:
                kwargs["view"] = None
            elif self.view is not None:
                kwargs["view"] = self.view
            await channel.get_partial_message(poster.review_message_id).edit(**kwargs)
        except disnake.NotFound:
            await self._forget_message(poster)
        except Exception as exc:
            if poster.id not in self._edit_failed:
                self._edit_failed.add(poster.id)
                logger.warning(
                    "PosterService: editing the review of poster %s failed",
                    poster.id,
                    exc_info=True,
                )
            return _EDIT_FORBIDDEN if isinstance(exc, disnake.Forbidden) else _EDIT_RETRY
        self._edit_failed.discard(poster.id)
        self._verified.add(poster.review_message_id)
        return _EDIT_OK

    async def _forget_message(self, poster: Poster) -> None:
        """The review message is gone; an open review is posted again."""
        if poster.review_message_id is None:
            return
        await db_posters.clear_review_message(self.db, poster.id, poster.review_message_id)
        if not poster.review_closed:
            self.notify_changed()

    # --- votes and new backgrounds -----------------------------------------

    async def _reviewable(self, message_id: int) -> tuple[Poster, EventInfo] | str:
        """The open poster of a review message and its event, or the refusal text."""
        poster = await db_posters.get_poster_by_message(self.db, message_id)
        if poster is None:
            return texts.POSTER_REVIEW_UNKNOWN
        if poster.review_closed:
            return texts.POSTER_REVIEW_CLOSED
        event = await db_events.get_event(self.db, poster.event_id)
        if event is None or _over(event, _now()):
            return texts.POSTER_REVIEW_CLOSED
        return poster, event

    def _denied(self, admin_id: int) -> str:
        """The refusal: a blocked admin sees the right text, anyone else the admins-only one."""
        return texts.RIGHT_DENIED if self.ctx.is_admin(admin_id) else texts.POSTER_ADMINS_ONLY

    async def vote(self, message_id: int, admin_id: int, vote: str) -> str:
        """Store an admin's vote; returns the private reply text. Never raises.

        The reply names the event (a ``Reply`` subject) only when the vote changed: the
        same button pressed again returns the plain text, so no history entry is written.

        Runs without the reconcile lock: a pass can hold it for minutes (downloads,
        renders) and a block must not wait behind it. Nothing here creates a
        version; the vote is an upsert and the review edit shows the stored votes.
        A block is taken while posters are switched off, too (a public picture must
        stay blockable); an accept is refused then.
        """
        if vote not in VOTES:
            raise ValueError(f"Unknown vote: {vote!r}")
        # The right counts when the button is pressed; stored votes count by admin list
        if not self.ctx.can(admin_id, REVIEW_RIGHT):
            return self._denied(admin_id)
        if getattr(self.ctx, "maintenance", None):
            return texts.MAINTENANCE
        try:
            self._drop_stale_caches()
            guild = self._guild()
            if guild is None:
                return texts.POSTER_REVIEW_OFF
            if vote != "block":
                settings = await poster_settings.load(self.db, guild.id, self.ctx.poster_intent)
                if not settings.enabled:
                    return texts.POSTER_REVIEW_OFF
            found = await self._reviewable(message_id)
            if isinstance(found, str):
                return found
            poster, event = found
            unchanged = poster.votes.get(admin_id) == vote  # the same button again
            await db_posters.set_vote(self.db, poster.id, admin_id, vote)
            poster = await db_posters.get_poster(self.db, poster.id) or poster
            await self._edit_review(poster, event)
            fresh = vote == "block" or poster.digest == await self._digest(event)
        except Exception:
            logger.exception("PosterService: vote on message %s failed", message_id)
            return texts.POSTER_ACTION_FAILED
        self._schedule_tick()
        if vote == "block":
            text = texts.POSTER_VOTE_BLOCKED
        else:
            text = texts.POSTER_VOTE_ACCEPTED if fresh else texts.POSTER_VOTE_ACCEPTED_OUTDATED
        if unchanged:  # nothing changed: a plain text, so the view records no entry
            return text
        return Reply(text, texts.event_name(event))  # the subject: the view records the vote

    async def new_background(self, message_id: int, admin_id: int) -> str:
        """Render the newest version again with another background. Never raises."""
        if not self.ctx.can(admin_id, REVIEW_RIGHT):
            return self._denied(admin_id)
        if getattr(self.ctx, "maintenance", None):
            return texts.MAINTENANCE
        try:
            async with self._lock:
                self._drop_stale_caches()
                return await self._new_background(message_id)
        except Exception:
            logger.exception("PosterService: new background for message %s failed", message_id)
            return texts.POSTER_NEW_BG_FAILED

    async def _new_background(self, message_id: int) -> str:
        guild = self._guild()
        if guild is None:
            return texts.POSTER_REVIEW_OFF
        settings = await self._settings(guild)
        if settings is None or settings.channel_id is None:
            return texts.POSTER_REVIEW_OFF
        channel_id = settings.channel_id
        found = await self._reviewable(message_id)
        if isinstance(found, str):
            return found
        poster, event = found
        latest = await db_posters.latest_poster(self.db, event.page_id)
        if latest is None or latest.id != poster.id:
            return texts.POSTER_NEW_BG_NOT_LATEST
        today = _today()
        if _ended(event, today):  # running past midnight: no new versions
            return texts.POSTER_NEW_BG_TOO_LATE
        if not is_fully_booked(event):
            return texts.POSTER_NEW_BG_NOT_FULL
        events = await db_events.list_events(self.db, include_past=True)
        others = {
            b for e, b in (await self._assigned(events, today)).items() if e != event.page_id
        }
        tried = {p.background_id for p in await db_posters.list_posters(self.db, event.page_id)}
        taken = await self.backgrounds.take(guild.id, channel_id, tried, others)
        if taken is None:  # every image was tried: any other than the current one
            taken = await self.backgrounds.take(
                guild.id, channel_id, {poster.background_id}, others
            )
        if taken is None:
            return texts.POSTER_NO_OTHER_BACKGROUND
        inputs = await self._inputs(guild.id)
        data, digest = await self._content(event, inputs)
        background_id, background = taken
        created = await self._create(event, data, digest, background_id, background, inputs)
        if created is None:
            return texts.POSTER_NEW_BG_FAILED
        await self._close_reviews(event, _now(), await db_ann.list_posts(self.db, event.page_id))
        await self._post_missing(event, await self._management_channel(guild.id))
        return Reply(texts.POSTER_NEW_BG_DONE, texts.event_name(event))

    # --- announcements ------------------------------------------------------

    async def state_for(
        self, event: EventInfo, poster_id: int | None = None
    ) -> PosterState | None:
        """Approval and freshness of a version (default: the newest) of the event.

        approved counts the current admins' votes; fresh is True only when the
        event's digest now equals the version's; closed tells whether its review
        has lost its buttons. Database errors are raised.
        """
        if poster_id is None:
            poster = await db_posters.latest_poster(self.db, event.page_id)
        else:
            poster = await db_posters.get_poster(self.db, poster_id)
        if poster is None or poster.event_id != event.page_id:
            return None
        approved = is_approved(poster.votes, self.ctx.is_admin)
        fresh = poster.digest == await self._digest(event)
        return PosterState(poster.id, approved, fresh, poster.review_closed)

    async def file_for(self, poster_id: int) -> disnake.File | None:
        """The rendered image of a version as a Discord file, None once purged."""
        image = await db_posters.get_image(self.db, poster_id)
        if not image:
            return None
        return disnake.File(io.BytesIO(image), filename=FILENAME)

    async def preview_inputs(
        self, template: Template, event: EventInfo | None
    ) -> tuple[PosterData | None, dict[str, bytes], FontLibrary] | None:
        """(data of the event or None, club assets, fonts) for the editor preview.

        None while there is no server. Database errors are raised.
        """
        guild = self._guild()
        if guild is None:
            return None
        inputs = await self._inputs(guild.id, template)
        data = None if event is None else (await self._content(event, inputs))[0]
        return data, inputs.assets, inputs.fonts

    async def cover_font(self, chosen: str = "") -> str:
        """The font id Discord event covers are drawn with: the chosen one while it
        exists, else the title font of the poster template. Database errors are raised."""
        guild = self._guild()
        if guild is None:
            return DEFAULT_FONT
        inputs = await self._inputs(guild.id)
        if chosen and chosen in inputs.fonts.ids():
            return chosen
        return inputs.fonts.resolve(title_font(inputs.template))

    async def cover_for(self, poster_id: int, event: EventInfo, font: str) -> bytes | None:
        """JPEG cover for the Discord event, drawn from the poster version's background
        in this font (see cover_font).

        None when the stored background copy is gone or there is no server.
        Database errors are raised.
        """
        background = await db_posters.get_background_copy(self.db, poster_id)
        if background is None:
            return None
        guild = self._guild()
        if guild is None:
            return None
        inputs = await self._inputs(guild.id)
        return await asyncio.to_thread(
            render_cover,
            background,
            texts.event_name(event),
            event.genre or "",
            event.location or "",
            inputs.fonts,
            font,
        )

    async def affected_events(self, template: Template) -> int:
        """How many upcoming fully booked events get a new review with this template."""
        guild = self._guild()
        if guild is None:
            return 0
        inputs = await self._inputs(guild.id, template)
        today = _today()
        now = _now()
        count = 0
        for event in await db_events.list_events(self.db):
            if not _eligible(event, today, now):
                continue
            latest = await db_posters.latest_poster(self.db, event.page_id)
            if latest is None:
                continue
            _data, digest = await self._content(event, inputs)
            if digest != latest.digest:
                count += 1
        return count

    # --- hand-deleted messages ---------------------------------------------

    async def on_raw_message_delete(self, payload: Any) -> None:
        await self._on_deleted([payload.message_id])

    async def on_raw_bulk_message_delete(self, payload: Any) -> None:
        await self._on_deleted(list(payload.message_ids))

    async def on_ready(self) -> None:
        """Listener: a new gateway session may have missed message deletes, so every
        open review message is checked once more on the next pass."""
        self._verified.clear()
        self.notify_changed()

    async def on_guild_channel_delete(self, channel: Any) -> None:
        """Listener: forget the reviews in a deleted channel; open ones are posted
        again in the configured channel. Never raises. If the database write fails,
        the next pass finds the channel gone by itself."""
        try:
            self._unsaved = {
                pid: ids for pid, ids in self._unsaved.items() if ids[0] != channel.id
            }
            self.notify_changed()
            await db_posters.clear_review_channel(self.db, channel.id)
        except Exception:
            logger.exception("PosterService: handling a deleted channel failed")

    async def _on_deleted(self, message_ids: list[int]) -> None:
        """Forget deleted review messages; open reviews are posted again. Never raises."""
        try:
            found = False
            for message_id in message_ids:
                poster = await db_posters.get_poster_by_message(self.db, message_id)
                if poster is None:
                    continue
                await db_posters.clear_review_message(self.db, poster.id, message_id)
                found = found or not poster.review_closed
            if found:
                self.notify_changed()
        except Exception:
            logger.exception("PosterService: handling a deleted message failed")
            self._verified.clear()  # the next pass checks every open review message
            self.notify_changed()

    # --- admin log ----------------------------------------------------------

    async def _report(self, key: tuple[Any, ...], title: str, what: str, todo: str) -> None:
        """One admin log entry per key until the cause is gone."""
        if key in self._reported:
            return
        self._reported.add(key)
        log = getattr(self.ctx, "log_service", None)
        if log is None:
            return
        try:
            await log.log_attention(title, what, todo)
        except Exception:
            logger.exception("PosterService: admin log entry failed")

    async def _report_channel(self, channel_id: int, reason: str) -> None:
        await self._report(
            ("channel", channel_id, reason),
            texts.LOG_FAILED_TITLE,
            texts.poster_review_channel_problem(channel_id, reason),
            texts.MGMT_CHANNEL_TODO,
        )
