"""Events cog — event poll loop, lineup post, day-before reminders.

Story 1.5: DB unavailability guard pattern for scheduled task loops.
Story 3.1: Notion event polling with snapshot-based change detection.
Story 7.1: _auto_create_events() — maintain look-ahead event count (Postgres).
Full lineup post (FR10) implemented in Story 3.2.

[Source: architecture.md#Scheduled Work: disnake tasks.loop]
[Source: epics.md#Story 1.5 AC1]
[Source: epics.md#Story 3.1 AC1-AC4]
[Source: epics.md#Story 7.1 AC1-AC4]
"""
import datetime
import logging

from disnake.ext import commands, tasks

from bot.cogs.loop_support import first_guild_id, guard_db, prepare_loop, run_cycle
from bot.context import BotContext, require_db
from bot.db import events as db_events
from bot.guild import home_guild
from bot.notion.models import EventInfo
from bot.services import activation
from bot.services.event_replenish import replenish_events
from bot.services.fully_booked import check_fully_booked
from bot.ui import texts

logger = logging.getLogger(__name__)


class EventsCog(commands.Cog):
    """Event polling, lineup post updates, and reminder scheduling."""

    bot: commands.Bot  # injected by disnake when the cog is added

    def __init__(self, ctx: BotContext) -> None:
        self.ctx = ctx

    def cog_load(self) -> None:
        self._poll_notion.start()
        self._check_reminders.start()

    def cog_unload(self) -> None:
        self._poll_notion.cancel()
        self._check_reminders.cancel()

    async def _guard_db(self, operation: str) -> bool:
        """True if the DB answers (see loop_support.guard_db)."""
        return await guard_db(self.ctx, operation)

    def _get_guild_id(self) -> int | None:
        return first_guild_id(self.bot)

    async def _auto_create_events(self, events: list[EventInfo], guild_id: int) -> int:
        """Create events (Postgres) to maintain the configured look-ahead count.

        Thin wrapper around bot.services.event_replenish.replenish_events (shared
        with the setup wizard). Done, canceled and past events do not count.

        Called from _poll_notion_cycle() after the events are read from Postgres, before the
        lineup refresh. Returns how many events were created; the caller's event
        list does not include them, so a non-zero count makes it reload for the refresh.

        A failed creation is logged and the remaining dates are still attempted.

        [Source: epics.md#Story 7.1 AC1-AC4]
        """
        return await replenish_events(self.ctx, guild_id, events)

    @tasks.loop(minutes=5)
    async def _poll_notion(self) -> None:
        await run_cycle("notion poll", self._poll_notion_cycle)

    async def _poll_notion_cycle(self) -> None:
        """Event poll: syncs Notion, reads the events from Postgres, replenishes, refreshes lineup.

        Order per cycle: (0) the Notion sync cycle when Notion is set up
        (ctx.sync_cycle), then linking guest DJs whose member is on the server
        (DjAdminService.link_all_guests; the first cycle at startup catches joins missed
        while the bot was offline), (1) list_events(), (2) auto-create events,
        (3) fully-booked check, (4) lineup refresh.

        On DB unavailability: skips cycle (guard handles logging).
        On a failed event read: logs a warning, posts to the log channel, skips cycle.
        The lineup refresh compares the upcoming event with the last posted snapshot.

        [Source: epics.md#Story 3.1 AC1-AC4]
        [Source: architecture.md#Scheduled Work: disnake tasks.loop]
        """
        if not await self._guard_db("notion_poll"):
            return
        if self.ctx.maintenance:  # an import replaces the data: no writes until it is done
            logger.debug("_poll_notion: maintenance, skipping cycle")
            return

        guild_id = self._get_guild_id()
        if guild_id is None:
            return
        if not await activation.is_active(self.ctx.db, guild_id):
            logger.debug("_poll_notion: bot is idle, skipping cycle")
            return

        await self._sync_notion()
        await self._link_guests()

        # Fetch events from Postgres (AC1, AC4)
        listed_at = datetime.datetime.now(datetime.UTC)
        try:
            events = await db_events.list_events(require_db(self.ctx))
        except Exception as exc:
            logger.warning("Event poll failed — skipping cycle: %s", exc)
            if self.ctx.log_service is not None:
                await self.ctx.log_service.log_attention(
                    texts.LOG_FAILED_TITLE,
                    "The bot could not read the events from the database. "
                    "It tries again on the next poll.",
                    "Check that the database is reachable.",
                )
            return

        # Story 7.1: auto-create events to maintain look-ahead count (AC1-AC4)
        created = await self._auto_create_events(events, guild_id)

        # Announce events that became fully booked (and clear the flag of reopened ones)
        await check_fully_booked(
            require_db(self.ctx), self.ctx.log_service, events, listed_at=listed_at
        )

        service = self.ctx.management_lineup_service
        if service is not None:
            try:
                await service.refresh(events)
            except Exception:
                logger.exception("Management lineup refresh failed")

        # Post a Lineup Update if the upcoming event changed since the last post
        if self.ctx.lineup_service is None:
            logger.warning("lineup_service not available — skipping lineup update")
            return
        try:
            if created:
                # The list loaded above lacks the new events: let refresh() reload it
                await self.ctx.lineup_service.refresh()
            else:
                await self.ctx.lineup_service.refresh(events)
        except Exception as exc:
            logger.warning("Lineup refresh failed — retrying next cycle: %s", exc)

    async def _sync_notion(self) -> None:
        """Notion sync cycle (hand edits, conflicts, warnings); only with Notion set up.

        A failure is logged and never stops the replenish and lineup part of the poll.
        """
        cycle = self.ctx.sync_cycle
        if cycle is None or self.ctx.notion_client is None or self.ctx.maintenance:
            return
        try:
            report = await cycle.run()
        except Exception:
            logger.exception("_poll_notion: the Notion sync cycle failed")
            return
        logger.debug("_poll_notion: sync cycle %s", report)

    async def _link_guests(self) -> None:
        """Link guest DJs whose member is on the server (also catches joins missed while
        the bot was offline: the first poll runs at startup). Never raises."""
        service = self.ctx.dj_admin_service
        guild = home_guild(self.bot)
        if service is None or guild is None or self.ctx.maintenance:
            return
        try:
            linked = await service.link_all_guests(guild)
        except Exception:
            logger.exception("_poll_notion: linking guest DJs failed")
            return
        if linked:
            logger.info("_poll_notion: linked %d guest DJ(s)", linked)

    @_poll_notion.before_loop
    async def _before_poll_notion(self) -> None:
        await prepare_loop(self.bot, self.ctx.db)

    @tasks.loop(hours=1)
    async def _check_reminders(self) -> None:
        await run_cycle("reminder check", self._check_reminders_cycle)

    async def _check_reminders_cycle(self) -> None:
        """Reminder scheduler loop — delegates to RemindersService.send_reminders.

        Guard ensures DB is available before any DB-dependent work.
        """
        if not await self._guard_db("reminder_check"):
            return
        guild_id = self._get_guild_id()
        if guild_id is None:
            return
        if self.ctx.maintenance:  # an import replaces reminders_sent: no writes until it is done
            logger.debug("_check_reminders: maintenance, skipping cycle")
            return
        if not await activation.is_active(self.ctx.db, guild_id):
            logger.debug("_check_reminders: bot is idle, skipping")
            return
        if self.ctx.reminders_service is None:
            logger.warning("_check_reminders: reminders_service not available — skipping")
            return
        try:
            await self.ctx.reminders_service.send_reminders(guild_id, self.ctx)
        except Exception as exc:
            logger.warning("_check_reminders: send_reminders raised: %s", exc)

    @_check_reminders.before_loop
    async def _before_check_reminders(self) -> None:
        await prepare_loop(self.bot, self.ctx.db)
