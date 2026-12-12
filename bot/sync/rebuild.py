"""Rebuild Postgres from Notion (disaster recovery) and the startup recovery cases.

``rebuild_from_notion`` replaces events, slots, DJs and the Bot data tables with what
Notion holds: safety export, maintenance on, ``import_from_notion(mode="replace")``
(one transaction, which also restores the Bot data rows), then the DJ logos are
downloaded from Notion (its file URLs are signed and expire), maintenance off and a
summary in the admin log. ``web_admins`` is never touched. Logos normally flow from
Postgres to Notion only; this is the one exception, and the restored logos are marked
synced so the mirror does not upload them again.

``run_startup_rebuild_if_needed`` runs instead of the upgrade import when Postgres is
empty and Notion holds events (R19). ``run_startup_recovery`` runs after the upgrade
import:
- Postgres empty (no DJs, no events) and Notion holds events: rebuild.
- Postgres filled and Notion empty (no events, no DJs, e.g. a fresh set of databases):
  forget the stale mirror rows and queue everything for Notion (``resync_all``).
Neither runs without Notion. A failure is logged; startup goes on.
"""
import contextlib
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from bot import maintenance
from bot.backup.export import write_safety_export
from bot.db.config import get_value
from bot.results import ActionResult
from bot.services.logo import LogoError, download_logo_file
from bot.sync.mirror_start import ensure_mirror
from bot.sync.notion_import import (
    CONFIG_GUILD_ID,
    PG_TRUTH_IMPORTED_KEY,
    ImportResult,
    import_from_notion,
)
from bot.ui import texts

__all__ = [
    "PG_TRUTH_IMPORTED_KEY",
    "RebuildReport",
    "post_rebuild_result",
    "rebuild_from_notion",
    "run_startup_rebuild_if_needed",
    "run_startup_recovery",
]

logger = logging.getLogger(__name__)

SAFETY_EXPORT_REASON = "before-rebuild"

_LOGO_REASONS = {
    "too_big": "the file is too large",
    "not_image": "not a PNG or JPEG image",
    "bad_source": "not a web link",
    "download_failed": "the download failed",
}


@dataclass
class RebuildReport:
    result: ImportResult
    logo_failures: list[str] = field(default_factory=list)
    trigger: str | None = None  # why it started by itself; None for the admin page button
    database_was_new: bool | None = None
    replaced: tuple[int, int] | None = None  # events and DJs before the rebuild
    booked: int | None = None
    safety_file: str = ""


async def rebuild_from_notion(
    ctx: Any, *, post_result: bool = True, trigger: str | None = None
) -> ActionResult:
    """Replace the database content with Notion's; see the module docstring.

    Refusals (no Notion, another import or rebuild running (R20), failed safety export)
    change nothing. A rebuild is allowed while the bot is paused after a failed upgrade
    import; a successful one ends that pause (maintenance and sync_problem cleared), a
    failed one keeps it.
    With ``post_result`` False the summary waits in ``ctx.rebuild_report`` for
    ``post_rebuild_result`` (startup: Discord is not connected yet).
    """
    pool, client = ctx.db, ctx.notion_client
    if pool is None or client is None:
        return ActionResult(False, texts.REBUILD_NO_NOTION)
    claim = maintenance.try_claim("rebuild")
    if claim is None:
        return ActionResult(False, texts.OPERATION_BUSY)
    with claim:
        paused = ctx.maintenance  # set after a failed upgrade import
        report = None
        ctx.maintenance = texts.MAINTENANCE
        try:
            try:
                path = await write_safety_export(pool, SAFETY_EXPORT_REASON)
            except Exception:
                logger.exception("The safety export before the rebuild failed")
                return ActionResult(False, texts.REBUILD_SAFETY_FAILED)
            logger.info("Safety export written to %s", path)
            before = await _counts(
                pool,
                "SELECT (SELECT count(*) FROM events) AS events,"
                " (SELECT count(*) FROM djs) AS djs",
            )
            async with contextlib.AsyncExitStack() as stack:
                if ctx.sync_cycle is not None:
                    # A running Notion cycle must not compare its snapshot with the new data.
                    await stack.enter_async_context(ctx.sync_cycle.exclusive())
                report = await _import_and_restore_logos(ctx)
            report.trigger = trigger
            report.database_was_new = getattr(ctx, "database_was_new", None)
            report.safety_file = Path(path).name
            if before is not None:
                report.replaced = (before["events"], before["djs"])
            after = await _counts(
                pool,
                "SELECT count(*) AS booked FROM slot_locks WHERE discord_user_id IS NOT NULL",
            )
            report.booked = None if after is None else after["booked"]
        finally:
            if report is not None and report.result.ok:
                ctx.maintenance = None
                ctx.sync_problem = None
            else:
                ctx.maintenance = paused
    if report is not None and report.result.ok:
        await maintenance.resync_dj_applications(ctx)
    ctx.rebuild_report = report
    if report is None:  # not reached: without a report the import raised above
        return ActionResult(False, texts.REBUILD_FAILED)
    if report.result.ok:
        await ensure_mirror(ctx, "the rebuild")
    if post_result:
        await post_rebuild_result(ctx)
    result = report.result
    if not result.ok:
        return ActionResult(False, texts.REBUILD_FAILED)
    return ActionResult(
        True,
        texts.rebuild_done_message(
            result.events, result.slots, result.djs, len(report.logo_failures)
        ),
    )


async def _counts(pool: Any, query: str) -> Any:
    """One row of counts for the log entry, or None: a count never stops a rebuild."""
    try:
        return await pool.fetchrow(query)
    except Exception:
        logger.warning("Could not count the rows for the rebuild log", exc_info=True)
        return None


async def _import_and_restore_logos(ctx: Any) -> RebuildReport:
    pool = ctx.db
    try:
        result = await import_from_notion(pool, ctx.notion_client, mode="replace")
    except Exception as exc:
        logger.exception("The rebuild from Notion failed")
        result = ImportResult(False, 0, 0, 0, [f"The rebuild failed: {exc}"])
    if not result.ok:
        logger.error("The rebuild from Notion failed: %s", "; ".join(result.problems[:10]))
        return RebuildReport(result)
    logger.info(
        "Rebuilt %d events, %d slots and %d DJs from Notion",
        result.events, result.slots, result.djs,
    )
    try:
        failures = await _restore_logos(pool, result.logos)
    except Exception:
        logger.exception("Restoring the logos from Notion failed")
        failures = [f"{len(result.logos)} logos: the restore failed"]
    if ctx.mirror is not None:
        ctx.mirror.notify()  # rows the import queued (new guest ids, missing slot rows)
    return RebuildReport(result, failures)


async def _restore_logos(pool: Any, logos: dict[int, tuple[str, str]]) -> list[str]:
    """Store each DJ's Notion logo; returns one line per logo that could not be stored."""
    if not logos:
        return []
    rows = await pool.fetch(
        "SELECT discord_user_id, dj_name FROM djs WHERE discord_user_id = ANY($1::bigint[])",
        list(logos),
    )
    names = {r["discord_user_id"]: r["dj_name"] for r in rows}
    failures: list[str] = []
    async with httpx.AsyncClient() as http:
        for dj_id, (kind, url) in logos.items():
            label = f"'{names.get(dj_id, dj_id)}'"
            try:
                if kind == "external":
                    if not url.lower().startswith(("https://", "http://")):
                        raise LogoError("bad_source")
                    # A link stays a link; logo_synced: Notion already holds it.
                    await pool.execute(
                        "UPDATE djs SET logo_url = $2, logo_image = NULL, logo_synced = true"
                        " WHERE discord_user_id = $1",
                        dj_id, url,
                    )
                    continue
                image = await download_logo_file(url, client=http)
                await pool.execute(
                    "UPDATE djs SET logo_image = $2, logo_url = NULL, logo_synced = true"
                    " WHERE discord_user_id = $1",
                    dj_id, image,
                )
            except LogoError as exc:
                logger.warning("Logo of DJ %s not restored: %s", dj_id, exc.reason)
                failures.append(f"{label}: {_LOGO_REASONS.get(exc.reason, exc.reason)}")
            except Exception:
                logger.exception("Storing the logo of DJ %s failed", dj_id)
                failures.append(f"{label}: it could not be stored")
    return failures


async def post_rebuild_result(ctx: Any) -> None:
    """Post a waiting rebuild summary to the admin log once. Never raises."""
    report, ctx.rebuild_report = ctx.rebuild_report, None
    log_service = ctx.log_service
    if report is None or log_service is None:
        return
    result = report.result
    try:
        if not result.ok:
            what = texts.log_rebuild_failed_text(
                [texts.escape_text(p) for p in result.problems]
            )
            if report.trigger is not None:
                what = texts.log_rebuild_why_text(report.trigger, report.database_was_new) + what
            await log_service.log_attention(
                texts.LOG_REBUILD_FAILED_TITLE, what, texts.LOG_REBUILD_FAILED_TODO
            )
            return
        notes = [texts.escape_text(n) for n in result.notes]
        failures = [texts.escape_text(f) for f in report.logo_failures]
        if report.trigger is None:
            await log_service.log_notice(
                texts.LOG_REBUILD_DONE_TITLE,
                texts.log_rebuild_done_text(
                    result.events, result.slots, result.djs, report.booked,
                    report.replaced, report.safety_file, notes, failures,
                ),
            )
            return
        await log_service.log_attention(
            texts.LOG_REBUILD_AUTO_TITLE,
            texts.log_rebuild_auto_text(
                report.trigger, report.database_was_new,
                result.events, result.slots, result.djs, report.booked,
                len(result.logos) - len(report.logo_failures), result.bot_rows,
                notes, failures,
            ),
            texts.LOG_REBUILD_AUTO_TODO,
        )
    except Exception:
        logger.warning("Could not post the rebuild result", exc_info=True)


# --- startup cases ---


async def _pg_empty(pool: Any) -> bool:
    return not await pool.fetchval(
        "SELECT EXISTS (SELECT 1 FROM djs) OR EXISTS (SELECT 1 FROM events)"
    )


async def run_startup_rebuild_if_needed(
    ctx: Any, *, trigger: str = texts.REBUILD_TRIGGER_START
) -> bool:
    """R19: before the upgrade import, an empty Postgres with events in Notion is rebuilt.

    Applies while the upgrade import has not finished (a lost database has lost that
    mark too): no ``djs`` and no ``events`` rows and Notion holds events. The rebuild
    replaces the upgrade import and, once it succeeds, marks the upgrade done. A failed
    rebuild pauses the bot like a failed upgrade import (maintenance, sync_problem) and
    leaves the mark unset, so the next start tries again. Returns True when it ran (the
    caller then skips the upgrade import). Never raises.
    """
    pool, client = ctx.db, ctx.notion_client
    if pool is None or client is None:
        return False
    try:
        if await get_value(pool, CONFIG_GUILD_ID, PG_TRUTH_IMPORTED_KEY) == "1":
            return False
        if not await _pg_empty(pool) or not await client.has_rows("events"):
            return False
    except Exception:
        logger.exception("The startup check for a rebuild from Notion failed")
        return False
    await _startup_rebuild(ctx, trigger)
    return True


async def _startup_rebuild(ctx: Any, trigger: str) -> None:
    """Rebuild at startup (Postgres empty, Notion holds events); pause when it fails.

    A failed rebuild leaves an empty Postgres: the bot is paused like after a failed
    upgrade import (maintenance, sync_problem), so the poll neither takes Notion rows in
    one by one nor trashes the Bot data pages a later rebuild needs.
    """
    logger.warning("The database is empty and Notion holds events: rebuilding from Notion")
    try:
        result = await rebuild_from_notion(ctx, post_result=False, trigger=trigger)
    except Exception as exc:
        logger.exception("The startup rebuild from Notion failed")
        result = ActionResult(False, str(exc))
    if not result.ok:
        report = ctx.rebuild_report
        problems = report.result.problems if report is not None else [result.message]
        ctx.maintenance = texts.MAINTENANCE
        ctx.sync_problem = "; ".join(problems[:10]) or result.message


async def run_startup_recovery(
    ctx: Any, *, trigger: str = texts.REBUILD_TRIGGER_START
) -> None:
    """The two startup cases of the module docstring. Never raises."""
    pool, client = ctx.db, ctx.notion_client
    if pool is None or client is None or ctx.maintenance:
        return
    try:
        if await get_value(pool, CONFIG_GUILD_ID, PG_TRUTH_IMPORTED_KEY) != "1":
            return  # the upgrade import has not finished
        if await _pg_empty(pool):
            if await client.has_rows("events"):
                await _startup_rebuild(ctx, trigger)
            return
        if await client.has_rows("events") or await client.has_rows("djs"):
            return
        await _fill_empty_notion(ctx)
    except Exception:
        logger.exception("The startup check of Postgres against Notion failed")


async def _fill_empty_notion(ctx: Any) -> None:
    cycle = ctx.sync_cycle
    if cycle is None:  # the mirror is not running: nothing could write Notion
        return
    async with cycle.exclusive():
        # Mirror rows point at pages Notion no longer holds (or at an abandoned set of
        # databases): forget them, so the worker creates new pages.
        await ctx.db.execute("DELETE FROM notion_mirror")
        count = await cycle.resync_all()
    logger.warning("Notion is empty: %d records are queued to fill it from the database", count)
