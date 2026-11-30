"""Event announcements: posts and edits announcement messages in the announcement channel.

One `tick` handles every event. Each event yields "plans" (kind, rule id or None,
template): a plan without a post row is claimed, rendered and sent; a plan for an
existing `posted` row is re-rendered and the message edited when its digest changed.
The same claim/render/send/edit/mark code serves both announcement kinds.

General announcements (this module so far): every rule due for an upcoming event posts
once, but only when the lineup is fully booked; otherwise the rule is marked `gone` for
that event and never retried. Posted general announcements follow the event until it
starts. A canceled or deleted event gets its posted announcements edited once to a
fixed text. The type switch and the channel gate new posts only: existing posts are
kept current (edited, canceled) in their stored channel either way.

The start announcement (one post per event, no rule) is created while the event runs
(first slot start up to the end of the last slot) and only for a fully booked lineup;
an incomplete one is marked `gone`. It is edited on every tick when its digest changes
(slot change), once to the ended rendering at the event end (state `ended`, never touched
again), and canceled like the general posts. A bot that was offline posts it late.
A message deleted by hand (NotFound on edit) is marked `gone` and never reposted.
Ticks are serialised by a lock, so a row still `claimed` when a tick starts is stale
and released for a retry (a vote on a poster schedules a tick, which just waits).
Nothing here raises into the caller.

Posters (only with a poster service and the feature enabled): a new post takes the
poster when its kind's switch was on at claim time (`with_poster`) and
`picture_for_new` names a version; a posted one follows `picture_for_edit` while it
is still edited. The version is stored on the post before it becomes public, so
its review stays blockable: on the claimed row before the send (the claim is
released if the send fails), and after an edit right when Discord confirmed it
(the old version stays recorded while it is still shown). Each version is checked
again right before it is attached, so a closed review is never attached. With the
feature disabled no picture is added or replaced and new posts get none, but a shown
picture that is no longer approved is removed; a canceled post loses its picture. Final (`ended`) posts keep their text and never get a picture
added or replaced, but lose it when the event is canceled or deleted or the picture
is no longer approved (an `attachments=[]` edit). The digest gains "|poster:<id>" only while a poster is shown.
Poster states are asked once per event and version per tick. A poster failure is
logged once and the text goes out alone.
"""
import asyncio
import datetime
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import disnake

from bot.db import announcements as ann_db
from bot.db import events as db_events
from bot.db import posters as db_posters
from bot.db.announcements import AnnouncementPost, AnnouncementRule
from bot.notion.models import FINISHED_STATUSES, STATUS_CANCELED, EventInfo
from bot.poster.rules import PosterState, picture_for_edit, picture_for_new
from bot.services import activation, poster_settings
from bot.services.announcement_settings import (
    AnnouncementSettings,
    is_rule_due,
    load_settings,
)
from bot.services.announcement_template import (
    GENERAL,
    MAX_LENGTH,
    START,
    check_template,
    event_end,
    render,
)
from bot.services.fully_booked import is_fully_booked
from bot.services.poster_settings import PosterSettings
from bot.ui import texts

if TYPE_CHECKING:
    from bot.log import AdminLogService
    from bot.services.posters import PosterService

logger = logging.getLogger(__name__)

ALLOWED_MENTIONS = disnake.AllowedMentions(roles=True, users=False, everyone=False)

# Post states
CLAIMED = "claimed"
POSTED = "posted"
GONE = "gone"
CANCELED = "canceled"
ENDED = "ended"

# Report reasons
_MISSING = "missing"
_FORBIDDEN = "forbidden"
_TOO_LONG = "too_long"
_INVALID = "invalid"

# Result of _resolve_channel (local copy of the management lineup pattern)
_PRESENT = "present"
_CHANNEL_GONE = "gone"
_UNKNOWN = "unknown"

_TOO_LONG_PREFIX = "Too long"

# Discord answers a publish over the limit with a long wait; give up instead
PUBLISH_TIMEOUT_SECONDS = 30.0
# A poster Discord refused for a post (no Attach Files, too large) is tried again
# after this long, not on every tick
ATTACH_RETRY = datetime.timedelta(hours=1)


@dataclass(frozen=True)
class Plan:
    kind: str
    rule_id: int | None
    template: str


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _template_hash(template: str) -> str:
    return digest(template)[:16]


def _file_refused(exc: Exception) -> bool:
    """Discord refused the file itself (no Attach Files, too large, bad upload): the
    text can go out alone. A server error may have gone through: no text fallback."""
    if isinstance(exc, disnake.NotFound):
        return False
    return isinstance(exc, disnake.Forbidden) or getattr(exc, "status", None) in (400, 413)


def post_digest(text: str, poster_id: int | None) -> str:
    """Digest of a post's message: the text, plus the poster version while one is shown
    (so posts without a poster keep the digest they had before posters existed)."""
    base = digest(text)
    return base if poster_id is None else f"{base}|poster:{poster_id}"


class AnnouncementService:
    """Posts and edits event announcements."""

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
        # For ctx.maintenance_starts: a backup import replaces the post rows
        self.ctx = ctx
        self._maintenance_seen = getattr(ctx, "maintenance_starts", 0)
        # Per tick: the poster settings (None: no poster service or not readable) and
        # the poster states asked so far, by (event, version or None for the newest).
        self._poster_settings: PosterSettings | None = None
        self._states: dict[tuple[str, int | None], PosterState | None] = {}
        self._poster_logged: set[tuple[Any, ...]] = set()
        self._poster_settings_failed = False
        # (post, version) -> when Discord refused to attach that version to that post
        self._attach_failed: dict[tuple[int, int], datetime.datetime] = {}
        self._lock = asyncio.Lock()
        self._reported: set[tuple[Any, ...]] = set()
        self._publishing: set[asyncio.Task[None]] = set()

    def _get_guild_id(self) -> int | None:
        if not self.bot.guilds:
            logger.warning("AnnouncementService: no guilds, skipping")
            return None
        return self.bot.guilds[0].id

    # --- tick ---------------------------------------------------------------

    async def tick(self, now: datetime.datetime | None = None) -> None:
        """Post and edit due announcements; never raises."""
        try:
            async with self._lock:
                await self._tick(now or datetime.datetime.now(datetime.UTC))
        except Exception:
            logger.exception("AnnouncementService: tick failed")

    async def _tick(self, now: datetime.datetime) -> None:
        guild_id = self._get_guild_id()
        if guild_id is None or not await activation.is_active(self.db, guild_id):
            return
        posts = await ann_db.list_posts(self.db)
        for post in posts:
            if post.state == CLAIMED:  # ticks are serialised: a leftover claim is stale
                await ann_db.release_claim(self.db, post.id)
        settings = await load_settings(self.db, guild_id)
        live_ids = {p.id for p in posts if p.state == POSTED}
        starts = getattr(self.ctx, "maintenance_starts", 0)
        if starts != self._maintenance_seen:  # post ids may now name other posts
            self._maintenance_seen = starts
            self._attach_failed = {}
        self._attach_failed = {
            key: when for key, when in self._attach_failed.items() if key[0] in live_ids
        }
        self._states = {}
        self._poster_settings = await self._load_poster_settings(guild_id)
        # Existing posts are kept current (edited, canceled) in their stored channel
        # whatever the switches say; the switches and the channel gate new posts only.
        rules = await ann_db.list_rules(self.db, guild_id)
        all_events = await db_events.list_events(self.db, include_past=True)
        known = {e.page_id for e in all_events}
        events = await db_events.list_events(self.db)
        upcoming = {e.page_id for e in events}
        by_event: dict[str, list[AnnouncementPost]] = {}
        for post in posts:
            if post.state != CLAIMED:
                by_event.setdefault(post.event_id, []).append(post)
        for event_id, event_posts in by_event.items():
            if event_id in known:
                continue
            for post in event_posts:  # the event was deleted: like a cancel
                if post.state == POSTED:  # started events' general posts are `ended` already
                    try:
                        await self._cancel(post)
                    except Exception:
                        logger.exception("AnnouncementService: cancel of post %s failed", post.id)
            await self._strip_final(
                None, [p for p in event_posts if p.state == ENDED], canceled=True
            )
        # A running event that left the upcoming list (past midnight) still needs its
        # start post created late or edited to the ended rendering.
        events = [*events, *(
            e for e in all_events
            if e.page_id not in upcoming
            and (now < event_end(e)
                 or any(p.kind == START and p.state == POSTED for p in by_event.get(e.page_id, [])))
        )]
        for event in events:
            try:
                await self._tick_event(
                    event, by_event.get(event.page_id, []), settings, rules, now
                )
            except Exception:
                logger.exception("AnnouncementService: event %s failed", event.page_id)

    async def _tick_event(
        self,
        event: EventInfo,
        posts: list[AnnouncementPost],
        settings: AnnouncementSettings,
        rules: list[AnnouncementRule],
        now: datetime.datetime,
    ) -> None:
        existing = {(p.kind, p.rule_id) for p in posts}
        live: list[AnnouncementPost] = []  # posted and still followed
        final = [p for p in posts if p.state == ENDED and p.poster_id is not None]
        for post in posts:
            if post.state != POSTED:
                continue
            if self._editable(post, event, now):
                live.append(post)
            else:  # a general post is final once the event has started
                await ann_db.set_state(self.db, post.id, ENDED)
                if post.poster_id is not None:
                    final.append(post)
        canceled = event.status == STATUS_CANCELED
        await self._strip_final(event, final, canceled)
        if canceled:
            for post in live:
                await self._cancel(post)
            return
        templates = self._templates(settings)
        if event.status not in FINISHED_STATUSES:
            for plan in self._new_plans(event, settings, rules, now):
                if self._poster_settings_failed:
                    break  # with_poster is stored at claim: claim once it is known
                if settings.channel_id is not None and (plan.kind, plan.rule_id) not in existing:
                    await self._claim_and_post(
                        event, plan, settings.channel_id, now, settings.publish
                    )
        for post in live:
            if post.kind in templates:
                current = await self._update(
                    event, Plan(post.kind, post.rule_id, templates[post.kind]), post, now
                )
                if current and post.kind == START and now >= event_end(event):
                    await ann_db.set_state(self.db, post.id, ENDED)  # done for good

    # --- plans --------------------------------------------------------------

    @staticmethod
    def _templates(settings: AnnouncementSettings) -> dict[str, str]:
        """Template per kind whose posts are kept current."""
        return {GENERAL: settings.general_template, START: settings.start_template}

    @staticmethod
    def _new_plans(
        event: EventInfo,
        settings: AnnouncementSettings,
        rules: list[AnnouncementRule],
        now: datetime.datetime,
    ) -> list[Plan]:
        plans: list[Plan] = []
        if settings.general_enabled:
            plans += [
                Plan(GENERAL, rule.id, settings.general_template)
                for rule in rules
                if is_rule_due(event, rule, settings, now)
            ]
        if settings.start_enabled and event.slot_start(0) <= now < event_end(event):
            plans.append(Plan(START, None, settings.start_template))
        return plans

    @staticmethod
    def _editable(post: AnnouncementPost, event: EventInfo, now: datetime.datetime) -> bool:
        if post.kind == GENERAL:
            return now < event.slot_start(0)
        return post.kind == START

    # --- render -------------------------------------------------------------

    async def _render(self, event: EventInfo, plan: Plan, now: datetime.datetime) -> str | None:
        """The filled text, or None (reported once) when the template or length is bad."""
        check = check_template(plan.template, plan.kind, event)
        problems = [p for p in check.problems if not p.startswith(_TOO_LONG_PREFIX)]
        if problems:
            await self._report_template(
                (_INVALID, plan.kind, _template_hash(plan.template)),
                texts.announce_template_invalid(plan.kind, problems[0]),
            )
            return None
        text = render(plan.template, event, plan.kind, now)
        if len(text) > MAX_LENGTH:
            await self._report_template(
                (_TOO_LONG, plan.kind, _template_hash(plan.template), event.page_id),
                texts.announce_too_long(event.event_id, len(text), MAX_LENGTH),
            )
            return None
        return text

    # --- post ---------------------------------------------------------------

    async def _claim_and_post(
        self,
        event: EventInfo,
        plan: Plan,
        channel_id: int,
        now: datetime.datetime,
        publish: bool,
    ) -> None:
        post = await ann_db.claim_post(
            self.db, event.page_id, plan.kind, plan.rule_id, channel_id,
            with_poster=self._kind_switch(plan.kind),
        )
        if post is None:
            return  # posted (or skipped) already
        if not is_fully_booked(event):
            await ann_db.set_state(self.db, post.id, GONE)  # skipped means skipped
            return
        message = None
        try:
            text = await self._render(event, plan, now)
            if text is None:
                await ann_db.release_claim(self.db, post.id)
                return
            poster_id, file = await self._attach_new(event, post, now)
            dropped = False

            async def drop_poster() -> None:
                nonlocal dropped
                self._attach_failed[(post.id, poster_id)] = now
                await ann_db.set_poster(self.db, post.id, None)
                dropped = True

            message = await self._send_to(channel_id, text, file, drop_poster)
            if dropped:
                poster_id = None
            elif poster_id is not None:
                self._forget_refusals(post.id)
            if message is None:  # the release drops the stored version, too
                await ann_db.release_claim(self.db, post.id)
                return
            await ann_db.mark_posted(self.db, post.id, message.id, post_digest(text, poster_id))
            if poster_id is not None:
                await self._mark_used(poster_id)
            if publish:
                self._start_publish(message)
        except Exception:
            logger.exception(
                "AnnouncementService: posting %s/%s for %s failed",
                plan.kind, plan.rule_id, event.page_id,
            )
            if message is not None:  # sent but not recorded: undo, so a retry is no copy
                try:
                    await message.delete()
                except Exception:
                    logger.warning(
                        "AnnouncementService: could not delete unrecorded message %s",
                        message.id, exc_info=True,
                    )
            await ann_db.release_claim(self.db, post.id)

    async def _send_to(
        self,
        channel_id: int,
        text: str,
        file: disnake.File | None = None,
        without_file: Callable[[], Awaitable[None]] | None = None,
    ) -> Any:
        """The sent message, or None (reported once where it helps).

        A send with a file that Discord refuses (Forbidden, 400, 413; not a server
        error, which may have gone through) is a poster problem: logged once,
        `without_file` is awaited and the text is sent alone. Only a failure of that
        text send counts as a channel problem.
        """
        state, channel = await self._resolve_channel(channel_id)
        if state == _CHANNEL_GONE:
            await self._report_channel(channel_id, _MISSING)
            return None
        if channel is None:
            return None
        try:
            if file is not None:
                try:
                    return await self._send(channel, text, file)
                except disnake.HTTPException as exc:
                    if not _file_refused(exc):
                        raise
                    self._poster_problem(
                        ("attach", channel_id), f"attaching the poster in channel {channel_id}"
                    )
                    if without_file is not None:
                        await without_file()
            return await self._send(channel, text)
        except disnake.Forbidden:
            await self._report_channel(channel_id, _FORBIDDEN)
        except Exception:
            logger.warning(
                "AnnouncementService: send to channel %s failed", channel_id, exc_info=True
            )
        return None

    async def _send(self, channel: Any, text: str, file: disnake.File | None = None) -> Any:
        """The one send path: roles may ping, users, @everyone and @here never."""
        kwargs: dict[str, Any] = {"content": text, "allowed_mentions": ALLOWED_MENTIONS}
        if file is not None:
            kwargs["file"] = file
        return await channel.send(**kwargs)

    # --- publish ------------------------------------------------------------

    def _start_publish(self, message: Any) -> None:
        """Publish in the background: Discord makes a rate limited publish wait (10 per
        hour per channel), which must not hold up the posting loop."""
        if message.channel.type != disnake.ChannelType.news:
            return  # only an announcement channel can be followed
        task = asyncio.create_task(self._publish(message))
        self._publishing.add(task)
        task.add_done_callback(self._publishing.discard)

    async def _publish(self, message: Any) -> None:
        """Never raises; a failure is reported once and not retried."""
        try:
            await asyncio.wait_for(message.publish(), PUBLISH_TIMEOUT_SECONDS)
        except TimeoutError:
            await self._report_publish(message.channel.id, "limit")
        except disnake.Forbidden:
            await self._report_publish(message.channel.id, "forbidden")
        except Exception:
            logger.warning(
                "AnnouncementService: publish of message %s failed", message.id, exc_info=True
            )
            await self._report_publish(message.channel.id, "failed")

    async def _report_publish(self, channel_id: int, reason: str) -> None:
        await self._report(
            ("publish", channel_id, reason),
            texts.announce_publish_problem(channel_id, reason),
            texts.ANNOUNCE_PUBLISH_TODO,
        )

    # --- edit ---------------------------------------------------------------

    async def _update(
        self, event: EventInfo, plan: Plan, post: AnnouncementPost, now: datetime.datetime
    ) -> bool:
        """Edit the post when its text changed. True when the message is up to date."""
        text = await self._render(event, plan, now)
        if text is None:
            return False
        wanted, fallback = await self._picture_for_post(event, post)
        if wanted is not None and wanted != post.poster_id and self._attach_refused(
            post.id, wanted, now
        ):
            wanted = fallback  # refused lately
        if post_digest(text, wanted) == post.digest:
            return True
        attach: dict[str, Any] = {}
        if wanted is not None and wanted != post.poster_id:
            file = await self._checked_file(event, wanted)
            if file is None:
                wanted = fallback
            else:
                attach = {"attachments": [], "file": file}
        if wanted != post.poster_id and not attach:  # wanted is None: remove the picture
            attach = {"attachments": []}
        if post_digest(text, wanted) == post.digest:
            return True
        new = wanted

        async def use_fallback() -> dict[str, Any]:
            """The file was refused: remember it and keep or remove the current picture."""
            nonlocal wanted
            if new is not None:
                self._attach_failed[(post.id, new)] = now
            wanted = fallback
            return {} if fallback == post.poster_id else {"attachments": []}

        if not await self._edit(post, text, use_fallback, **attach):
            return False
        if "file" in attach and wanted == new:
            self._forget_refusals(post.id)
        # Stored right after Discord confirmed: until then the old version is still
        # shown and stays recorded (blockable); the new one is the newest version,
        # whose review stays open anyway.
        if wanted != post.poster_id:
            await ann_db.set_poster(self.db, post.id, wanted)
            if wanted is not None:
                await self._mark_used(wanted)
        await ann_db.set_digest(self.db, post.id, post_digest(text, wanted))
        return True

    async def _strip_final(
        self, event: EventInfo | None, posts: list[AnnouncementPost], canceled: bool
    ) -> None:
        """Remove the picture from final (`ended`) posts of a canceled or deleted event
        (event None), or whose picture is no longer approved. Their text is never
        edited again and they never get a picture added or replaced."""
        for post in posts:
            if post.poster_id is None:
                continue
            if not canceled:
                if self.posters is None or event is None:
                    continue
                try:
                    shown = await self._state(event, post.poster_id)
                except Exception:
                    self._poster_problem(
                        ("state", event.page_id), f"poster state of {event.page_id}"
                    )
                    continue
                self._poster_logged.discard(("state", event.page_id))
                if shown is not None and shown.approved:
                    continue
            try:
                await self._strip(post)
            except Exception:
                logger.exception("AnnouncementService: removing the picture of %s failed", post.id)

    async def _strip(self, post: AnnouncementPost) -> None:
        """Remove the picture of a final post, leaving its text as it is."""
        if post.message_id is None:
            return
        state, channel = await self._resolve_channel(post.channel_id)
        if state == _CHANNEL_GONE:
            await ann_db.set_state(self.db, post.id, GONE)
            return
        if channel is None:
            return
        try:
            await channel.get_partial_message(post.message_id).edit(attachments=[])
        except disnake.NotFound:
            await ann_db.set_state(self.db, post.id, GONE)  # deleted by hand
            return
        except Exception:
            self._poster_problem(("strip", post.id), f"removing the poster from post {post.id}")
            return
        self._poster_logged.discard(("strip", post.id))
        await ann_db.set_poster(self.db, post.id, None)
        await ann_db.set_digest(self.db, post.id, post.digest.split("|poster:")[0])

    async def _cancel(self, post: AnnouncementPost) -> None:
        attach: dict[str, Any] = {} if post.poster_id is None else {"attachments": []}
        if await self._edit(post, texts.ANNOUNCE_CANCELED, None, **attach):
            if post.poster_id is not None:
                await ann_db.set_poster(self.db, post.id, None)
            await ann_db.set_state(self.db, post.id, CANCELED)

    async def _edit(
        self,
        post: AnnouncementPost,
        text: str,
        without_file: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        **attach: Any,
    ) -> bool:
        """Edit the post's message in its own channel. True when edited.

        `attach` is passed on: attachments=[] removes the picture, with file= it is
        replaced; without either the attachment stays as it is. An edit with a file
        that Discord refuses (Forbidden, 400, 413) is a poster problem: logged once,
        and the text is edited again with the attach arguments `without_file` returns
        (keeping or removing the current picture). A server error is no refusal.
        A message or channel that no longer exists marks the post `gone`; other
        failures keep it `posted` for the next tick.
        """
        if post.message_id is None:
            return False
        state, channel = await self._resolve_channel(post.channel_id)
        if state == _CHANNEL_GONE:
            await ann_db.set_state(self.db, post.id, GONE)
            return False
        if channel is None:
            return False
        message = channel.get_partial_message(post.message_id)
        try:
            if "file" in attach:
                try:
                    await message.edit(content=text, allowed_mentions=ALLOWED_MENTIONS, **attach)
                    return True
                except disnake.HTTPException as exc:
                    if not _file_refused(exc):
                        raise
                    self._poster_problem(
                        ("attach", post.channel_id),
                        f"attaching the poster in channel {post.channel_id}",
                    )
                attach = {} if without_file is None else await without_file()
            await message.edit(content=text, allowed_mentions=ALLOWED_MENTIONS, **attach)
        except disnake.NotFound:
            await ann_db.set_state(self.db, post.id, GONE)  # deleted by hand
            return False
        except disnake.Forbidden:
            await self._report_channel(post.channel_id, _FORBIDDEN)
            return False
        except Exception:
            logger.warning(
                "AnnouncementService: edit of message %s failed", post.message_id, exc_info=True
            )
            return False
        return True

    # --- posters ------------------------------------------------------------

    async def _load_poster_settings(self, guild_id: int) -> PosterSettings | None:
        if self.posters is None:
            return None
        try:
            # Only the switches are read here; the intent matters to the reviews alone
            settings = await poster_settings.load(self.db, guild_id, False)
        except Exception:
            self._poster_problem(("settings",), "loading the poster settings")
            self._poster_settings_failed = True
            return None
        self._poster_settings_failed = False
        self._poster_logged.discard(("settings",))
        return settings

    def _posters_on(self) -> bool:
        return self._poster_settings is not None and self._poster_settings.enabled

    def _kind_switch(self, kind: str) -> bool:
        """Whether a post claimed now takes the poster (stored on the post)."""
        settings = self._poster_settings
        if settings is None:
            return False
        return settings.start if kind == START else settings.general

    async def _state(self, event: EventInfo, poster_id: int | None = None) -> PosterState | None:
        """Poster state, asked once per event and version per tick; raises on errors."""
        key = (event.page_id, poster_id)
        if key not in self._states:
            assert self.posters is not None
            self._states[key] = await self.posters.state_for(event, poster_id)
        return self._states[key]

    async def _picture_for_post(
        self, event: EventInfo, post: AnnouncementPost
    ) -> tuple[int | None, int | None]:
        """(wanted, fallback): the version the posted message should show now, and the
        one it shows if a new wanted version cannot be attached: the current picture
        while it is still approved, else none (a blocked picture never stays).

        While the feature is off (or its settings are unreadable) no picture is added
        or replaced, but a shown one that is no longer approved is still removed."""
        if not post.with_poster or self.posters is None:
            return post.poster_id, post.poster_id
        if not self._posters_on():
            if post.poster_id is None:
                return None, None
            try:
                shown = await self._state(event, post.poster_id)
            except Exception:
                self._poster_problem(("state", event.page_id), f"poster state of {event.page_id}")
                return post.poster_id, post.poster_id
            self._poster_logged.discard(("state", event.page_id))
            keep = post.poster_id if shown is not None and shown.approved else None
            return keep, keep
        try:
            latest = await self._state(event)
            shown = None if post.poster_id is None else await self._state(event, post.poster_id)
        except Exception:
            self._poster_problem(("state", event.page_id), f"poster state of {event.page_id}")
            return post.poster_id, post.poster_id
        self._poster_logged.discard(("state", event.page_id))
        fallback = post.poster_id if shown is not None and shown.approved else None
        return picture_for_edit(latest, shown), fallback

    async def _checked_file(
        self, event: EventInfo, poster_id: int, newest: bool = False
    ) -> disnake.File | None:
        """The image of a version that may be attached now: asked again right before the
        send or edit, so a version blocked or closed meanwhile is not attached. With
        `newest` (a new post) it must also still be the event's newest version: one
        superseded since the tick asked (New background) is not attached."""
        assert self.posters is not None
        try:
            state = await self.posters.state_for(event, poster_id)
            if picture_for_new(state) != poster_id:
                return None
            if newest:
                latest = await self.posters.state_for(event)
                if latest is None or latest.id != poster_id:
                    return None
            file = await self.posters.file_for(poster_id)
        except Exception:
            self._poster_problem(("file", poster_id), f"poster {poster_id} for {event.page_id}")
            return None
        self._poster_logged.discard(("file", poster_id))
        return file

    def _attach_refused(self, post_id: int, poster_id: int, now: datetime.datetime) -> bool:
        """True while Discord refused this version for this post less than ATTACH_RETRY ago."""
        since = self._attach_failed.get((post_id, poster_id))
        if since is None:
            return False
        if now - since < ATTACH_RETRY:
            return True
        del self._attach_failed[(post_id, poster_id)]
        return False

    def _forget_refusals(self, post_id: int) -> None:
        """A picture was attached to the post: earlier refusals no longer apply."""
        for key in [k for k in self._attach_failed if k[0] == post_id]:
            del self._attach_failed[key]

    async def _attach_new(
        self, event: EventInfo, post: AnnouncementPost, now: datetime.datetime
    ) -> tuple[int | None, disnake.File | None]:
        """(version, file) for a claimed post, the version stored on it already;
        (None, None) for the text alone. Raises only if a stored version cannot be
        cleared again (the caller releases the claim then)."""
        if not post.with_poster or not self._posters_on():
            return None, None
        try:
            poster_id = picture_for_new(await self._state(event))
        except Exception:
            self._poster_problem(("state", event.page_id), f"poster state of {event.page_id}")
            return None, None
        self._poster_logged.discard(("state", event.page_id))
        if poster_id is None or self._attach_refused(post.id, poster_id, now):
            return None, None
        try:  # stored first: the claimed post makes the version count as shown
            await ann_db.set_poster(self.db, post.id, poster_id)
        except Exception:
            self._poster_problem(("store", post.id), f"storing poster {poster_id}")
            return None, None
        file = await self._checked_file(event, poster_id, newest=True)
        if file is None:
            await ann_db.set_poster(self.db, post.id, None)
            return None, None
        return poster_id, file

    async def _mark_used(self, poster_id: int) -> None:
        """Mark the version's background as used; a failure is only logged."""
        try:
            poster = await db_posters.get_poster(self.db, poster_id)
            if poster is not None:
                await db_posters.mark_background_used(self.db, poster.background_id)
        except Exception:
            self._poster_problem(("used", poster_id), f"marking background of {poster_id}")

    def _poster_problem(self, key: tuple[Any, ...], what: str) -> None:
        """Log a poster failure once per cause; the announcement goes on without it."""
        if key in self._poster_logged:
            return
        self._poster_logged.add(key)
        logger.warning("AnnouncementService: %s failed, poster skipped", what, exc_info=True)

    # --- channel and reports (local copy of the management lineup helpers) -------

    async def _resolve_channel(self, channel_id: int) -> tuple[str, Any]:
        """(state, channel): present with the channel, gone once Discord says it is
        deleted, unknown (channel None) when that cannot be told yet."""
        channel = self.bot.get_channel(channel_id)
        if channel is not None:
            return _PRESENT, channel
        if not self.bot.is_ready():
            return _UNKNOWN, None
        try:
            return _PRESENT, await self.bot.fetch_channel(channel_id)
        except disnake.NotFound:
            return _CHANNEL_GONE, None
        except Exception:
            logger.warning(
                "AnnouncementService: could not look up channel %s", channel_id, exc_info=True
            )
            return _UNKNOWN, None

    async def _report_channel(self, channel_id: int, reason: str) -> None:
        await self._report(
            ("channel", channel_id, reason),
            texts.announce_channel_problem(channel_id, reason),
            texts.ANNOUNCE_CHANNEL_TODO,
        )

    async def _report_template(self, key: tuple[Any, ...], what: str) -> None:
        await self._report(key, what, texts.ANNOUNCE_TEMPLATE_TODO)

    async def _report(self, key: tuple[Any, ...], what: str, todo: str) -> None:
        """One admin log entry per cause per process."""
        if key in self._reported:
            return
        self._reported.add(key)
        logger.warning("AnnouncementService: %s", what)
        if self.log_service is None:
            return
        try:
            await self.log_service.log_attention(texts.LOG_FAILED_TITLE, what, todo)
        except Exception:
            logger.exception("AnnouncementService: admin log entry failed")
