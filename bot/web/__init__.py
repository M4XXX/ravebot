"""Web admin page: start and stop helpers used by bot.main."""
import asyncio
import contextlib
import logging
import secrets
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from bot.context import BotContext

logger = logging.getLogger(__name__)

HOST = "0.0.0.0"  # noqa: S104  (the page is reached from the local network)

_ON = ("true", "1", "yes", "on")
_OFF = ("", "false", "0", "no", "off")


async def start_admin_page(ctx: "BotContext", bot: Any) -> web.AppRunner | None:
    """Start the admin page. Returns the runner, or None when it is off or cannot start.

    Never raises and never logs the password.
    """
    password = ctx.config.admin_page_password
    if not password:
        logger.info("Admin page is off (ADMIN_PAGE_PASSWORD is not set).")
        return None

    raw_port = ctx.config.admin_page_port
    try:
        port = int(raw_port)
        if not 1 <= port <= 65535:
            raise ValueError(raw_port)
    except ValueError:
        logger.error(
            "Admin page not started: ADMIN_PAGE_PORT must be a number from 1 to 65535, got %r.",
            raw_port,
        )
        return None

    # An unclear value must not end in an unencrypted page
    switch = str(getattr(ctx.config, "admin_page_https", "")).strip().lower()
    if switch not in _ON + _OFF:
        logger.error(
            "Admin page not started: ADMIN_PAGE_HTTPS must be true or false, got %r.", switch
        )
        return None
    https = switch in _ON

    runner: web.AppRunner | None = None
    try:
        from bot.web.app import create_app
        from bot.web.auth import COOKIE_NAME
        from bot.web.service import AdminPageService

        history = getattr(ctx, "record_history", None)
        context = None
        directory = None
        if https:  # HTTPS or nothing: a failure here leaves the page off
            from bot.backup.export import backup_dir
            from bot.web import tls

            try:
                directory = backup_dir() / "tls"
                context = tls.server_context(directory)
            except OSError as exc:  # not the port: say what really failed
                logger.error("Admin page could not start: no certificate (%s)", exc)
                return None
        # Browsers share cookies between the ports of one host, so every running page
        # takes its own name. Sessions end at a restart anyway, so it may change then.
        app = create_app(
            AdminPageService(ctx, bot, history=history),
            password,
            cookie_name=f"{COOKIE_NAME}_{secrets.token_hex(4)}",
            secure_cookie=https,
        )
        if context is not None and directory is not None:
            app.cleanup_ctx.append(_renewal(context, directory))
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, HOST, port, ssl_context=context)
        await site.start()
    except Exception as exc:
        if isinstance(exc, OSError):
            logger.error(
                "Admin page not started: could not listen on port %s (%s).", port, exc
            )
        else:
            logger.error("Admin page could not start: %s", exc)
        if runner is not None:
            try:
                await runner.cleanup()
            except Exception:
                logger.warning("Admin page cleanup failed", exc_info=True)
        return None
    logger.info("Admin page listening on port %d.", port)
    if https:
        logger.info("Admin page uses HTTPS only: open it with https://")
    return runner


def _renewal(context: Any, directory: Any) -> Any:
    """Runs the daily certificate check for as long as the page runs."""

    async def run(app: web.Application) -> Any:
        from bot.web import tls

        task = asyncio.create_task(tls.keep_renewed(context, directory))
        yield
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    return run


async def stop_admin_page(runner: web.AppRunner | None) -> None:
    """Stop the admin page if it runs. Never raises."""
    if runner is None:
        return
    try:
        await runner.cleanup()
        logger.info("Admin page stopped.")
    except Exception:
        logger.warning("Stopping the admin page failed", exc_info=True)
