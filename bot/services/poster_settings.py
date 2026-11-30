"""Event poster settings (guild config) and the requirements of the feature."""
from dataclasses import dataclass
from typing import Any

import asyncpg

from bot.db import config
from bot.services.announcement_settings import ANNOUNCE_CHANNEL_KEY
from bot.services.announcement_template import GENERAL, START
from bot.services.management_lineup import MANAGEMENT_CHANNEL_KEY
from bot.ui import texts

POSTER_ENABLED_KEY = "poster_enabled"
POSTER_CHANNEL_KEY = "poster_channel"
POSTER_GENERAL_KEY = "announcement_general_poster"
POSTER_START_KEY = "announcement_start_poster"

_KIND_KEYS = {GENERAL: POSTER_GENERAL_KEY, START: POSTER_START_KEY}

_POSTER_CHANNEL_PERMISSIONS = (
    ("view_channel", "View Channel"),
    ("read_message_history", "Read Message History"),
)
_MANAGEMENT_CHANNEL_PERMISSIONS = (
    ("view_channel", "View Channel"),
    ("send_messages", "Send Messages"),
    ("embed_links", "Embed Links"),
    ("attach_files", "Attach Files"),
)
_ANNOUNCEMENT_CHANNEL_PERMISSIONS = (
    ("send_messages", "Send Messages"),
    ("attach_files", "Attach Files"),
)


@dataclass(frozen=True)
class PosterSettings:
    enabled: bool
    channel_id: int | None
    general: bool  # attach the poster to general announcements
    start: bool  # attach the poster to start announcements
    intent: bool  # the bot runs with the Message Content Intent


def _flag(raw: str | None, default: bool) -> bool:
    return default if raw is None else raw.strip().lower() == "true"


def _int(raw: str | None) -> int | None:
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


async def _set_flag(db: asyncpg.Pool, guild_id: int, key: str, on: bool) -> None:
    await config.set_value(db, guild_id, key, "true" if on else "false")


async def load(db: asyncpg.Pool, guild_id: int, intent: bool) -> PosterSettings:
    async def value(key: str) -> str | None:
        return await config.get_value(db, guild_id, key)

    return PosterSettings(
        enabled=_flag(await value(POSTER_ENABLED_KEY), False),
        channel_id=_int(await value(POSTER_CHANNEL_KEY)),
        general=_flag(await value(POSTER_GENERAL_KEY), True),
        start=_flag(await value(POSTER_START_KEY), True),
        intent=intent,
    )


async def set_enabled(db: asyncpg.Pool, guild_id: int, on: bool) -> None:
    await _set_flag(db, guild_id, POSTER_ENABLED_KEY, on)


async def set_channel(db: asyncpg.Pool, guild_id: int, channel_id: int | None) -> None:
    if channel_id is None:
        await config.delete_value(db, guild_id, POSTER_CHANNEL_KEY)
    else:
        await config.set_value(db, guild_id, POSTER_CHANNEL_KEY, str(channel_id))


async def set_kind(db: asyncpg.Pool, guild_id: int, kind: str, on: bool) -> None:
    """Switch attaching the poster for one announcement kind ("general" or "start")."""
    if kind not in _KIND_KEYS:
        raise ValueError(f"Unknown announcement kind: {kind!r}")
    await _set_flag(db, guild_id, _KIND_KEYS[kind], on)


def _missing_permissions(
    channel: Any, me: Any, required: tuple[tuple[str, str], ...]
) -> list[str]:
    perms = channel.permissions_for(me)
    return [
        texts.poster_missing_permission(label, channel.name)
        for attr, label in required
        if not getattr(perms, attr, False)
    ]


def can_read_images(channel: Any, me: Any) -> bool:
    """True if the bot may read the history of the poster image channel."""
    return not _missing_permissions(channel, me, _POSTER_CHANNEL_PERMISSIONS)


def requirements(
    guild: Any,
    settings: PosterSettings,
    management_id: int | None,
    announce_id: int | None,
) -> list[str]:
    """One sentence per unmet requirement for the given channel ids; empty if posters can work.

    A channel that no longer exists counts as not set. The announcement channel is
    optional and checked only when it is set and exists.
    """
    management = None if management_id is None else guild.get_channel(management_id)
    posters = None if settings.channel_id is None else guild.get_channel(settings.channel_id)
    announce = None if announce_id is None else guild.get_channel(announce_id)

    missing: list[str] = []
    if management is None:
        missing.append(texts.POSTER_MISSING_MANAGEMENT_CHANNEL)
    if posters is None:
        missing.append(texts.POSTER_MISSING_CHANNEL)
    if not settings.intent:
        missing.append(texts.POSTER_MISSING_INTENT)
    if posters is not None:
        missing += _missing_permissions(posters, guild.me, _POSTER_CHANNEL_PERMISSIONS)
    if management is not None:
        missing += _missing_permissions(management, guild.me, _MANAGEMENT_CHANNEL_PERMISSIONS)
    if announce is not None:
        missing += _missing_permissions(announce, guild.me, _ANNOUNCEMENT_CHANNEL_PERMISSIONS)
    return list(dict.fromkeys(missing))  # one channel may serve two purposes


async def missing_requirements(
    db: asyncpg.Pool, guild: Any, settings: PosterSettings
) -> list[str]:
    """`requirements` for the stored management and announcement channels."""
    management_id = _int(await config.get_value(db, guild.id, MANAGEMENT_CHANNEL_KEY))
    announce_id = _int(await config.get_value(db, guild.id, ANNOUNCE_CHANNEL_KEY))
    return requirements(guild, settings, management_id, announce_id)
