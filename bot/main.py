"""Bot entry point — migrations, BotContext init, Notion setup, cog loading, bot.start().

Startup sequence:
  1. Load config from env vars (exits with descriptive error if any required var missing)
  2. Configure logging
  3. Create BotContext with config
  4. Run Alembic migrations (subprocess: alembic upgrade head) — exits on failure
  5. Open asyncpg pool — exits if PostgreSQL unreachable
  6. Ask Discord whether the application has the Message Content Intent (event posters
     need it; it is requested only then), create the disnake Bot with its intents and the
     AdminLogService
  7. Notion (only when both NOTION_* are set): NotionApi -> ensure_schema -> ensure_views
     -> NotionClient. The schema and view config keys live under guild_id 0 (global),
     so this runs before Discord connects. Exits with a clear message if the parent
     page is unusable.
  8. Upgrade import (bot/sync/notion_import.py): on the first start after the switch to
     Postgres as the source of truth, a safety export, then events, slots and DJs are
     imported from Notion once. Until it succeeds the bot is in maintenance (bookings and
     edits refused) and the mirror worker stays off. The result is posted in on_ready.
     When Postgres is empty (no DJs, no events) and Notion holds events, a rebuild from
     Notion (bot/sync/rebuild.py) runs instead and marks the upgrade done (R19).
  9. Create the services and load the cogs
 10. Start bot (Discord connects only AFTER DB and Notion are ready)
 11. With a Notion client and the import done: start the Notion mirror worker
     (bot/sync/worker.py), queue the DJs whose logo is not in Notion yet and set
     ctx.sync_cycle (bot/sync/cycle.py), which the 5-minute Notion poll runs
 12. Startup cases (bot/sync/rebuild.py), only with Notion and once the upgrade import is
     done: Postgres empty and Notion holds events -> rebuild from Notion (result posted in
     on_ready); Postgres filled and Notion empty -> queue everything for Notion
 13. On shutdown (SIGTERM from docker stop, SIGINT, or the bot ending): close the Discord
     connection, stop the admin page and the mirror worker, close pool and Notion API client

[Source: architecture.md#Implementation Sequence]
[Source: architecture.md#Decision Impact Analysis]
"""
import asyncio
import logging
import signal
import sys

import disnake
import httpx
from disnake.ext import commands, tasks
from dotenv import load_dotenv

from bot.cogs.loop_support import run_cycle
from bot.config import Config
from bot.context import BotContext
from bot.db.admin_rights import load_announced, mark_announced
from bot.db.config import GLOBAL_GUILD_ID, set_value
from bot.db.pool import create_pool, database_has_schema, run_migrations
from bot.guild import configure as configure_guild
from bot.guild import home_guild_id
from bot.notion.api import NotionApi, NotionWriteError
from bot.notion.client import NotionClient
from bot.notion.schema import (
    RECREATE_APPROVED_KEY,
    NotionDatabasesMissing,
    NotionSchemaError,
    ensure_schema,
)
from bot.notion.views import ensure_views
from bot.services import activation
from bot.services.admin_rights import RIGHTS
from bot.services.dj_sync import queue_unsynced_logos
from bot.sync.cycle import SyncCycle
from bot.sync.notion_import import (
    pause_if_import_pending,
    post_upgrade_result,
    run_upgrade_import_if_needed,
)
from bot.sync.rebuild import (
    post_rebuild_result,
    run_startup_rebuild_if_needed,
    run_startup_recovery,
)
from bot.sync.worker import MirrorWorker
from bot.timezone import load_stored_timezone
from bot.ui import texts
from bot.ui.gates import STARTUP_ADMIN_DM
from bot.web import start_admin_page, stop_admin_page

load_dotenv()

logger = logging.getLogger(__name__)

# Notion schema/view config keys are global (not per Discord guild).
NOTION_CONFIG_GUILD_ID = GLOBAL_GUILD_ID

NOTION_SETUP_FAILED = (
    "Cannot use the Notion parent page: share the page with your integration "
    "(page menu > Connections) and check NOTION_API_KEY and NOTION_PARENT_PAGE_ID."
)


APPLICATION_URL = "https://discord.com/api/v10/applications/@me"
# Application flags GATEWAY_MESSAGE_CONTENT and GATEWAY_MESSAGE_CONTENT_LIMITED
MESSAGE_CONTENT_FLAGS = (1 << 18) | (1 << 19)
INTENT_CHECK_TIMEOUT_SECONDS = 5.0
USER_AGENT = f"DiscordBot (https://github.com/DisnakeDev/disnake, {disnake.__version__})"


class _Bot(commands.Bot):
    """Prefix commands (only the built-in help exists) work in private messages only.

    With the Message Content Intent the bot reads server messages too; this keeps
    "!help" there unanswered, as without the intent.
    """

    async def process_commands(self, message: disnake.Message) -> None:
        if message.guild is None:
            await super().process_commands(message)


_stopping: set[asyncio.Task[None]] = set()


def _request_stop(bot: commands.Bot) -> None:
    """Close the bot; bot.start() then returns and main() shuts everything down."""
    if _stopping or bot.is_closed():
        return
    logger.info("Stop signal received, shutting down.")
    task = asyncio.get_running_loop().create_task(bot.close())
    _stopping.add(task)  # strong reference until done
    task.add_done_callback(_stopping.discard)


def install_stop_handlers(bot: commands.Bot) -> None:
    """Shut down cleanly on SIGTERM (docker stop, Unraid) and SIGINT.

    In the container the bot is PID 1, which ignores SIGTERM unless it has a handler:
    without one every stop waited 10 seconds and ended with SIGKILL, so no cleanup ran.
    """
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _request_stop, bot)
        except (NotImplementedError, RuntimeError, ValueError):
            pass  # no signal support here (Windows, or not the main thread)


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


async def message_content_enabled(
    token: str, client: httpx.AsyncClient | None = None
) -> bool:
    """True if the application has the Message Content Intent; False on any error.

    Asked before login, so the bot never requests an intent Discord would refuse.
    """
    headers = {"Authorization": f"Bot {token}", "User-Agent": USER_AGENT}
    try:
        async with asyncio.timeout(INTENT_CHECK_TIMEOUT_SECONDS):
            if client is None:
                async with httpx.AsyncClient() as own:
                    response = await own.get(APPLICATION_URL, headers=headers)
            else:
                response = await client.get(APPLICATION_URL, headers=headers)
        response.raise_for_status()
        return bool(response.json()["flags"] & MESSAGE_CONTENT_FLAGS)
    except Exception as exc:
        # The type only: an error message may contain the request headers (the token)
        logger.warning(
            "Could not read the application flags (%s); event posters stay off",
            type(exc).__name__,
        )
        return False


def create_bot(message_content: bool = False) -> commands.Bot:
    """Create the disnake Bot with required intents.

    members=True is required for on_member_update (DJ role detection — FR1).
    message_content=True only if the application has that intent (event posters).
    """
    intents = disnake.Intents.default()
    intents.members = True  # Required for on_member_update (FR1 — DJ role detection)
    intents.message_content = message_content
    return _Bot(command_prefix="!", intents=intents)


def _add_cog(bot: commands.Bot, cog: commands.Cog) -> None:
    """Add a cog with a real `bot` attribute (disnake does not set one).

    Set before add_cog because the cog loops start in cog_load and read self.bot.
    """
    cog.bot = bot  # type: ignore[attr-defined]
    bot.add_cog(cog)


async def notify_admins_if_idle(bot: commands.Bot, db: object, admin_ids: object) -> None:
    """While the bot is idle, DM the given admins that setup is missing. Never raises.

    The caller passes owners and the admins with the setup right.
    """
    try:
        if await activation.bot_is_active(bot, db):
            return
    except Exception:
        logger.warning("Could not read the activation state", exc_info=True)
        return
    for admin_id in sorted(admin_ids):  # type: ignore[call-overload]
        try:
            user = bot.get_user(admin_id) or await bot.fetch_user(admin_id)
            await user.send(STARTUP_ADMIN_DM)
        except Exception:
            logger.warning("Could not send the setup DM to admin %s", admin_id, exc_info=True)


async def post_new_rights_notice(ctx: BotContext) -> None:
    """Name the rights without a stored default (new in this version, off for admins).

    One admin-log attention entry per right, ever: a right is remembered once the entry
    was posted. Quiet when nothing is left to name or the rights could not be read.
    Never raises.
    """
    try:
        registry = ctx.admins
        if registry is None or ctx.log_service is None or ctx.db is None:
            return
        if not registry.rights_loaded:
            return
        stored = registry.defaults()
        unset = [r for r in RIGHTS if r.key not in stored]
        if not unset:
            return
        announced = await load_announced(ctx.db)
        new = [r for r in unset if r.key not in announced]
        if not new:
            return
        posted = await ctx.log_service.log_attention(
            texts.LOG_NEW_RIGHTS_TITLE,
            texts.log_new_rights_text([f"{r.label} ({r.key})" for r in new]),
            texts.LOG_NEW_RIGHTS_TODO,
        )
        if posted is not None:
            await mark_announced(ctx.db, [r.key for r in new])
    except Exception:
        logger.warning("Could not post the new admin rights notice", exc_info=True)


def start_history_sweep(ctx: BotContext) -> "tasks.Loop | None":
    """Start the admin history retention sweep: once now, then every hour.

    The sweep deletes entries older than the retention, so the hourly check has a daily
    effect and running it twice is harmless. Never raises: a failed start or cycle is
    logged and the bot starts anyway.
    """
    service = ctx.history_service
    if service is None:
        return None

    async def cycle() -> None:
        await service.sweep()

    @tasks.loop(hours=1)
    async def sweep_loop() -> None:
        await run_cycle("history sweep", cycle)

    try:
        sweep_loop.start()  # the first cycle runs right away: the sweep at start
    except Exception:
        logger.exception("History: could not start the retention sweep")
        return None
    return sweep_loop


async def _start_mirror(ctx: BotContext, bot: commands.Bot) -> None:
    """Start the Notion mirror worker once a Notion client exists (never without Notion).

    Not during maintenance: until the upgrade import succeeded ctx.mirror stays None,
    so changed() queues nothing and Notion is not written. Once started, every DJ
    whose logo is not in Notion yet is queued, so the worker retries the upload.
    The sync cycle (hand edits from Notion) is set up together with the worker.
    """
    if (
        ctx.mirror is None
        and ctx.notion_client is not None
        and ctx.db is not None
        and ctx.maintenance is None
    ):
        ctx.mirror = MirrorWorker(
            ctx.db,
            ctx.notion_client,
            ctx.log_service,
            name_resolver=lambda uid: getattr(bot.get_user(uid), "display_name", None),
        )
        ctx.mirror.start()
        await queue_unsynced_logos(ctx)
    if ctx.mirror is not None and ctx.sync_cycle is None:
        ctx.sync_cycle = SyncCycle(ctx, bot)


async def main() -> None:
    """Async entry point — configure, run migrations, open pool, start bot."""
    config = Config.from_env()
    _setup_logging(config.log_level)
    configure_guild(config.guild_id)

    ctx = BotContext(config=config)

    # Story 1.2: run migrations then open DB pool before Discord connects
    has_schema = await database_has_schema(config.postgres_url)
    ctx.database_was_new = None if has_schema is None else not has_schema
    await run_migrations(config.postgres_url)
    db = await create_pool(config)
    ctx.db = db
    from bot.services.admin_registry import AdminRegistry

    ctx.admins = AdminRegistry(config.admin_user_ids, db)
    await ctx.admins.load()

    ctx.poster_intent = await message_content_enabled(config.discord_bot_token)
    bot = create_bot(message_content=ctx.poster_intent)

    # Story 1.3: init AdminLogService and load cogs
    from bot.cogs.admin import AdminCog
    from bot.cogs.admins_cog import AdminsCog
    from bot.cogs.announcements_cog import AnnouncementsCog
    from bot.cogs.booking import BookingCog
    from bot.cogs.events import EventsCog
    from bot.cogs.onboarding import OnboardingCog
    from bot.cogs.outreach_cog import OutreachCog
    from bot.cogs.poster_cog import PosterCog
    from bot.cogs.schedule_cog import ScheduleCog
    from bot.cogs.setup import SetupCog
    from bot.log import AdminLogService

    ctx.log_service = AdminLogService(bot=bot, db=ctx.db)

    notion_api: NotionApi | None = None
    if config.notion_enabled:
        # Notion: ensure databases and views exist before Discord connects (Ruling 29)
        notion_api = NotionApi(config.notion_api_key, ctx.log_service)

        async def setup_notion() -> NotionClient:
            ids = await ensure_schema(
                notion_api, db, NOTION_CONFIG_GUILD_ID, config.notion_parent_page_id
            )
            await ensure_views(notion_api, db, NOTION_CONFIG_GUILD_ID, ids)
            return NotionClient(notion_api, ids)

        async def recover_notion() -> str | None:
            """Admin page: create a new set of databases now. Returns an error text or None."""
            await set_value(db, NOTION_CONFIG_GUILD_ID, RECREATE_APPROVED_KEY, "1")
            try:
                client = await setup_notion()
            except (NotionSchemaError, NotionWriteError) as exc:
                logger.error("Creating new Notion databases failed: %s", exc)
                await set_value(db, NOTION_CONFIG_GUILD_ID, RECREATE_APPROVED_KEY, "0")
                return str(exc)
            ctx.attach_notion(client)
            ctx.notion_problem = None
            trigger = texts.REBUILD_TRIGGER_CREATE
            if not await run_startup_rebuild_if_needed(ctx, trigger=trigger):
                await run_upgrade_import_if_needed(ctx)
            await post_upgrade_result(ctx)
            await _start_mirror(ctx, bot)
            await run_startup_recovery(ctx, trigger=trigger)
            await post_rebuild_result(ctx)
            logger.info("New Notion databases created after an admin approved it")
            return None

        try:
            ctx.notion_client = await setup_notion()
        except NotionDatabasesMissing as exc:
            # Do not replace the databases on our own (a 404 can be a lost share): keep
            # running without Notion and let an admin decide on the admin page.
            logger.error("Notion databases missing, waiting for an admin: %s", exc.detail)
            ctx.notion_problem = exc.detail
        except (NotionSchemaError, NotionWriteError) as exc:
            logger.error("Notion setup failed: %s", exc)
            await db.close()
            await notion_api.close()
            sys.exit(f"{NOTION_SETUP_FAILED} (Cause: {exc})")
        async def connect_notion() -> str | None:
            """Admin page retry: read the stored databases again. Error text or None."""
            try:
                client = await setup_notion()
            except NotionDatabasesMissing as exc:
                return exc.detail
            except (NotionSchemaError, NotionWriteError) as exc:
                return str(exc)
            ctx.attach_notion(client)
            ctx.notion_problem = None
            return None

        ctx.notion_recover = recover_notion
        ctx.notion_connect = connect_notion
        # Databases missing before the one-time import: paused until it ran (decision 8).
        await pause_if_import_pending(ctx)
        # An empty Postgres with events in Notion is rebuilt instead (R19).
        if not await run_startup_rebuild_if_needed(ctx):
            await run_upgrade_import_if_needed(ctx)
        await _start_mirror(ctx, bot)
        await run_startup_recovery(ctx)  # never raises

        async def start_mirror() -> None:
            await _start_mirror(ctx, bot)

        # A rebuild that ends a pause (failed upgrade or startup rebuild) starts the
        # mirror and sync cycle through this hook (bot/sync/rebuild.py).
        ctx.notion_start_mirror = start_mirror

    # Story 3.2: init LineupService after DB and log_service are ready
    from bot.services.lineup import LineupService
    from bot.ui.views import LineupPostView

    post_view = LineupPostView(ctx)
    bot.add_view(post_view)  # persistent: the button keeps working after restarts
    from bot.ui.log_reply import LogReplyView

    bot.add_view(LogReplyView(ctx))  # persistent: Reply works on old log entries
    from bot.ui.management_lineup import ManagementInfoView

    # persistent: the lineup info button; the lineup service gets this same instance
    management_info_view = ManagementInfoView(ctx)
    bot.add_view(management_info_view)
    from bot.ui.setup_wizard import registered_views

    for wizard_view in registered_views(ctx):  # persistent: the wizard works after restarts
        bot.add_view(wizard_view)
    # DJ onboarding conversation and profile: the service needs the bot for roles and names
    from bot.services.dj_conversation import DjConversationService
    from bot.ui import dj_profile
    from bot.ui.views import FallbackMenuView

    ctx.dj_conversations = DjConversationService(ctx, client=bot)
    from bot.services.menu import MenuService

    ctx.menu_service = MenuService(bot, ctx)
    for dj_view in dj_profile.registered_views(ctx):  # persistent: old DM buttons keep working
        bot.add_view(dj_view)
    bot.add_view(FallbackMenuView(ctx, all_buttons=True))  # persistent: menus after restarts
    from bot.ui.views import LineupEventPickView

    # persistent: the event buttons under a lineup work after restarts
    bot.add_view(LineupEventPickView([], ctx, all_buttons=True))
    ctx.lineup_service = LineupService(
        bot=bot,
        view=post_view,
        db=ctx.db,
        log_service=ctx.log_service,
    )
    from bot.services.management_lineup import ManagementLineupService

    ctx.management_lineup_service = ManagementLineupService(
        bot=bot,
        db=ctx.db,
        log_service=ctx.log_service,
        view=management_info_view,
    )
    # A hand-deleted lineup message is re-posted on the next refresh
    bot.add_listener(
        ctx.management_lineup_service.on_raw_message_delete, "on_raw_message_delete"
    )
    bot.add_listener(
        ctx.management_lineup_service.on_raw_bulk_message_delete, "on_raw_bulk_message_delete"
    )
    # Event posters and their review in the DJ management channel
    from bot.services.poster_backgrounds import BackgroundService
    from bot.services.posters import PosterService
    from bot.ui.poster_review import PosterReviewView

    poster_view = PosterReviewView(ctx)
    bot.add_view(poster_view)  # persistent: the review buttons work after restarts
    ctx.poster_service = PosterService(
        ctx, bot, BackgroundService(bot, ctx.db, ctx.log_service), view=poster_view
    )
    # Added as listeners: on_ready below stays in place
    for event_name in (
        "on_ready",
        "on_raw_message_delete",
        "on_raw_bulk_message_delete",
        "on_guild_channel_delete",
    ):
        bot.add_listener(getattr(ctx.poster_service, event_name), event_name)
    # DJ applications: Apply message, review messages and the Accept, Decline, Clear buttons
    from bot.services.dj_applications import DjApplicationService
    from bot.ui.dj_apply import ApplicationReviewView, ApplyView, ClearDeclineView

    dj_apply_view = ApplyView(ctx)
    dj_review_view = ApplicationReviewView(ctx)
    dj_clear_view = ClearDeclineView(ctx)
    for persistent_view in (dj_apply_view, dj_review_view, dj_clear_view):
        bot.add_view(persistent_view)  # persistent: the buttons work after restarts
    ctx.dj_application_service = DjApplicationService(
        ctx, bot, dj_review_view, dj_apply_view, dj_clear_view
    )
    for event_name, listener in (
        ("on_raw_message_delete", ctx.dj_application_service.on_raw_message_delete),
        ("on_raw_bulk_message_delete", ctx.dj_application_service.on_raw_bulk_message_delete),
        ("on_member_remove", ctx.dj_application_service.member_left),
    ):
        bot.add_listener(listener, event_name)
    from bot.services.schedule import ScheduleService

    ctx.schedule_service = ScheduleService(ctx)

    from bot.services.announcements import AnnouncementService

    ctx.announcement_service = AnnouncementService(
        bot, ctx.db, ctx.log_service, posters=ctx.poster_service, ctx=ctx
    )

    from bot.services.discord_events import DiscordEventService

    ctx.discord_event_service = DiscordEventService(
        bot, ctx.db, ctx.log_service, posters=ctx.poster_service, ctx=ctx
    )

    # Story 5.1: init OutreachService after log_service is ready
    from bot.services.outreach import OutreachService
    ctx.outreach_service = OutreachService(
        bot=bot,
        db=ctx.db,
        log_service=ctx.log_service,
    )

    # Story 5.4: init RemindersService after log_service is ready
    from bot.services.reminders import RemindersService
    ctx.reminders_service = RemindersService(
        bot=bot,
        db=ctx.db,
        log_service=ctx.log_service,
    )

    # Story 6.3: init AdminBookingService
    from bot.services.admin_booking import AdminBookingService
    ctx.admin_booking_service = AdminBookingService(
        bot=bot,
        db=ctx.db,
        log_service=ctx.log_service,
        ctx=ctx,
    )

    from bot.services.dj_admin import DjAdminService
    ctx.dj_admin_service = DjAdminService(ctx, bot)

    from bot.services.dj_transfer import DjTransferService
    ctx.dj_transfer_service = DjTransferService(ctx, ctx.dj_admin_service)

    from bot.services.event_cancel import EventCancelService
    ctx.event_cancel_service = EventCancelService(ctx, bot)

    # Admin history: the recorder and its retention sweep (at start, then hourly)
    from bot.services.history import HistoryService
    ctx.history_service = HistoryService(ctx.db, lambda: home_guild_id(bot))
    history_sweep = start_history_sweep(ctx)

    _add_cog(bot, OnboardingCog(ctx))
    _add_cog(bot, BookingCog(ctx))
    _add_cog(bot, OutreachCog(ctx))
    _add_cog(bot, AdminCog(ctx))
    _add_cog(bot, EventsCog(ctx))
    _add_cog(bot, SetupCog(ctx))
    _add_cog(bot, ScheduleCog(ctx))
    _add_cog(bot, AnnouncementsCog(ctx))
    _add_cog(bot, PosterCog(ctx))

    from bot.services.admin_management import AdminManagementService
    _add_cog(bot, AdminsCog(ctx, AdminManagementService(ctx, bot)))

    startup_dm_sent = False

    @bot.event
    async def on_ready() -> None:  # noqa: RUF029
        nonlocal startup_dm_sent
        logger.info("Bot ready")
        # The time zone is a guild-level setting, so it can only load once guilds are known.
        home_id = home_guild_id(bot)  # also logs a warning when there is no clear server
        if home_id is not None:
            try:
                await load_stored_timezone(ctx.db, home_id)
            except Exception:
                logger.warning("Could not load the stored time zone", exc_info=True)
        # on_ready fires again on every reconnect: the admin DM goes out once per process
        if not startup_dm_sent:
            startup_dm_sent = True
            # Recover from a failed startup load so cogs see the added admins.
            try:
                if ctx.admins is not None:
                    await ctx.admins.ensure_loaded()
            except Exception:
                logger.warning("Could not load the added admins", exc_info=True)
            # Only who may run /setup is asked to run it: owners and admins with the right
            setup_admins = [i for i in ctx.admin_ids() if ctx.can(i, "setup")]
            await notify_admins_if_idle(bot, ctx.db, setup_admins)
            await post_new_rights_notice(ctx)
            if ctx.notion_problem and ctx.log_service is not None:
                try:
                    await ctx.log_service.log_attention(
                        texts.LOG_NOTION_MISSING_TITLE,
                        texts.log_notion_missing_text(
                            ctx.notion_problem, paused=ctx.maintenance is not None
                        ),
                        texts.LOG_NOTION_MISSING_TODO,
                    )
                except Exception:
                    logger.warning("Could not post the missing Notion databases", exc_info=True)
            await post_upgrade_result(ctx)
            await post_rebuild_result(ctx)
            # Post or repair the Apply message and the review messages; never raises
            dj_applications = ctx.dj_application_service
            if dj_applications is not None:
                for step in (dj_applications.sync_apply_message, dj_applications.reconcile):
                    try:
                        await step()
                    except Exception:
                        logger.warning("DJ applications: startup step failed", exc_info=True)

    install_stop_handlers(bot)
    runner = await start_admin_page(ctx, bot)
    try:
        await bot.start(config.discord_bot_token)
    finally:
        if not bot.is_closed():
            try:  # also after a failed login: closes the HTTP session of the bot
                await bot.close()
            except Exception:
                logger.warning("Could not close the Discord connection", exc_info=True)
        await stop_admin_page(runner)
        if history_sweep is not None:
            history_sweep.cancel()
        if ctx.mirror is not None:
            await ctx.mirror.stop()
            logger.info("Notion mirror worker stopped.")
        if ctx.db is not None:
            await ctx.db.close()
            logger.info("asyncpg pool closed.")
        if notion_api is not None:
            await notion_api.close()
            logger.info("Notion API client closed.")


if __name__ == "__main__":
    asyncio.run(main())
