"""Event names: the default name of the schedule and the event ID built from a name.

An event ID is the date and the name (`2026-12-26 Rave Night`), so it stays unique and
names can repeat. `texts.event_name` gives the name back. An event without its own name
(`name_by_hand` false) carries the default name.
"""
import datetime

from bot.db.config import get_value, set_value
from bot.db.types import Executor
from bot.ui.texts import PROJECTED_EVENT_NAME

NAME_KEY = "default_event_name"
FALLBACK_NAME = PROJECTED_EVENT_NAME


def dated_id(day: datetime.date, name: str) -> str:
    return f"{day.isoformat()} {name}"


async def default_name(db: Executor, guild_id: int) -> str:
    return (await get_value(db, guild_id, NAME_KEY) or "").strip() or FALLBACK_NAME


async def default_name_without_bot(db: Executor) -> str:
    """The default name for code that has no bot (Notion intake, import)."""
    value = await db.fetchval(
        "SELECT value FROM config WHERE key = $1 AND coalesce(value, '') <> ''"
        " ORDER BY guild_id LIMIT 1",
        NAME_KEY,
    )
    return value.strip() if isinstance(value, str) and value.strip() else FALLBACK_NAME


async def set_default_name(db: Executor, guild_id: int, name: str | None) -> None:
    """Store the (cleaned) default name; None goes back to the built-in one."""
    await set_value(db, guild_id, NAME_KEY, name or "")
