"""DJ application settings (guild config): switch, channel, review mode and the apply message."""
from dataclasses import dataclass

import asyncpg

from bot.db import config

ENABLED_KEY = "dj_apply_enabled"
CHANNEL_KEY = "dj_apply_channel"
REVIEW_KEY = "dj_apply_review"
MESSAGE_KEY = "dj_apply_message"

REVIEW_RIGHT = "button:dj-application-review"
CLEAR_RIGHT = "button:dj-application-clear"


@dataclass(frozen=True)
class DjApplySettings:
    enabled: bool
    channel_id: int | None
    review: bool  # an admin accepts or declines; off means the role is given at once
    message: tuple[int, int] | None  # (channel id, message id) of the apply message


def _flag(raw: str | None, default: bool) -> bool:
    return default if raw is None else raw.strip().lower() == "true"


def _int(raw: str | None) -> int | None:
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


def _message(raw: str | None) -> tuple[int, int] | None:
    channel, _, message = (raw or "").partition(":")
    channel_id, message_id = _int(channel), _int(message)
    return None if channel_id is None or message_id is None else (channel_id, message_id)


async def load(db: asyncpg.Pool, guild_id: int) -> DjApplySettings:
    return DjApplySettings(
        enabled=_flag(await config.get_value(db, guild_id, ENABLED_KEY), False),
        channel_id=_int(await config.get_value(db, guild_id, CHANNEL_KEY)),
        review=_flag(await config.get_value(db, guild_id, REVIEW_KEY), True),
        message=_message(await config.get_value(db, guild_id, MESSAGE_KEY)),
    )


async def set_enabled(db: asyncpg.Pool, guild_id: int, on: bool) -> None:
    await config.set_value(db, guild_id, ENABLED_KEY, "true" if on else "false")


async def set_channel(db: asyncpg.Pool, guild_id: int, channel_id: int | None) -> None:
    if channel_id is None:
        await config.delete_value(db, guild_id, CHANNEL_KEY)
    else:
        await config.set_value(db, guild_id, CHANNEL_KEY, str(channel_id))


async def set_review(db: asyncpg.Pool, guild_id: int, on: bool) -> None:
    await config.set_value(db, guild_id, REVIEW_KEY, "true" if on else "false")


async def set_message(db: asyncpg.Pool, guild_id: int, channel_id: int, message_id: int) -> None:
    await config.set_value(db, guild_id, MESSAGE_KEY, f"{channel_id}:{message_id}")


async def clear_message(db: asyncpg.Pool, guild_id: int) -> None:
    await config.delete_value(db, guild_id, MESSAGE_KEY)
