"""Data and settings of the Poster page of the admin page.

The first server is the only one the bot serves (as for the announcements page).
"""
import logging
from dataclasses import dataclass
from typing import Any

import disnake

from bot.context import BotContext
from bot.db import events as db_events
from bot.db import posters as db_posters
from bot.db.posters import AssetInfo
from bot.notion.models import EventInfo
from bot.poster.fonts import BUILTIN_IDS
from bot.poster.template import TemplateError, default_template, from_json, to_json
from bot.results import ActionResult
from bot.services import poster_settings
from bot.services.announcement_template import GENERAL, START
from bot.services.dj_admin import parse_discord_id
from bot.services.lineup import future_events
from bot.timezone import local_today
from bot.ui import texts

logger = logging.getLogger(__name__)

SHOWN_EVENTS = 10
CHANNEL_FORMAT = "The channel ID must be a number. Copy it from Discord (developer mode)."
NO_TEXT_CHANNEL = "There is no text channel with this ID on the server."
CHANNEL_UNREADABLE = "I cannot read the history of this channel: {missing}"
SETTINGS_SAVED = "Poster settings saved."
SAVE_FAILED = "The poster settings could not be saved. Please try again."


@dataclass(frozen=True)
class PosterPageData:
    """What the Poster page shows and the editor needs."""

    settings: poster_settings.PosterSettings
    channel_name: str | None
    missing: list[str]  # unmet requirements, one sentence each
    template_json: str  # the stored template, or the default
    font_ids: list[str]  # shipped fonts, then `upload:<asset id>` of uploaded fonts
    assets: list[AssetInfo]
    events: list[EventInfo]  # upcoming events for the preview, nearest first


class PosterPageService:
    def __init__(self, ctx: BotContext, bot: Any) -> None:
        self._ctx = ctx
        self._bot = bot

    def _target(self) -> tuple[Any, Any] | None:
        """(db, guild) of the first server, or None while the bot is not ready."""
        if not self._bot.guilds or self._ctx.db is None:
            return None
        return self._ctx.db, self._bot.guilds[0]

    async def _template_json(self, db: Any, guild_id: int) -> str:
        raw = await db_posters.get_template(db, guild_id)
        if raw:
            try:
                from_json(raw)
                return raw
            except TemplateError:
                logger.warning("Poster page: stored template unreadable, default shown")
        return to_json(default_template())

    async def _events(self, db: Any) -> list[EventInfo]:
        try:
            return future_events(await db_events.list_events(db), local_today())[:SHOWN_EVENTS]
        except Exception:
            logger.warning("Could not read the events for the poster page", exc_info=True)
            return []

    async def page_data(self) -> PosterPageData | None:
        """The page data, or None while the bot is not ready."""
        target = self._target()
        if target is None:
            return None
        db, guild = target
        settings = await poster_settings.load(db, guild.id, self._ctx.poster_intent)
        channel = None if settings.channel_id is None else guild.get_channel(settings.channel_id)
        name = getattr(channel, "name", None)
        assets = await db_posters.list_assets(db, guild.id)
        return PosterPageData(
            settings=settings,
            channel_name=name if isinstance(name, str) else None,
            missing=await poster_settings.missing_requirements(db, guild, settings),
            template_json=await self._template_json(db, guild.id),
            font_ids=[*BUILTIN_IDS, *(f"upload:{a.id}" for a in assets if a.kind == "font")],
            assets=assets,
            events=await self._events(db),
        )

    def _check_channel(self, guild: Any, raw: str, stored: int | None) -> int | None | str:
        """The channel id (None clears it), or the error text.

        The stored channel is not checked again, so the switches can still be saved
        after that channel is gone.
        """
        text = raw.strip()
        if not text:
            return None
        channel_id = parse_discord_id(text)
        if channel_id is None:
            return CHANNEL_FORMAT
        if channel_id == stored:
            return channel_id
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, disnake.TextChannel):
            return NO_TEXT_CHANNEL
        if not poster_settings.can_read_images(channel, guild.me):
            perms = channel.permissions_for(guild.me)
            missing = [
                label
                for attr, label in (
                    ("view_channel", "View Channel"),
                    ("read_message_history", "Read Message History"),
                )
                if not getattr(perms, attr, False)
            ]
            return texts.poster_missing_permission(", ".join(missing), channel.name)
        return channel_id

    async def save_settings(self, raw: dict[str, str]) -> ActionResult:
        """Image channel (empty clears it, absent keeps it) and the three switches
        (a key present means on)."""
        target = self._target()
        if target is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        db, guild = target
        try:
            current = await poster_settings.load(db, guild.id, self._ctx.poster_intent)
        except Exception:
            logger.exception("Could not save the poster settings")
            return ActionResult(False, SAVE_FAILED)
        channel = current.channel_id
        if "channel" in raw:
            checked = self._check_channel(guild, raw["channel"], current.channel_id)
            if isinstance(checked, str):
                return ActionResult(False, checked)
            channel = checked
        try:
            if channel != current.channel_id:
                await poster_settings.set_channel(db, guild.id, channel)
            if ("enabled" in raw) != current.enabled:
                await poster_settings.set_enabled(db, guild.id, "enabled" in raw)
            for kind, was in ((GENERAL, current.general), (START, current.start)):
                if (kind in raw) != was:
                    await poster_settings.set_kind(db, guild.id, kind, kind in raw)
        except Exception:
            logger.exception("Could not save the poster settings")
            return ActionResult(False, SAVE_FAILED)
        return ActionResult(True, SETTINGS_SAVED)
