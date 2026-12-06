"""Admin history recorder: the one choke point that writes history entries.

Callers record after a change succeeded. ``record`` and ``sweep`` never raise: a failure
is logged to the process log and the action that called it still succeeds. Secrets and
file contents are the caller's responsibility: they pass only that something changed.
"""

from __future__ import annotations

import datetime
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from bot.db import history as db_history
from bot.services.history_actions import ACTIONS

logger = logging.getLogger(__name__)

RETENTION_DAYS = 92
VALUE_LIMIT = 120
SUMMARY_LIMIT = 300  # a long or non-text summary must not fail the insert
_DOTS = "..."


@dataclass(frozen=True)
class Actor:
    kind: Literal["admin", "owner"]
    user_id: int | None
    name: str


OWNER = Actor("owner", None, "Owner")


def actor_from(user: Any) -> Actor:
    """The actor for a Discord user or member: its id and display name at this time."""
    return Actor("admin", user.id, user.display_name)


async def record_for_user(ctx: Any, user: Any, action: str, summary: str, **kw: Any) -> None:
    """Record an action done by a Discord user or member through ``ctx.record_history``.

    Values left as None are not passed. Never raises: a history failure must not change
    the result of the action that called it.
    """
    try:
        values = {k: v for k, v in kw.items() if v is not None}
        await ctx.record_history(actor_from(user), action, summary, **values)
    except Exception:
        logger.exception("History: recording %r failed", action)


async def read_quietly[T](read: Callable[[], Awaitable[T]]) -> T | None:
    """A value read only for a history entry (an old value), or None when it cannot be
    read: such a read must never make the action itself fail."""
    try:
        return await read()
    except Exception:
        logger.warning("History: could not read a value for the entry", exc_info=True)
        return None


def channel_text(guild: Any, channel_id: int | None) -> str:
    """`#name` of a channel for the history, "none" for no channel, `#<id>` if it is gone."""
    if channel_id is None:
        return "none"
    channel = guild.get_channel(channel_id) if guild is not None else None
    name = getattr(channel, "name", None)
    return f"#{name}" if name else f"#{channel_id}"


class Reply(str):
    """A reply text of a review service that also says what the action was done to.

    ``subject`` is set only when the action was really done (a vote stored, a decision
    made): the view that shows the reply then records it. A refusal or a failure is a plain
    text without a subject, so nothing is recorded. It behaves as the text everywhere else.
    """

    subject: str | None

    def __new__(cls, text: str, subject: str | None = None) -> Reply:
        obj = super().__new__(cls, text)
        obj.subject = subject
        return obj


def shorten(value: object | None, limit: int = VALUE_LIMIT) -> str | None:
    """One line, stripped, never longer than ``limit``; a cut value ends with "..."."""
    if value is None:
        return None
    text = " ".join(str(value).replace("\r\n", "\n").replace("\r", "\n").split("\n")).strip()
    if len(text) <= limit:
        return text
    if limit <= len(_DOTS):
        return _DOTS[:limit]
    return text[: limit - len(_DOTS)].rstrip() + _DOTS


class HistoryService:
    def __init__(self, db: Any, guild_id: Callable[[], int | None]) -> None:
        self._db = db
        self._guild_id = guild_id

    async def record(
        self,
        actor: Actor,
        action: str,
        summary: str,
        *,
        old: object | None = None,
        new: object | None = None,
        count: int | None = None,
    ) -> None:
        """Store one entry for a change that happened. Never raises."""
        try:
            entry = ACTIONS.get(action)
            if entry is None:
                logger.error("History: unknown action %r, nothing recorded", action)
                return
            if entry.exempt is not None:
                logger.error(
                    "History: action %r is exempt (%s), nothing recorded", action, entry.exempt
                )
                return
            guild_id = self._guild_id()
            if guild_id is None:
                logger.warning("History: no server yet, %r not recorded", action)
                return
            await db_history.insert(
                self._db,
                guild_id=guild_id,
                actor_kind=actor.kind,
                actor_id=actor.user_id,
                actor_name=actor.name,
                area=entry.area,
                action=action,
                summary=shorten(summary, SUMMARY_LIMIT) or "",
                old_value=shorten(old),
                new_value=shorten(new),
                count=count,
            )
        except Exception:
            logger.exception("History: recording %r failed", action)

    async def sweep(self, now: datetime.datetime | None = None) -> int:
        """Delete entries older than RETENTION_DAYS; returns how many. Never raises."""
        try:
            now = now if now is not None else datetime.datetime.now(datetime.UTC)
            cutoff = now - datetime.timedelta(days=RETENTION_DAYS)
            deleted = await db_history.delete_older_than(self._db, cutoff)
        except Exception:
            logger.exception("History: the retention sweep failed")
            return 0
        if deleted:
            logger.info("History: deleted %d entries older than %d days", deleted, RETENTION_DAYS)
        return deleted
