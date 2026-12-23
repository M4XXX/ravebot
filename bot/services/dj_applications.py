"""DJ applications: members apply with the Apply as DJ button, admins accept or decline.

A press of Apply (see `apply`) either grants the DJ role at once (review off) or opens
one application and posts one review message in the DJ management channel. With the text
setting on (review only) the button first opens a popup, see `wants_text`. The
partial unique index of `dj_applications` allows one open or declined row per member,
so parallel presses and restarts never open a second application: the loser of the
race gets created False and the "in review" reply.

The first Accept or Decline decides (no votes). An approval is stored only after the
role was given; a refused role keeps the application open with the reason in the
review message and an admin log entry. The DJ role starts the onboarding through the
existing role handler (bot/cogs/onboarding.py), so nothing else happens here.

Every public method returns the private reply text or None and never raises.
"""
import asyncio
import logging
from typing import Any

import disnake

from bot.db import config as db_config
from bot.db import dj_applications as db_apps
from bot.db.dj_applications import APPROVED, CLOSED, DECLINED, OPEN, Application
from bot.guild import home_guild
from bot.services import activation, dj_apply_settings, roles
from bot.services.announcement_template import fit_text
from bot.services.dj_apply_settings import (
    ANSWER_LABELS,
    CLEAR_RIGHT,
    QUESTIONS,
    REVIEW_RIGHT,
    DjApplySettings,
)
from bot.services.dj_validation import clean_text
from bot.services.history import Reply
from bot.services.management_lineup import MANAGEMENT_CHANNEL_KEY
from bot.ui import texts

logger = logging.getLogger(__name__)

_NO_MENTIONS = disnake.AllowedMentions.none()
_KEEP = object()  # edit: leave the view as it is


def _name(member: Any) -> str | None:
    return getattr(member, "display_name", None) or getattr(member, "name", None)


def _clean_answers(answers: dict[str, str]) -> dict[str, str] | None:
    """Every question with its answer as storable text; None when one is empty."""
    out: dict[str, str] = {}
    for question in QUESTIONS:
        lines = [clean_text(line) for line in (answers.get(question.key) or "").splitlines()]
        text = "\n".join(line for line in lines if line)[: question.max_length].strip()
        if not text or (question.choices and text not in question.choices):
            return None
        out[question.key] = text
    return out


def _answers_embed(answers: dict[str, str]) -> disnake.Embed:
    embed = disnake.Embed()
    for key, label in ANSWER_LABELS:
        if text := answers.get(key):
            embed.add_field(label, fit_text(texts.escape_text(text), 1024), inline=False)
    return embed


_ROLE_KEY: tuple[Any, ...] = ("role",)


class DjApplicationService:
    def __init__(
        self,
        ctx: Any,
        bot: Any,
        review_view: Any,
        apply_view: Any,
        clear_view: Any,
    ) -> None:
        self.ctx = ctx
        self.bot = bot
        self.review_view = review_view  # Accept and Decline
        self.apply_view = apply_view  # Apply as DJ
        self.clear_view = clear_view  # Clear decline, on a declined review
        # One decision at a time: the role is given before the approval is stored, so
        # an Accept and a Decline must not run side by side.
        self._decide_lock = asyncio.Lock()
        self._reconcile_lock = asyncio.Lock()
        self._sync_lock = asyncio.Lock()
        self._reported: set[tuple[Any, ...]] = set()
        # Review messages sent whose id could not be stored: stored on the next pass
        # instead of sending the review again.
        self._unsaved: dict[int, tuple[int, int]] = {}

    @property
    def db(self) -> Any:
        return self.ctx.db

    def _guild(self) -> Any:
        return home_guild(self.bot)

    # --- settings -----------------------------------------------------------------------

    async def _management_channel(self, guild_id: int) -> int | None:
        value = await db_config.get_value(self.db, guild_id, MANAGEMENT_CHANNEL_KEY)
        try:
            return int(value) if value else None
        except ValueError:
            return None

    async def _available(self, guild: Any, settings: DjApplySettings) -> Any | None:
        """The DJ role when new applications can be taken, else None."""
        if not settings.enabled or settings.channel_id is None:
            return None
        if settings.review and await self._management_channel(guild.id) is None:
            return None
        return await roles.get_dj_role(self.db, guild)

    # --- apply ----------------------------------------------------------------------------

    async def wants_text(self, member: Any) -> bool:
        """True when this member has to fill in the popup before applying. Never raises;
        in doubt False, then `apply` answers why it does not work."""
        try:
            guild = self._guild()
            if guild is None or getattr(member.guild, "id", None) != guild.id:
                return False
            settings = await dj_apply_settings.load(self.db, guild.id)
            if not (settings.text and settings.review):
                return False
            if not await activation.bot_is_active(self.bot, self.db):
                return False
            role = await self._available(guild, settings)
            if role is None or role in member.roles:
                return False
            return await db_apps.active_for(self.db, guild.id, member.id) is None
        except Exception:
            logger.exception("DjApplicationService: form check of %s failed", member.id)
            return False

    async def apply(self, member: Any, answers: dict[str, str] | None = None) -> str:
        """A press of Apply as DJ, or its submitted popup with ``answers`` (question key ->
        text); returns the private reply. Never raises."""
        if getattr(self.ctx, "maintenance", None):
            return texts.MAINTENANCE
        try:
            if not await activation.bot_is_active(self.bot, self.db):
                return texts.DJ_APPLY_IDLE
            return await self._apply(member, answers)
        except Exception:
            logger.exception("DjApplicationService: apply of %s failed", member.id)
            return texts.DJ_APPLY_FAILED

    async def _apply(self, member: Any, answers: dict[str, str] | None) -> str:
        guild = self._guild()
        if guild is None or getattr(member.guild, "id", None) != guild.id:
            return texts.DJ_APPLY_UNAVAILABLE
        settings = await dj_apply_settings.load(self.db, guild.id)
        role = await self._available(guild, settings)
        if role is None:
            return texts.DJ_APPLY_UNAVAILABLE
        active = await db_apps.active_for(self.db, guild.id, member.id)
        if role in member.roles:
            if active is not None and active.status == OPEN:
                await self._close(active, texts.DJ_REVIEW_STATUS_ALREADY_DJ, member)
            return texts.DJ_APPLY_ALREADY_DJ
        if active is not None:
            return self._blocked_reply(active)
        if not settings.review:
            reason = await self._grant(member, role, "DJ application (no review)")
            if reason is not None:
                await self._report_role(member.id, reason)
                return texts.DJ_APPLY_ROLE_FAILED
            await self._notice(texts.log_dj_apply_granted(member.id))
            return texts.DJ_APPLY_ROLE_GIVEN
        if answers is None and settings.text:  # switched on after the press was checked
            return texts.DJ_APPLY_FORM_NEEDED
        cleaned = _clean_answers(answers) if answers is not None else {}
        if cleaned is None:
            return texts.DJ_APPLY_FORM_EMPTY
        app, created = await db_apps.open_application(self.db, guild.id, member.id, cleaned)
        if not created:  # a parallel press won the race, or a decline came in between
            return self._blocked_reply(app)
        await self._post_review(app, _name(member))
        return texts.DJ_APPLY_IN_REVIEW

    @staticmethod
    def _blocked_reply(app: Application) -> str:
        return texts.DJ_APPLY_DECLINED if app.status == DECLINED else texts.DJ_APPLY_IN_REVIEW

    async def _grant(self, member: Any, role: Any, reason: str) -> str | None:
        """Give the DJ role; None when it worked, else the reason it did not."""
        try:
            await member.add_roles(role, reason=reason)
        except disnake.Forbidden:
            return texts.DJ_ROLE_FORBIDDEN
        except disnake.HTTPException:
            logger.warning("DjApplicationService: giving the DJ role failed", exc_info=True)
            return texts.DJ_ROLE_HTTP_ERROR
        self._reported.discard(_ROLE_KEY)
        return None

    # --- decisions ------------------------------------------------------------------------

    def _denied(self, admin_id: int) -> str:
        """A blocked admin sees the right text, anyone else the admins-only one."""
        return texts.RIGHT_DENIED if self.ctx.is_admin(admin_id) else texts.DJ_REVIEW_ADMINS_ONLY

    async def decide(self, message_id: int, admin_id: int, accept: bool) -> str:
        """Accept or Decline on a review message; returns the private reply. Never raises."""
        if not self.ctx.can(admin_id, REVIEW_RIGHT):
            return self._denied(admin_id)
        if getattr(self.ctx, "maintenance", None):
            return texts.MAINTENANCE
        try:
            async with self._decide_lock:
                app = await db_apps.by_message(self.db, message_id)
                if app is None:
                    return texts.DJ_REVIEW_UNKNOWN
                if app.user_id == admin_id:
                    return texts.DJ_REVIEW_OWN
                if app.status != OPEN:
                    return texts.DJ_REVIEW_ALREADY_DECIDED
                if accept:
                    return await self._accept(app, admin_id)
                if not await db_apps.decide(self.db, app.id, DECLINED, admin_id):
                    return texts.DJ_REVIEW_ALREADY_DECIDED
                await self._edit_review(
                    app, None, texts.dj_review_declined(admin_id), self.clear_view
                )
                return Reply(texts.DJ_REVIEW_DECLINED_REPLY, self._applicant(app))
        except Exception:
            logger.exception("DjApplicationService: decision on message %s failed", message_id)
            return texts.DJ_APPLY_FAILED

    async def _member(self, guild: Any, user_id: int) -> tuple[Any | None, bool]:
        """(member, left): left is True only when Discord says the member is gone."""
        member = guild.get_member(user_id)
        if member is not None:
            return member, False
        try:
            return await guild.fetch_member(user_id), False
        except disnake.NotFound:
            return None, True
        except Exception:
            logger.warning("DjApplicationService: member %s lookup failed", user_id, exc_info=True)
            return None, False

    async def _accept(self, app: Application, admin_id: int) -> str:
        guild = self._guild()
        if guild is None:
            return await self._role_failed(app, None, texts.DJ_ROLE_MEMBER_UNKNOWN)
        member, left = await self._member(guild, app.user_id)
        if left:
            await self._close(app, texts.DJ_REVIEW_STATUS_LEFT, None)
            return texts.DJ_REVIEW_LEFT_REPLY
        if member is None:
            return await self._role_failed(app, None, texts.DJ_ROLE_MEMBER_UNKNOWN)
        role = await roles.get_dj_role(self.db, guild)
        if role is None:
            return await self._role_failed(app, member, texts.DJ_ROLE_NOT_SET)
        if role in member.roles:
            await self._close(app, texts.DJ_REVIEW_STATUS_ALREADY_DJ, member)
            return texts.DJ_REVIEW_ALREADY_DJ_REPLY
        admin = guild.get_member(admin_id)
        by = _name(admin) or str(admin_id)
        reason = await self._grant(member, role, f"DJ application accepted by {by}")
        if reason is not None:
            return await self._role_failed(app, member, reason)
        if not await db_apps.decide(self.db, app.id, APPROVED, admin_id):
            # Closed meanwhile (an Apply press or reconcile saw the role): already a DJ
            now = await db_apps.get(self.db, app.id)
            if now is not None and now.status == CLOSED:
                return texts.DJ_REVIEW_ALREADY_DJ_REPLY
            return texts.DJ_REVIEW_ALREADY_DECIDED
        await self._edit_review(app, _name(member), texts.dj_review_accepted(admin_id), None)
        return Reply(
            texts.dj_review_accepted_reply(app.user_id), _name(member) or self._applicant(app)
        )

    def _applicant(self, app: Application) -> str:
        """The applicant's name for the history, "user <id>" when the member is not known."""
        guild = self._guild()
        member = guild.get_member(app.user_id) if guild is not None else None
        return _name(member) or f"user {app.user_id}"

    async def _role_failed(self, app: Application, member: Any, reason: str) -> str:
        """The role could not be given: the review stays open and shows why."""
        await self._edit_review(
            app, _name(member), texts.dj_review_role_failed(reason), self.review_view
        )
        await self._report_role(app.user_id, reason)
        return texts.DJ_REVIEW_ROLE_FAILED_REPLY

    # --- clearing a decline ---------------------------------------------------------------

    async def clear(self, message_id: int, admin_id: int) -> str:
        """Clear decline on a review message. Never raises."""
        return await self._clear_checked(admin_id, lambda: db_apps.by_message(self.db, message_id))

    async def clear_by_id(self, application_id: int, admin_id: int) -> str:
        """Clear a decline by application id (with the right check). Never raises."""
        return await self._clear_checked(admin_id, lambda: db_apps.get(self.db, application_id))

    async def clear_from_page(self, application_id: int) -> str:
        """Clear a decline from the owner-only admin page: no right check, logged."""
        if getattr(self.ctx, "maintenance", None):
            return texts.MAINTENANCE
        try:
            app = await db_apps.get(self.db, application_id)
            reply = await self._clear(app, None)
            if reply == texts.DJ_REVIEW_CLEARED_REPLY and app is not None:
                await self._notice(texts.log_dj_apply_cleared(app.user_id))
            return reply
        except Exception:
            logger.exception("DjApplicationService: clearing %s failed", application_id)
            return texts.DJ_APPLY_FAILED

    async def _clear_checked(self, admin_id: int, find: Any) -> str:
        if not self.ctx.can(admin_id, CLEAR_RIGHT):
            return self._denied(admin_id)
        if getattr(self.ctx, "maintenance", None):
            return texts.MAINTENANCE
        try:
            app = await find()
            if app is not None and app.user_id == admin_id:
                return texts.DJ_REVIEW_OWN_CLEAR
            return await self._clear(app, admin_id)
        except Exception:
            logger.exception("DjApplicationService: clearing a decline failed")
            return texts.DJ_APPLY_FAILED

    async def _clear(self, app: Application | None, admin_id: int | None) -> str:
        if app is None:
            return texts.DJ_REVIEW_UNKNOWN
        if app.status != DECLINED or not await db_apps.close(self.db, app.id, DECLINED):
            return texts.DJ_REVIEW_NOT_DECLINED
        guild = self._guild()
        member = guild.get_member(app.user_id) if guild is not None else None
        await self._edit_review(app, _name(member), texts.dj_review_cleared(admin_id), None)
        return Reply(texts.DJ_REVIEW_CLEARED_REPLY, _name(member) or f"user {app.user_id}")

    # --- members leaving ------------------------------------------------------------------

    async def member_left(self, member: Any) -> None:
        """Listener: an open application of a member who left closes. A decline stays."""
        try:
            guild = self._guild()
            if guild is None or getattr(member.guild, "id", None) != guild.id:
                return
            app = await db_apps.active_for(self.db, guild.id, member.id)
            if app is not None and app.status == OPEN:
                await self._close(app, texts.DJ_REVIEW_STATUS_LEFT, member)
        except Exception:
            logger.exception("DjApplicationService: closing for a member who left failed")

    async def _close(self, app: Application, status: str, member: Any) -> None:
        """Close an open application and show why on its review message."""
        if await db_apps.close(self.db, app.id, OPEN):
            await self._edit_review(app, _name(member), status, None)

    # --- review messages ------------------------------------------------------------------

    async def _channel(self, channel_id: int) -> tuple[Any | None, bool]:
        """(channel, gone): gone is True only when Discord says the channel is deleted."""
        channel = self.bot.get_channel(channel_id)
        if channel is not None:
            return channel, False
        if not self.bot.is_ready():
            return None, False
        try:
            return await self.bot.fetch_channel(channel_id), False
        except disnake.NotFound:
            return None, True
        except Exception:
            logger.warning("DjApplicationService: channel %s lookup failed", channel_id)
            return None, False

    async def _post_review(self, app: Application, name: str | None) -> None:
        """Post the review message of an open application. Never raises; a failure
        leaves the row without a message, so the next reconcile posts it."""
        try:
            unsaved = self._unsaved.get(app.id)
            if unsaved is not None:  # sent before, only the id is missing
                await db_apps.set_review_message(self.db, app.id, *unsaved)
                self._unsaved.pop(app.id, None)
                return
            channel_id = await self._management_channel(app.guild_id)
            if channel_id is None:
                return
            channel, gone = await self._channel(channel_id)
            if channel is None:
                if gone:
                    await self._report_channel(channel_id, "review")
                return
            # Later edits change only the text and the buttons, so the answers stay.
            answers = {"embed": _answers_embed(app.answers)} if app.answers else {}
            try:
                message = await channel.send(
                    content=texts.dj_review_text(app.user_id, name),
                    view=self.review_view,
                    allowed_mentions=_NO_MENTIONS,
                    **answers,
                )
            except disnake.Forbidden:
                await self._report_channel(channel_id, "review")
                return
            self._reported.discard(("channel", channel_id, "review"))
            self._unsaved[app.id] = (channel.id, message.id)
            await db_apps.set_review_message(self.db, app.id, channel.id, message.id)
            self._unsaved.pop(app.id, None)
        except Exception:
            logger.exception("DjApplicationService: posting the review of %s failed", app.id)

    async def _edit_review(
        self, app: Application, name: str | None, status: str, view: Any = _KEEP
    ) -> None:
        """Show `status` on the review message; best effort, never raises."""
        if app.review_channel_id is None or app.review_message_id is None:
            return
        try:
            channel, _ = await self._channel(app.review_channel_id)
            if channel is None:
                return
            kwargs: dict[str, Any] = {
                "content": texts.dj_review_text(app.user_id, name, status),
                "allowed_mentions": _NO_MENTIONS,
            }
            if view is not _KEEP:
                kwargs["view"] = view
            await channel.get_partial_message(app.review_message_id).edit(**kwargs)
        except disnake.NotFound:
            pass  # deleted by hand: an open one is posted again by reconcile
        except Exception:
            logger.warning(
                "DjApplicationService: editing the review of %s failed", app.id, exc_info=True
            )

    async def _message_exists(self, channel_id: int, message_id: int) -> bool:
        """False only when Discord says the message or its channel is deleted."""
        channel, gone = await self._channel(channel_id)
        if channel is None:
            return not gone
        try:
            await channel.fetch_message(message_id)
        except disnake.NotFound:
            return False
        except Exception:
            logger.warning("DjApplicationService: checking message %s failed", message_id)
        return True

    async def reconcile(self) -> None:
        """Post missing review messages of open applications and close the ones of
        members who left or got the role by hand. Never raises."""
        try:
            async with self._reconcile_lock:
                guild = self._guild()
                if guild is None or getattr(self.ctx, "maintenance", None):
                    return
                if not await activation.bot_is_active(self.bot, self.db):
                    return
                role = await roles.get_dj_role(self.db, guild)
                cache_ready = getattr(guild, "chunked", False) is True
                for app in await db_apps.list_open(self.db, guild.id):
                    await self._reconcile_one(guild, app, role, cache_ready)
        except Exception:
            logger.exception("DjApplicationService: reconcile failed")

    async def _reconcile_one(
        self, guild: Any, app: Application, role: Any, cache_ready: bool
    ) -> None:
        member = guild.get_member(app.user_id)
        if member is None and cache_ready:
            await self._close(app, texts.DJ_REVIEW_STATUS_LEFT, None)
            return
        if member is not None and role is not None and role in member.roles:
            await self._close(app, texts.DJ_REVIEW_STATUS_ALREADY_DJ, member)
            return
        if app.review_channel_id is not None and app.review_message_id is not None:
            if await self._message_exists(app.review_channel_id, app.review_message_id):
                return
        await self._post_review(app, _name(member))

    # --- the Apply message ----------------------------------------------------------------

    async def sync_apply_message(self) -> None:
        """Make the Apply message match the settings. Never raises."""
        try:
            async with self._sync_lock:
                guild = self._guild()
                if guild is None or getattr(self.ctx, "maintenance", None):
                    return
                settings = await dj_apply_settings.load(self.db, guild.id)
                wanted = (
                    await activation.bot_is_active(self.bot, self.db)
                    and await self._available(guild, settings) is not None
                )
                current = settings.message
                if wanted and settings.channel_id is not None:
                    if current is not None and current[0] == settings.channel_id:
                        if await self._message_exists(*current):
                            return
                    elif current is not None:
                        await self._delete(*current)
                    await self._post_apply(guild.id, settings.channel_id)
                elif current is not None:
                    await self._delete(*current)
                    await dj_apply_settings.clear_message(self.db, guild.id)
        except Exception:
            logger.exception("DjApplicationService: syncing the Apply message failed")

    async def _post_apply(self, guild_id: int, channel_id: int) -> None:
        channel, _ = await self._channel(channel_id)
        message = None
        if channel is not None:
            try:
                message = await channel.send(
                    content=texts.DJ_APPLY_MESSAGE,
                    view=self.apply_view,
                    allowed_mentions=_NO_MENTIONS,
                )
            except Exception:
                logger.warning("DjApplicationService: posting the Apply message failed")
        if channel is None or message is None:
            await dj_apply_settings.clear_message(self.db, guild_id)
            await self._report_channel(channel_id, "apply")
            return
        self._reported.discard(("channel", channel_id, "apply"))
        await dj_apply_settings.set_message(self.db, guild_id, channel.id, message.id)

    async def _delete(self, channel_id: int, message_id: int) -> None:
        """Delete a message, best effort."""
        try:
            channel, _ = await self._channel(channel_id)
            if channel is not None:
                await channel.get_partial_message(message_id).delete()
        except Exception:
            logger.info("DjApplicationService: old Apply message %s not deleted", message_id)

    async def on_raw_message_delete(self, payload: Any) -> None:
        """Listener adapter for on_raw_message_delete."""
        await self.on_messages_deleted(payload.channel_id, [payload.message_id])

    async def on_raw_bulk_message_delete(self, payload: Any) -> None:
        """Listener adapter for on_raw_bulk_message_delete."""
        await self.on_messages_deleted(payload.channel_id, list(payload.message_ids))

    async def on_messages_deleted(self, channel_id: int, message_ids: list[int]) -> None:
        """Listener (single and bulk raw deletes): a deleted Apply message is posted
        again, a deleted review of an open application too. Deletes in any other
        channel than the application or management channel are ignored. Never raises."""
        try:
            guild = self._guild()
            if guild is None:
                return
            settings = await dj_apply_settings.load(self.db, guild.id)
            watched = {
                settings.channel_id,
                settings.message[0] if settings.message is not None else None,
                await self._management_channel(guild.id),
            }
            if channel_id not in watched:
                return
            if settings.message is not None and settings.message[1] in message_ids:
                await self.sync_apply_message()
            for message_id in message_ids:
                app = await db_apps.by_message(self.db, message_id)
                if app is not None and app.status == OPEN:
                    await self.reconcile()
                    return
        except Exception:
            logger.exception("DjApplicationService: handling deleted messages failed")

    # --- admin log ------------------------------------------------------------------------

    async def _notice(self, what: str) -> None:
        log = getattr(self.ctx, "log_service", None)
        if log is None:
            return
        try:
            await log.log_notice(texts.LOG_DJ_APPLY_TITLE, what)
        except Exception:
            logger.exception("DjApplicationService: admin log entry failed")

    async def _attention(self, what: str, todo: str) -> None:
        log = getattr(self.ctx, "log_service", None)
        if log is None:
            return
        try:
            await log.log_attention(texts.LOG_DJ_APPLY_ROLE_FAILED_TITLE, what, todo)
        except Exception:
            logger.exception("DjApplicationService: admin log entry failed")

    async def _report_role(self, user_id: int, reason: str) -> None:
        """One admin log entry while the role cannot be given; a working grant resets it."""
        if _ROLE_KEY in self._reported:
            return
        self._reported.add(_ROLE_KEY)
        await self._attention(
            texts.log_dj_apply_role_failed(user_id, reason), texts.LOG_DJ_APPLY_ROLE_FAILED_TODO
        )

    async def _report_channel(self, channel_id: int, what: str) -> None:
        """One admin log entry per channel and message kind until a post works."""
        key = ("channel", channel_id, what)
        if key in self._reported:
            return
        self._reported.add(key)
        label = texts.DJ_APPLY_MESSAGE_LABEL if what == "apply" else texts.DJ_REVIEW_LABEL
        log = getattr(self.ctx, "log_service", None)
        if log is None:
            return
        try:
            await log.log_attention(
                texts.LOG_FAILED_TITLE,
                texts.dj_apply_channel_problem(channel_id, label),
                texts.LOG_DJ_APPLY_CHANNEL_TODO,
            )
        except Exception:
            logger.exception("DjApplicationService: admin log entry failed")
