"""Poster cog: /poster commands, the reconcile loop and the poster image channel.

The loop reconciles the poster reviews every minute and reads the whole history of
the image channel when that is due: once after the start, after the channel changed
and after it became readable; a failed scan is repeated on the next pass. Scans run
in their own task, so neither a command nor the loop waits for them. Only one scan
runs: a new one cancels older ones.
A scan stops writing once maintenance starts, and the channel is read again after
every maintenance, also one that no loop pass saw. New and deleted messages are
passed to the background service for the image channel only. Admin only.
"""
import asyncio
import logging
from collections.abc import Callable
from typing import Any

import asyncpg
import disnake
from disnake.ext import commands, tasks

from bot.cogs import SERVER_ONLY
from bot.cogs.admin import AdminCog
from bot.cogs.loop_support import prepare_loop, run_cycle
from bot.context import BotContext
from bot.guild import home_guild, is_home
from bot.services import activation, poster_settings
from bot.services.history import channel_text, read_quietly, record_for_user
from bot.services.poster_settings import PosterSettings
from bot.ui import texts
from bot.ui.gates import refuse_in_maintenance

logger = logging.getLogger(__name__)


class PosterCog(commands.Cog):
    """Admin only; the gate is the one AdminCog uses."""

    cog_slash_command_check = AdminCog.cog_slash_command_check
    cog_slash_command_error = AdminCog.cog_slash_command_error

    bot: commands.Bot  # injected by _add_cog

    def __init__(self, ctx: BotContext) -> None:
        self.ctx = ctx
        self._scans: dict[asyncio.Task[None], int] = {}  # running task -> channel id
        # Reading the channel setting and starting its scan must not interleave
        self._scan_lock = asyncio.Lock()
        # (channel id, readable) of the last scan started; None while no channel is set
        self._scanned: tuple[int, bool] | None = None
        # ctx.maintenance_starts when the scans were last checked against it
        self._maintenance_seen = ctx.maintenance_starts

    def cog_load(self) -> None:
        self._poster_loop.start()

    def cog_unload(self) -> None:
        self._poster_loop.cancel()
        self._cancel_scans()

    # -- loop -------------------------------------------------------------------------

    @tasks.loop(minutes=1)
    async def _poster_loop(self) -> None:
        await run_cycle("posters", self._poster_cycle)

    async def _poster_cycle(self) -> None:
        self._check_maintenance()
        if self.ctx.maintenance:  # an import replaces the data: no writes until it is done
            logger.debug("posters: maintenance, skipping cycle")
            return
        service = self.ctx.poster_service
        if service is None:
            return
        await self._try_scan()
        await service.reconcile()

    @_poster_loop.before_loop
    async def _before_poster_loop(self) -> None:
        await prepare_loop(self.bot, self.ctx.db)

    # -- history scan -----------------------------------------------------------------

    async def _try_scan(self, force: bool = False) -> None:
        """Start a history scan if one is due (force: even if nothing changed).

        Never raises.
        """
        try:
            async with self._scan_lock:
                await self._start_scan(force)
        except Exception:
            logger.warning("posters: could not start the channel scan", exc_info=True)

    async def _start_scan(self, force: bool) -> None:
        self._check_maintenance()
        if self.ctx.maintenance:
            return
        stale = self._maintenance_since_now()
        service = self.ctx.poster_service
        db = self.ctx.db
        guild = home_guild(self.bot)
        if service is None or db is None or not self.ctx.poster_intent or guild is None:
            return
        if not await activation.is_active(db, guild.id):
            return
        settings = await poster_settings.load(db, guild.id, self.ctx.poster_intent)
        if stale():
            return  # the next cycle looks again
        channel_id = settings.channel_id
        if channel_id is None:
            self._invalidate_scans()
            return
        channel = guild.get_channel(channel_id)
        readable = channel is not None and poster_settings.can_read_images(channel, guild.me)
        key = (channel_id, readable)
        if not force and key == self._scanned:
            return
        self._cancel_scans(keep=channel_id)
        if service.backgrounds.scanning(channel_id):
            return  # the next cycle looks again
        self._scanned = key
        task = asyncio.create_task(self._scan(service, guild.id, channel_id, stale))
        self._scans[task] = channel_id  # strong reference until done
        task.add_done_callback(lambda done: self._scans.pop(done, None))

    def _cancel_scans(self, keep: int | None = None) -> None:
        """Cancel the running scans, except one of the channel `keep`."""
        for task, channel_id in self._scans.items():
            if channel_id != keep:
                task.cancel()

    def _invalidate_scans(self) -> None:
        """Stop scanning; the next due check reads the channel again."""
        self._cancel_scans()
        self._scanned = None

    def _check_maintenance(self) -> None:
        """Invalidate the scans if maintenance is active or ran since the last check."""
        if self.ctx.maintenance or self.ctx.maintenance_starts != self._maintenance_seen:
            self._maintenance_seen = self.ctx.maintenance_starts
            self._invalidate_scans()

    def _maintenance_since_now(self) -> Callable[[], bool]:
        """A check that turns True once maintenance is active or has started again."""
        starts = self.ctx.maintenance_starts
        return lambda: bool(self.ctx.maintenance) or self.ctx.maintenance_starts != starts

    async def _scan(
        self, service: Any, guild_id: int, channel_id: int, stop: Callable[[], bool]
    ) -> None:
        try:
            if await service.backgrounds.scan(guild_id, channel_id, stop) is None:
                self._retry_scan(channel_id)
            service.notify_changed()
        except Exception:
            logger.exception("posters: scan of channel %s failed", channel_id)
            self._retry_scan(channel_id)

    def _retry_scan(self, channel_id: int) -> None:
        """The scan failed: the next pass scans this channel again (the failure is
        logged once by the background service)."""
        if self._scanned is not None and self._scanned[0] == channel_id:
            self._scanned = None

    # -- the image channel ------------------------------------------------------------

    async def _backgrounds_for(self, guild_id: int | None, channel_id: int) -> Any:
        """The background service if this is the configured image channel, else None.

        In maintenance the event is dropped; the scan after it makes up for that.
        Never raises.
        """
        service = self.ctx.poster_service
        if (
            guild_id is None
            or not is_home(self.bot, guild_id)
            or service is None
            or self.ctx.db is None
            or self.ctx.maintenance
            or not self.ctx.poster_intent
        ):
            return None
        try:
            settings = await poster_settings.load(
                self.ctx.db, guild_id, self.ctx.poster_intent
            )
        except Exception:
            logger.warning("posters: could not read the image channel", exc_info=True)
            return None
        return service.backgrounds if settings.channel_id == channel_id else None

    @commands.Cog.listener()
    async def on_message(self, message: disnake.Message) -> None:
        if message.guild is None or not message.attachments:
            return
        backgrounds = await self._backgrounds_for(message.guild.id, message.channel.id)
        if backgrounds is not None:
            await backgrounds.on_message(message)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: disnake.RawMessageDeleteEvent) -> None:
        await self._deleted(payload)

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(
        self, payload: disnake.RawBulkMessageDeleteEvent
    ) -> None:
        await self._deleted(payload)

    async def _deleted(self, payload: Any) -> None:
        backgrounds = await self._backgrounds_for(payload.guild_id, payload.channel_id)
        if backgrounds is not None:
            await backgrounds.on_raw_message_delete(payload)

    # -- helpers ----------------------------------------------------------------------

    async def _ready(self, inter: disnake.ApplicationCommandInteraction) -> bool:
        """False after answering: maintenance, or the bot is not up."""
        if await refuse_in_maintenance(inter, self.ctx):
            return False
        if self.ctx.db is None or inter.guild_id is None:
            await inter.response.send_message(texts.ANNOUNCE_NOT_READY, ephemeral=True)
            return False
        return True

    def _pool(self) -> asyncpg.Pool:
        """The database; only called after _ready found it set."""
        db = self.ctx.db
        assert db is not None
        return db

    async def _status(
        self, inter: disnake.ApplicationCommandInteraction
    ) -> tuple[PosterSettings, list[str]]:
        """The settings and the unmet requirements."""
        assert inter.guild_id is not None
        current = await poster_settings.load(
            self._pool(), inter.guild_id, self.ctx.poster_intent
        )
        missing = await poster_settings.missing_requirements(self._pool(), inter.guild, current)
        return current, missing

    def _changed(self) -> None:
        if self.ctx.poster_service is not None:
            self.ctx.poster_service.notify_changed()

    # -- commands ---------------------------------------------------------------------

    @commands.slash_command(
        name="poster",
        description="Event posters (admin only)",
        contexts=SERVER_ONLY,
    )
    async def poster_base(self, inter: disnake.ApplicationCommandInteraction) -> None:
        pass

    @poster_base.sub_command(name="show", description="Show the poster settings")
    async def poster_show(self, inter: disnake.ApplicationCommandInteraction) -> None:
        if not await self._ready(inter):
            return
        await inter.response.defer(ephemeral=True)
        current, missing = await self._status(inter)
        channel = f"<#{current.channel_id}>" if current.channel_id else "not set"
        await inter.followup.send(
            texts.poster_show(current.enabled, channel, missing), ephemeral=True
        )

    @poster_base.sub_command(name="enable", description="Switch event posters on")
    async def poster_enable(self, inter: disnake.ApplicationCommandInteraction) -> None:
        if not await self._ready(inter):
            return
        assert inter.guild_id is not None
        await inter.response.defer(ephemeral=True)
        guild_id = inter.guild_id
        before = await read_quietly(
            lambda: poster_settings.load(self._pool(), guild_id, self.ctx.poster_intent)
        )
        await poster_settings.set_enabled(self._pool(), inter.guild_id, True)
        if before is None or not before.enabled:  # None: the old state is unknown
            await record_for_user(
                self.ctx, inter.author, "poster enable", "enabled posters",
                old=None if before is None else "off", new="on",
            )
        _current, missing = await self._status(inter)
        self._changed()
        await inter.followup.send(texts.poster_enabled(missing), ephemeral=True)

    @poster_base.sub_command(name="disable", description="Switch event posters off")
    async def poster_disable(self, inter: disnake.ApplicationCommandInteraction) -> None:
        if not await self._ready(inter):
            return
        assert inter.guild_id is not None
        await inter.response.defer(ephemeral=True)
        guild_id = inter.guild_id
        before = await read_quietly(
            lambda: poster_settings.load(self._pool(), guild_id, self.ctx.poster_intent)
        )
        await poster_settings.set_enabled(self._pool(), inter.guild_id, False)
        if before is None or before.enabled:  # None: the old state is unknown
            await record_for_user(
                self.ctx, inter.author, "poster disable", "disabled posters",
                old=None if before is None else "on", new="off",
            )
        await inter.followup.send(texts.POSTER_DISABLED, ephemeral=True)

    @poster_base.sub_command(
        name="channel", description="Set or clear the poster image channel"
    )
    async def poster_channel(
        self,
        inter: disnake.ApplicationCommandInteraction,
        channel: disnake.TextChannel | None = commands.Param(
            None, description="The channel with the background images (empty clears it)"
        ),
    ) -> None:
        if not await self._ready(inter):
            return
        assert inter.guild_id is not None
        await inter.response.defer(ephemeral=True)
        guild_id = inter.guild_id
        before = await read_quietly(
            lambda: poster_settings.load(self._pool(), guild_id, self.ctx.poster_intent)
        )
        await poster_settings.set_channel(
            self._pool(), inter.guild_id, None if channel is None else channel.id
        )
        new_id = None if channel is None else channel.id
        if before is None or new_id != before.channel_id:  # None: the old one is unknown
            await record_for_user(
                self.ctx, inter.author, "poster channel", "changed the poster image channel",
                old=None if before is None else channel_text(inter.guild, before.channel_id),
                new=channel_text(inter.guild, new_id),
            )
        # Started before the reconcile, which reports no missing background during a scan
        await self._try_scan(force=True)
        if channel is None:
            await inter.followup.send(texts.POSTER_CHANNEL_CLEARED, ephemeral=True)
            return
        current, missing = await self._status(inter)
        self._changed()
        await inter.followup.send(
            texts.poster_channel_set(channel.mention, current.enabled, missing),
            ephemeral=True,
        )
