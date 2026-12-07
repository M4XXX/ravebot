"""Fixtures for the opt-in real-SQL tests (see tests/pg/__init__.py for how to run them)."""
import pytest

from bot.services.admin_rights import RIGHTS
from tests.pg import URL, run_alembic

TABLES = (
    "slot_locks, reminders_sent, outreach_contacts, outreach_sequences, dj_conversations, "
    "djs, config, web_admins, fully_booked_events, log_replies, setup_drafts, "
    "manual_events, events, notion_mirror, notion_outbox, sync_issues, schedule_rules, "
    "management_lineup_messages, dj_channel_lineup_posts, dm_menus, announcement_rules, "
    "announcement_posts, poster_templates, poster_presets, poster_assets, "
    "poster_backgrounds, posters, poster_votes, discord_events, admin_rights, "
    "admin_right_defaults, admin_right_announced, "
    "dj_applications, admin_history"
)


def pytest_collection_modifyitems(config, items):
    for item in items:
        if "tests/pg/" in str(item.fspath).replace("\\", "/"):
            item.add_marker(pytest.mark.pg)
            if not URL:
                item.add_marker(pytest.mark.skip(reason="RAVEBOT_TEST_POSTGRES_URL not set"))


@pytest.fixture(scope="session")
def schema():
    if not URL:
        pytest.skip("RAVEBOT_TEST_POSTGRES_URL not set")
    run_alembic("downgrade", "base")
    run_alembic("upgrade", "head")
    yield
    run_alembic("downgrade", "base")


@pytest.fixture
async def pool(schema):
    import asyncpg

    pool = await asyncpg.create_pool(URL, min_size=1, max_size=6)
    async with pool.acquire() as conn:
        await conn.execute(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE")
        await conn.execute("ALTER SEQUENCE guest_dj_id_seq RESTART")
        # Keep every right allowed so tests that add admins keep working.
        await conn.execute(
            "INSERT INTO admin_right_defaults (right_key, allowed) "
            "SELECT k, TRUE FROM unnest($1::text[]) AS k",
            [r.key for r in RIGHTS],
        )
    yield pool
    await pool.close()
