"""Tests for bot/db/pool.py — asyncpg pool setup and Alembic migration runner.

[Source: story 1-2-database-pool-migrations-config-table.md]
"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.db.pool import create_pool, database_has_schema, run_migrations


class TestCreatePool:
    """Tests for create_pool() — asyncpg pool initialisation."""

    @pytest.mark.asyncio
    async def test_creates_pool_with_config_sizes(self, mock_config):
        """Pool is created using min_size and max_size from config (AC: 3)."""
        mock_pool = MagicMock()
        with patch("asyncpg.create_pool", new=AsyncMock(return_value=mock_pool)) as mock_create:
            result = await create_pool(mock_config)
            mock_create.assert_called_once_with(
                dsn=mock_config.postgres_url,
                min_size=mock_config.db_pool_min,
                max_size=mock_config.db_pool_max,
                command_timeout=60,
            )
            assert result is mock_pool

    @pytest.mark.asyncio
    async def test_exits_on_os_error(self, mock_config):
        """OSError (connection refused) causes sys.exit with POSTGRES_URL in message (AC: 4)."""
        with patch("asyncpg.create_pool", new=AsyncMock(side_effect=OSError("Connection refused"))):
            with pytest.raises(SystemExit) as exc_info:
                await create_pool(mock_config)
            assert "POSTGRES_URL" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_exits_with_descriptive_message_on_pg_error(self, mock_config):
        """PostgresConnectionError causes sys.exit with descriptive message (AC: 4)."""
        import asyncpg as apg

        with patch(
            "asyncpg.create_pool",
            new=AsyncMock(side_effect=apg.PostgresConnectionError("bad connection")),
        ):
            with pytest.raises(SystemExit) as exc_info:
                await create_pool(mock_config)
            assert "POSTGRES_URL" in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_exits_when_pool_returns_none(self, mock_config):
        """None return from asyncpg.create_pool triggers sys.exit (defensive guard)."""
        with patch("asyncpg.create_pool", new=AsyncMock(return_value=None)):
            with pytest.raises(SystemExit):
                await create_pool(mock_config)


class TestRunMigrations:
    """Tests for run_migrations() — Alembic subprocess runner."""

    @pytest.mark.asyncio
    async def test_exits_on_nonzero_returncode(self, mock_config):
        """Non-zero subprocess returncode causes sys.exit with descriptive message (AC: 4)."""
        failed = MagicMock()
        failed.returncode = 1
        failed.stderr = "could not connect to server"
        failed.stdout = ""
        with patch("subprocess.run", return_value=failed):
            with pytest.raises(SystemExit) as exc_info:
                await run_migrations(mock_config.postgres_url)
            msg = str(exc_info.value)
            assert "migration" in msg.lower() or "PostgreSQL" in msg

    @pytest.mark.asyncio
    async def test_succeeds_on_zero_returncode(self, mock_config):
        """Zero returncode means migrations ran without error — no exception raised (AC: 1)."""
        success = MagicMock()
        success.returncode = 0
        success.stdout = "INFO  [alembic.runtime.migration] Running upgrade -> 0001"
        with patch("subprocess.run", return_value=success):
            # Should not raise
            await run_migrations(mock_config.postgres_url)

    @pytest.mark.asyncio
    async def test_passes_postgres_url_to_subprocess_env(self, mock_config):
        """POSTGRES_URL is forwarded to the subprocess environment."""
        success = MagicMock()
        success.returncode = 0
        success.stdout = ""
        with patch("subprocess.run", return_value=success) as mock_sub:
            await run_migrations(mock_config.postgres_url)
            call_kwargs = mock_sub.call_args
            env_passed = call_kwargs.kwargs.get("env") or call_kwargs[1].get("env")
            assert env_passed is not None
            assert env_passed["POSTGRES_URL"] == mock_config.postgres_url


def test_redact_url_hides_user_and_password() -> None:
    from bot.db.pool import redact_url

    assert redact_url("postgresql://bot:s3cret@db:5432/rave") == "postgresql://db:5432/rave"
    assert "s3cret" not in redact_url("postgres://u:s3cret@h/x")


@pytest.mark.asyncio
async def test_connect_error_message_has_no_password(mock_config):
    from dataclasses import replace

    from bot.db.pool import create_pool

    config = replace(mock_config, postgres_url="postgresql://bot:s3cret@db/rave")
    with patch("asyncpg.create_pool", new=AsyncMock(side_effect=OSError("refused"))):
        with pytest.raises(SystemExit) as exc_info:
            await create_pool(config)
    assert "s3cret" not in str(exc_info.value)
    assert "db/rave" in str(exc_info.value)


@pytest.mark.parametrize(("table", "expected"), [("alembic_version", True), (None, False)])
async def test_database_has_schema(table, expected) -> None:  # noqa: ANN001
    conn = AsyncMock()
    conn.fetchval.return_value = table
    with patch("bot.db.pool.asyncpg.connect", new=AsyncMock(return_value=conn)):
        assert await database_has_schema("postgresql://x") is expected
    conn.close.assert_awaited_once()


async def test_database_has_schema_is_unknown_when_unreachable() -> None:
    with patch("bot.db.pool.asyncpg.connect", new=AsyncMock(side_effect=OSError("down"))):
        assert await database_has_schema("postgresql://x") is None
