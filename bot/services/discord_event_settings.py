"""Discord scheduled event settings (guild config) and the permission check."""
from dataclasses import dataclass

import asyncpg

from bot.db import config
from bot.notion.models import EventInfo
from bot.services.announcement_template import (
    DEFAULT_TEMPLATES,
    DISCORD_EVENT,
    TemplateCheck,
    check_template,
)

ENABLED_KEY = "discord_events_enabled"
TEMPLATE_KEY = "discord_event_template"
COVER_FONT_KEY = "discord_event_cover_font"


@dataclass(frozen=True)
class DiscordEventSettings:
    enabled: bool
    template: str
    cover_font: str = ""  # font id for the cover picture; "" = the poster title font


async def load(db: asyncpg.Pool, guild_id: int) -> DiscordEventSettings:
    raw_enabled = await config.get_value(db, guild_id, ENABLED_KEY)
    raw_template = await config.get_value(db, guild_id, TEMPLATE_KEY)
    return DiscordEventSettings(
        enabled=(raw_enabled or "").strip().lower() == "true",
        template=raw_template if raw_template and raw_template.strip()
        else DEFAULT_TEMPLATES[DISCORD_EVENT],
        cover_font=(await config.get_value(db, guild_id, COVER_FONT_KEY) or "").strip(),
    )


async def set_enabled(db: asyncpg.Pool, guild_id: int, on: bool) -> None:
    await config.set_value(db, guild_id, ENABLED_KEY, "true" if on else "false")


async def set_cover_font(db: asyncpg.Pool, guild_id: int, font_id: str) -> None:
    """Store the font of the cover pictures; "" goes back to the poster title font."""
    if font_id:
        await config.set_value(db, guild_id, COVER_FONT_KEY, font_id)
    else:
        await config.delete_value(db, guild_id, COVER_FONT_KEY)


async def save_template(
    db: asyncpg.Pool, guild_id: int, text: str, event: EventInfo | None = None
) -> TemplateCheck:
    if not text.strip():
        await config.delete_value(db, guild_id, TEMPLATE_KEY)
        return check_template(DEFAULT_TEMPLATES[DISCORD_EVENT], DISCORD_EVENT, None)
    check = check_template(text, DISCORD_EVENT, None)
    if check.ok and event is not None:
        check = check_template(text, DISCORD_EVENT, event)
    if check.ok:
        await config.set_value(db, guild_id, TEMPLATE_KEY, text)
    return check


def can_manage_events(guild) -> bool:
    """True when the bot may create and edit scheduled events in `guild`."""
    me = getattr(guild, "me", None)
    if me is None:
        return False
    perms = me.guild_permissions
    return bool(perms.manage_events or perms.create_events)
