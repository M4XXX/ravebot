"""Data and settings of the Poster page of the admin page.

The first server is the only one the bot serves (as for the announcements page).
"""
import asyncio
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

import asyncpg
import disnake

from bot.context import BotContext
from bot.db import events as db_events
from bot.db import posters as db_posters
from bot.db.posters import AssetInfo
from bot.guild import home_guild
from bot.notion.models import EventInfo
from bot.poster.cover import title_font
from bot.poster.data import PosterData, one_line, sample_data, sample_data_with_dj
from bot.poster.dim import render_dimmed
from bot.poster.fonts import BUILTIN_IDS, DEFAULT_FONT, check_font
from bot.poster.presets import (
    BUILTIN_PRESETS,
    MAX_PRESETS,
    PRESET_LIMIT,
    PRESET_NAME_TAKEN,
    PRESET_UNKNOWN,
    builtin_preset,
    preset_name_error,
    without_images,
)
from bot.poster.render import render
from bot.poster.template import (
    Template,
    TemplateError,
    asset_users,
    default_template,
    from_json,
    to_json,
)
from bot.results import ActionResult, Change, settings_change
from bot.services import poster_settings
from bot.services.announcement_template import GENERAL, START
from bot.services.dj_admin import logo_error_text, parse_discord_id
from bot.services.history import channel_text, read_quietly
from bot.services.lineup import future_events
from bot.services.logo import LogoError, process_logo_async
from bot.timezone import local_today
from bot.ui import texts

logger = logging.getLogger(__name__)

SHOWN_EVENTS = 10
CHANNEL_FORMAT = "The channel ID must be a number. Copy it from Discord (developer mode)."
NO_TEXT_CHANNEL = "There is no text channel with this ID on the server."
SETTINGS_SAVED = "Poster settings saved."
SAVE_FAILED = "The poster settings could not be saved. Please try again."
TEMPLATE_SAVED = "Poster template saved."
TEMPLATE_RESET = "Poster template reset to the default."
TEMPLATE_SAVE_FAILED = "The poster template could not be saved. Please try again."
TEMPLATE_CHECK_FAILED = "The poster template could not be checked. Please try again."
PREVIEW_COUNT = "The number of DJs must be a number from 1 to 100."
PREVIEW_NO_EVENT = "This event no longer exists."
PREVIEW_FAILED = "The preview could not be made. Please try again."
DJ_PREVIEW_NO_NAME = "Enter the DJ name to see the preview."
MAX_DJ_NAME = 80
ASSET_SAVED = "Saved."
ASSET_REMOVED = "Removed."
ASSET_REMOVED_USED = (
    "Removed. It was used by: {parts}. These parts now draw nothing; the title shows its text."
)
ASSET_FAILED = "The file could not be saved. Please try again."
ASSET_KIND = "Choose what to upload: club logo, QR code, image or font."
ASSET_NO_FILE = "Choose a file first."
ASSET_UNKNOWN = "This file no longer exists."
IMAGE_INVALID = "The image is not usable. Use a PNG or JPEG under 5 MB."
FONT_INVALID = "This is not a usable font. Use a TTF or OTF file."
FONT_TOO_BIG = "The font is too big. Use a file under 5 MB."
FONT_LIMIT = "There are already 10 fonts. Remove one first."
IMAGE_LIMIT = "There are already 20 images. Remove one first."
IMAGE_KINDS = ("club_logo", "qr", "image")
MAX_IMAGE_ASSETS = 20
MAX_FONT_BYTES = 5 * 1024 * 1024
MAX_FONTS = 10
MAX_ASSET_NAME = 100
PRESET_FAILED = "The preset could not be saved. Please try again."
MAX_PRESET_ID = 2**31 - 1
DEFAULT_PREVIEW_COUNT = 6
MAX_PREVIEW_COUNT = 100
_FONT_NAMES = {
    "michroma": "Michroma",
    "orbitron": "Orbitron",
    "audiowide": "Audiowide",
    "russo_one": "Russo One",
}
# asset kind -> its name in the admin history
_ASSET_LABELS = {"club_logo": "club logo", "qr": "QR code", "image": "image", "font": "font"}


class PreviewError(ValueError):
    """The preview input is refused; the text is shown to the admin."""


class PresetError(ValueError):
    """The preset input is refused; the text is shown to the admin."""


def _parse_ref(ref: str) -> tuple[str, str | int] | None:
    """("builtin", key) or ("custom", id) of a preset ref, None for anything else."""
    kind, _, value = ref.partition(":")
    if kind == "builtin" and value:
        return "builtin", value
    if kind == "custom" and value.isascii() and value.isdigit() and int(value) <= MAX_PRESET_ID:
        return "custom", int(value)
    return None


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
    presets: list[dict[str, Any]]  # {ref, name, builtin, template}: built-ins, then custom
    based_on: dict[str, Any]  # {ref, name, removed} of the stored template's preset


def font_names(assets: list[AssetInfo]) -> dict[str, str]:
    """Font id -> shown name: the shipped fonts, then the uploaded ones."""
    uploads = {f"upload:{a.id}": a.name for a in assets if a.kind == "font"}
    return {**{font_id: _FONT_NAMES[font_id] for font_id in BUILTIN_IDS}, **uploads}


class PosterPageService:
    def __init__(self, ctx: BotContext, bot: Any) -> None:
        self._ctx = ctx
        self._bot = bot
        self._preview_lock = asyncio.Lock()  # one preview renders at a time

    def _target(self) -> tuple[Any, Any] | None:
        """(db, guild) of the bot's server, or None while the bot is not ready."""
        guild = home_guild(self._bot)
        if guild is None or self._ctx.db is None:
            return None
        return self._ctx.db, guild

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

    @staticmethod
    def _builtin_entries() -> list[dict[str, Any]]:
        return [
            {"ref": f"builtin:{b.key}", "name": b.name, "builtin": True,
             "template": asdict(b.template)}
            for b in BUILTIN_PRESETS
        ]

    async def _custom_entries(self, db: Any, guild_id: int) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for row in await db_posters.list_presets(db, guild_id):
            try:
                template = from_json(row.template)
            except TemplateError:
                logger.warning("Poster page: preset %s unreadable, skipped", row.id)
                continue
            entries.append({
                "ref": f"custom:{row.id}", "name": row.name, "builtin": False,
                "template": asdict(template),
            })
        return entries

    async def _based_on(self, db: Any, guild_id: int) -> dict[str, Any]:
        ref, stored = await db_posters.get_template_preset(db, guild_id)
        parsed = _parse_ref(ref)
        none = {"ref": "", "name": "", "removed": False}
        if parsed is None:
            return none
        kind, value = parsed
        if kind == "builtin":
            builtin = builtin_preset(str(value))
            if builtin is None:
                return none
            return {"ref": ref, "name": builtin.name, "removed": False}
        rows = await db_posters.list_presets(db, guild_id)
        found = next((r for r in rows if r.id == value), None)
        if found is None:
            return {"ref": ref, "name": stored, "removed": True}
        return {"ref": ref, "name": found.name, "removed": False}

    async def custom_presets(self) -> list[dict[str, Any]]:
        """The custom preset entries (as in the page data); raises PresetError."""
        target = self._target()
        if target is None:
            raise PresetError(texts.SCHEDULE_NOT_READY)
        db, guild = target
        try:
            return await self._custom_entries(db, guild.id)
        except Exception:
            logger.exception("Could not read the poster presets")
            raise PresetError(PRESET_FAILED) from None

    async def save_preset(self, raw_name: str, raw_template: str) -> str:
        """Store the template, without images, as a new preset; returns its ref.

        Raises TemplateError and PresetError. Never touches the stored template.
        """
        template = from_json(raw_template)
        target = self._target()
        if target is None:
            raise PresetError(texts.SCHEDULE_NOT_READY)
        db, guild = target
        name = raw_name.strip()
        try:
            rows = await db_posters.list_presets(db, guild.id)
            error = preset_name_error(name, [r.name for r in rows])
            if error:
                raise PresetError(error)
            if len(rows) >= MAX_PRESETS:
                raise PresetError(PRESET_LIMIT)
            preset_id = await db_posters.create_preset(
                db, guild.id, name, to_json(without_images(template))
            )
        except PresetError:
            raise
        except asyncpg.UniqueViolationError:
            raise PresetError(PRESET_NAME_TAKEN) from None
        except Exception:
            logger.exception("Could not save a poster preset")
            raise PresetError(PRESET_FAILED) from None
        return f"custom:{preset_id}"

    @staticmethod
    def _custom_id(ref: str) -> int:
        parsed = _parse_ref(ref)
        if parsed is None or parsed[0] != "custom":
            raise PresetError(PRESET_UNKNOWN)
        return int(parsed[1])

    async def update_preset(self, ref: str, raw_template: str) -> str:
        """Overwrite a custom preset's template (without images), keeping its name."""
        preset_id = self._custom_id(ref)
        template = from_json(raw_template)
        target = self._target()
        if target is None:
            raise PresetError(texts.SCHEDULE_NOT_READY)
        db, guild = target
        try:
            found = await db_posters.update_preset(
                db, guild.id, preset_id, to_json(without_images(template))
            )
        except Exception:
            logger.exception("Could not update a poster preset")
            raise PresetError(PRESET_FAILED) from None
        if not found:
            raise PresetError(PRESET_UNKNOWN)
        return f"custom:{preset_id}"

    async def delete_preset(self, ref: str) -> None:
        """Delete a custom preset. The stored template keeps its base name."""
        preset_id = self._custom_id(ref)
        target = self._target()
        if target is None:
            raise PresetError(texts.SCHEDULE_NOT_READY)
        db, guild = target
        try:
            found = await db_posters.delete_preset(db, guild.id, preset_id)
        except Exception:
            logger.exception("Could not delete a poster preset")
            raise PresetError(PRESET_FAILED) from None
        if not found:
            raise PresetError(PRESET_UNKNOWN)

    async def _base_name(self, db: Any, guild_id: int, ref: str) -> str | None:
        """The current name of the preset a ref names, None when it names none."""
        parsed = _parse_ref(ref)
        if parsed is None:
            return None
        kind, value = parsed
        if kind == "builtin":
            builtin = builtin_preset(str(value))
            return None if builtin is None else builtin.name
        rows = await db_posters.list_presets(db, guild_id)
        return next((r.name for r in rows if r.id == value), None)

    async def cover_fonts(self) -> tuple[str, dict[str, str]]:
        """(name of the poster title font, font id -> name) for the Discord events page.

        The title font and uploads that cannot be read fall back to the default font and
        the shipped fonts, so the page still opens."""
        names = font_names([])
        title = DEFAULT_FONT
        target = self._target()
        if target is not None:
            db, guild = target
            try:
                names = font_names(await db_posters.list_assets(db, guild.id))
                title = title_font(from_json(await self._template_json(db, guild.id)))
            except Exception:
                logger.warning("Could not read the poster fonts", exc_info=True)
        return names.get(title, names[DEFAULT_FONT]), names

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
            presets=[*self._builtin_entries(), *await self._custom_entries(db, guild.id)],
            based_on=await self._based_on(db, guild.id),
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
        change = settings_change([
            ("the poster image channel", channel_text(guild, current.channel_id),
             channel_text(guild, channel)),
            ("the poster switch", current.enabled, "enabled" in raw),
            ("the poster on general announcements", current.general, GENERAL in raw),
            ("the poster on start announcements", current.start, START in raw),
        ])
        return ActionResult(True, SETTINGS_SAVED, change=change)

    # --- template -----------------------------------------------------------

    @staticmethod
    def parse_template(raw: str) -> Template:
        """The template of the editor text; raises TemplateError."""
        return from_json(raw)

    async def affected(self, template: Template) -> int | None:
        """How many events get a new review with this template, None on failure."""
        poster_service = self._ctx.poster_service
        if poster_service is None:
            return 0
        try:
            return await poster_service.affected_events(template)
        except Exception:
            logger.exception("Could not count the events a poster template changes")
            return None

    async def store_template(
        self, template: Template, preset_ref: str = "", *, reset: bool = False
    ) -> ActionResult:
        """Store the template and schedule the posters to be checked again.

        The ref of the editor's base is stored with the preset's current name when it
        names a built-in or a custom preset of this server, else nothing. ``reset`` says
        the default layout comes from the Reset button (for the admin history)."""
        target = self._target()
        if target is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        db, guild = target
        raw = to_json(template)
        stored = await read_quietly(lambda: db_posters.get_template(db, guild.id))
        before = stored or to_json(default_template())
        try:
            name = await self._base_name(db, guild.id, preset_ref)
            await db_posters.save_template(
                db, guild.id, raw, preset_ref if name is not None else "", name or "",
            )
        except Exception:
            logger.exception("Could not save the poster template")
            return ActionResult(False, TEMPLATE_SAVE_FAILED)
        if self._ctx.poster_service is not None:
            self._ctx.poster_service.notify_changed()
        change = None
        if before != raw:
            summary = (
                "reset the poster template to the default" if reset
                else "changed the poster template"
            )
            change = Change(summary)
        return ActionResult(True, TEMPLATE_SAVED, change=change)

    # --- preview ------------------------------------------------------------

    @staticmethod
    def _count(raw: str) -> int | None:
        text = raw.strip()
        if not text:
            return None
        if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= MAX_PREVIEW_COUNT:
            raise PreviewError(PREVIEW_COUNT)
        return int(text)

    async def _background(self, db: Any, guild: Any, event_id: str | None) -> bytes | None:
        """The event's stored background, else the newest collected image, else None."""
        try:
            if event_id:
                latest = await db_posters.latest_poster(db, event_id)
                if latest is not None:
                    copy = await db_posters.get_background_copy(db, latest.id)
                    if copy:
                        return copy
            poster_service = self._ctx.poster_service
            settings = await poster_settings.load(db, guild.id, self._ctx.poster_intent)
            if poster_service is not None and settings.channel_id is not None:
                return await poster_service.backgrounds.newest(guild.id, settings.channel_id)
        except Exception:
            logger.warning("Poster preview: no background available", exc_info=True)
        return None

    async def preview(self, raw_template: str, raw_count: str, event_id: str) -> bytes:
        """The preview JPEG. Raises TemplateError and PreviewError for refused input.

        A count shows that many sample DJs; otherwise the chosen event; with neither,
        6 samples. Renders one at a time, outside the event loop.
        """
        template = from_json(raw_template)
        count = self._count(raw_count)
        target = self._target()
        poster_service = self._ctx.poster_service
        if target is None or poster_service is None:
            raise PreviewError(texts.SCHEDULE_NOT_READY)
        db, guild = target
        async with self._preview_lock:
            event = None
            if count is None and event_id:
                events = await db_events.list_events(db)
                event = next((e for e in events if e.page_id == event_id), None)
                if event is None:
                    raise PreviewError(PREVIEW_NO_EVENT)
            return await self._draw(
                db, guild, template, event,
                lambda: sample_data(count or DEFAULT_PREVIEW_COUNT, template),
                event_id if event else None,
            )

    async def _draw(
        self,
        db: Any,
        guild: Any,
        template: Template,
        event: EventInfo | None,
        sample: Callable[[], PosterData],
        background_event: str | None,
        draw: Callable[..., bytes] | None = None,
    ) -> bytes:
        """Render the event's data, else `sample()`; the caller holds the preview lock."""
        poster_service = self._ctx.poster_service
        try:
            parts = (
                None if poster_service is None
                else await poster_service.preview_inputs(template, event)
            )
            if parts is None:
                raise PreviewError(texts.SCHEDULE_NOT_READY)
            data, assets, fonts = parts
            if data is None:
                data = sample()
            background = await self._background(db, guild, background_event)
            drawer = draw or render
            return await asyncio.to_thread(drawer, data, template, background, assets, fonts)
        except PreviewError:
            raise
        except Exception:
            logger.exception("Poster preview failed")
            raise PreviewError(PREVIEW_FAILED) from None

    async def dj_preview(self, name: str, logo: bytes | None) -> bytes:
        """The stored template with three sample slots, the new DJ in slot 2.

        Raises PreviewError (also for an unusable logo). Works with posters switched off;
        the logo is processed and the poster drawn under the editor preview's lock. The
        sample DJs 1 and 3 are dimmed.
        """
        shown = " ".join(name.split())[:MAX_DJ_NAME]
        if not shown:
            raise PreviewError(DJ_PREVIEW_NO_NAME)
        target = self._target()
        if target is None or self._ctx.poster_service is None:
            raise PreviewError(texts.SCHEDULE_NOT_READY)
        db, guild = target
        async with self._preview_lock:
            if logo:
                try:
                    logo = await process_logo_async(logo)
                except LogoError as exc:
                    raise PreviewError(logo_error_text(exc)) from None
            try:
                template = from_json(await self._template_json(db, guild.id))
            except TemplateError:
                raise PreviewError(PREVIEW_FAILED) from None
            return await self._draw(
                db, guild, template, None, lambda: sample_data_with_dj(template, shown, logo),
                None, render_dimmed,
            )

    # --- uploads ------------------------------------------------------------

    async def add_asset(
        self, kind: str, filename: str, data: bytes | None, name: str = ""
    ) -> ActionResult:
        """Store the club logo or QR code (replacing the old one) or add a font or image.

        An image is named by `name`, else by its file name."""
        if kind not in (*IMAGE_KINDS, "font"):
            return ActionResult(False, ASSET_KIND)
        if not data:
            return ActionResult(False, ASSET_NO_FILE)
        target = self._target()
        if target is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        db, guild = target
        if kind == "font":
            if len(data) > MAX_FONT_BYTES:
                return ActionResult(False, FONT_TOO_BIG)
            if not await asyncio.to_thread(check_font, data):
                return ActionResult(False, FONT_INVALID)
        else:
            try:
                data = await process_logo_async(data)
            except LogoError:
                return ActionResult(False, IMAGE_INVALID)
        file_name = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()[:MAX_ASSET_NAME]
        chosen = one_line(name)[:MAX_ASSET_NAME] if kind == "image" else ""
        name = chosen or file_name or kind
        try:
            if kind == "font":
                assets = await db_posters.list_assets(db, guild.id)
                if sum(a.kind == "font" for a in assets) >= MAX_FONTS:
                    return ActionResult(False, FONT_LIMIT)
            elif kind == "image":
                assets = await db_posters.list_assets(db, guild.id)
                if sum(a.kind == "image" for a in assets) >= MAX_IMAGE_ASSETS:
                    return ActionResult(False, IMAGE_LIMIT)
            await db_posters.put_asset(db, guild.id, kind, name, data)
        except Exception:
            logger.exception("Could not store a poster asset")
            return ActionResult(False, ASSET_FAILED)
        self._changed()
        change = Change(f"added the poster {_ASSET_LABELS[kind]} {name}")
        return ActionResult(True, ASSET_SAVED, change=change)

    async def asset_image(self, raw_id: str) -> bytes | None:
        """The PNG of an uploaded club logo or QR code, for its card; None when unknown."""
        text = raw_id.strip()
        if not (text.isascii() and text.isdigit()) or int(text) > 2**31 - 1:
            return None
        target = self._target()
        if target is None:
            return None
        db, guild = target
        try:
            return await db_posters.get_image_asset(db, guild.id, int(text))
        except Exception:
            logger.exception("Could not load a poster asset")
            return None

    async def remove_asset(self, raw_id: str) -> ActionResult:
        """Delete an asset; a removed font in a template renders with the default font."""
        text = raw_id.strip()
        if not (text.isascii() and text.isdigit()) or int(text) > 2**31 - 1:
            return ActionResult(False, ASSET_UNKNOWN)
        target = self._target()
        if target is None:
            return ActionResult(False, texts.SCHEDULE_NOT_READY)
        db, guild = target
        asset_id = int(text)
        listed = await read_quietly(lambda: db_posters.list_assets(db, guild.id))
        gone = next((a for a in listed or [] if a.id == asset_id), None)
        try:
            users: tuple[str, ...] = ()
            try:
                raw = await db_posters.get_template(db, guild.id)
                users = asset_users(from_json(raw), asset_id) if raw else ()
            except TemplateError:
                logger.warning("Poster page: stored template unreadable, no asset users")
            await db_posters.delete_asset(db, guild.id, asset_id)
        except Exception:
            logger.exception("Could not remove a poster asset")
            return ActionResult(False, ASSET_FAILED)
        self._changed()
        change = None
        if gone is not None:
            label = _ASSET_LABELS.get(gone.kind, gone.kind)
            change = Change(f"removed the poster {label} {gone.name}")
        if users:
            parts = ", ".join("Title" if u == "title" else f"image box {u}" for u in users)
            return ActionResult(True, ASSET_REMOVED_USED.format(parts=parts), change=change)
        return ActionResult(True, ASSET_REMOVED, change=change)

    def _changed(self) -> None:
        """Posters are checked again: the logo, QR code or fonts changed."""
        if self._ctx.poster_service is not None:
            self._ctx.poster_service.notify_changed()
