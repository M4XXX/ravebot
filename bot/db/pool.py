"""asyncpg connection pool setup and Alembic migration runner.

Called once at startup in bot/main.py before bot.start():
  1. run_migrations(postgres_url) — subprocess: alembic upgrade head
  2. ctx.db = await create_pool(config)  — opens asyncpg pool

Migration runner uses subprocess to avoid event-loop conflicts with Alembic's
internal asyncio.run() call in migrations/env.py.

Runtime DB access uses the returned asyncpg pool via BotContext.db.
SQLAlchemy is NOT used at runtime — only in migrations/env.py.

[Source: architecture.md#Data Architecture — Schema Migrations: Run-on-Startup]
[Source: architecture.md#asyncpg Connection Pool: Configurable min/max]
[Source: story 1-2-database-pool-migrations-config-table.md]
"""
import asyncio
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import asyncpg

if TYPE_CHECKING:
    from bot.config import Config

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]  # holds alembic.ini and migrations/
COMMAND_TIMEOUT_SECONDS = 60  # no query may hold a pool connection forever


def redact_url(url: str) -> str:
    """The database URL without user name and password, for messages and logs."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or "?"
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{host}{port}{parts.path}"
    except ValueError:
        return "(unreadable URL)"


async def run_alembic(postgres_url: str, *args: str) -> tuple[bool, str]:
    """Run one alembic command (for example "upgrade", "head") in a subprocess.

    Returns (ok, detail); detail is the error text when it failed. Each alembic run is
    one transaction on PostgreSQL, so a failed run changes nothing.
    """
    env = {**os.environ, "POSTGRES_URL": postgres_url}
    result = await asyncio.to_thread(
        subprocess.run,  # noqa: S603
        [sys.executable, "-m", "alembic", "-c", str(PROJECT_ROOT / "alembic.ini"), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=PROJECT_ROOT,
    )
    if result.returncode != 0:
        logger.error(
            "alembic %s failed:\nstdout: %s\nstderr: %s", args, result.stdout, result.stderr
        )
        return False, result.stderr.strip() or result.stdout.strip()
    return True, ""


def revision_order() -> list[str]:
    """All migration revisions, oldest first."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(Config(str(PROJECT_ROOT / "alembic.ini")))
    return [rev.revision for rev in reversed(list(script.walk_revisions()))]


async def database_has_schema(postgres_url: str) -> bool | None:
    """Whether the database already holds the bot's tables; None when it cannot be told.

    Call it before ``run_migrations``: afterwards the tables always exist. Never raises.
    """
    try:
        conn = await asyncpg.connect(dsn=postgres_url, timeout=COMMAND_TIMEOUT_SECONDS)
        try:
            table = await conn.fetchval("SELECT to_regclass('public.alembic_version')::text")
        finally:
            await conn.close()
    except Exception:
        logger.debug("Could not check the database before the migrations", exc_info=True)
        return None
    return table is not None


async def run_migrations(postgres_url: str) -> None:
    """Run Alembic migrations via subprocess before the asyncpg pool is opened.

    Invokes `python -m alembic upgrade head` as a subprocess so that
    migrations/env.py can safely call asyncio.run() without conflicting
    with the already-running event loop in bot/main.py.

    Exits with a descriptive message if migrations fail (e.g. DB unreachable,
    schema conflict, or Alembic misconfiguration).

    Args:
        postgres_url: The PostgreSQL connection string from POSTGRES_URL env var.
    """
    logger.info("Running database migrations (alembic upgrade head)...")
    # Run in thread executor so the event loop is not blocked while the
    # subprocess executes (correct async pattern even for startup-only code).
    env = {**os.environ, "POSTGRES_URL": postgres_url}
    result = await asyncio.to_thread(
        subprocess.run,  # noqa: S603
        [sys.executable, "-m", "alembic", "-c", str(PROJECT_ROOT / "alembic.ini"),
         "upgrade", "head"],
        capture_output=True,
        text=True,
        env=env,
        cwd=PROJECT_ROOT,
    )
    if result.returncode != 0:
        error_detail = result.stderr.strip() or result.stdout.strip()
        logger.error("Migration failed:\nstdout: %s\nstderr: %s", result.stdout, result.stderr)
        sys.exit(
            f"Database migration failed. Is PostgreSQL reachable?\n"
            f"Check POSTGRES_URL and ensure the database exists.\n"
            f"Error: {error_detail}"
        )
    logger.info("Migrations complete.")


async def create_pool(config: "Config") -> asyncpg.Pool:
    """Create and return a configured asyncpg connection pool.

    Pool sizing is sourced from config (DB_POOL_MIN / DB_POOL_MAX env vars,
    defaulting to min=5 / max=20 as per architecture spec).

    Exits with a descriptive error if PostgreSQL is unreachable or the
    database does not exist — bot cannot operate without a DB connection.

    Args:
        config: Immutable bot configuration loaded from env vars.

    Returns:
        An open asyncpg Pool ready for use via BotContext.db.

    [Source: architecture.md#asyncpg Connection Pool: Configurable min/max]
    """
    logger.info(
        "Opening asyncpg connection pool (min=%d, max=%d)...",
        config.db_pool_min,
        config.db_pool_max,
    )
    try:
        pool = await asyncpg.create_pool(
            dsn=config.postgres_url,
            min_size=config.db_pool_min,
            max_size=config.db_pool_max,
            command_timeout=COMMAND_TIMEOUT_SECONDS,
        )
    except (OSError, asyncpg.PostgresConnectionError, asyncpg.InvalidCatalogNameError) as exc:
        sys.exit(
            f"Failed to connect to PostgreSQL. Cannot start bot.\n"
            f"Check POSTGRES_URL: {redact_url(config.postgres_url)}\n"
            f"Error: {exc}"
        )
    if pool is None:
        sys.exit(
            "asyncpg.create_pool() returned None unexpectedly. "
            "Check POSTGRES_URL and database availability."
        )
    logger.info("asyncpg pool opened successfully.")
    return pool
