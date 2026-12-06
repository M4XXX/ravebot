"""Tests for the admin history recorder, registry and sweep (bot/services/history*.py)."""
import datetime
import logging
from types import SimpleNamespace

import pytest

from bot.context import BotContext
from bot.services import history as history_mod
from bot.services.admin_rights import OWNER_ONLY_COMMANDS, RIGHTS
from bot.services.history import (
    OWNER,
    RETENTION_DAYS,
    Actor,
    HistoryService,
    actor_from,
    shorten,
)
from bot.services.history_actions import ACTIONS, AREAS, Action

GUILD = 77
UTC = datetime.UTC


class FakeRepo:
    """In-memory admin_history rows standing in for bot.db.history."""

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.fail = False

    async def insert(self, db, **values):
        if self.fail:
            raise RuntimeError("database down")
        row = dict(values, id=len(self.rows) + 1, at=values.get("at") or datetime.datetime.now(UTC))
        self.rows.append(row)
        return row["id"]

    async def delete_older_than(self, db, cutoff):
        if self.fail:
            raise RuntimeError("database down")
        before = len(self.rows)
        self.rows = [r for r in self.rows if r["at"] >= cutoff]
        return before - len(self.rows)


@pytest.fixture
def repo(monkeypatch):
    fake = FakeRepo()
    monkeypatch.setattr(history_mod.db_history, "insert", fake.insert)
    monkeypatch.setattr(history_mod.db_history, "delete_older_than", fake.delete_older_than)
    return fake


def _service(guild: int | None = GUILD) -> HistoryService:
    return HistoryService(object(), lambda: guild)


ADMIN = Actor("admin", 42, "Mara")


# --- shorten -------------------------------------------------------------------------


def test_shorten_none_stays_none():
    assert shorten(None) is None


def test_shorten_short_value_is_stripped_only():
    assert shorten("  Techno  ") == "Techno"
    assert shorten(5) == "5"


def test_shorten_long_value_ends_with_dots_and_fits_limit():
    value = "x" * 300
    result = shorten(value)
    assert result is not None
    assert len(result) == 120
    assert result.endswith("...")
    assert result.startswith("x" * 117)


def test_shorten_exact_limit_is_unchanged():
    assert shorten("y" * 120) == "y" * 120


def test_shorten_newlines_become_spaces():
    assert shorten("line one\nline two\r\nthree") == "line one line two three"


def test_shorten_small_limit_never_longer_than_limit():
    result = shorten("abcdefgh", limit=5)
    assert result is not None
    assert len(result) <= 5
    assert result.endswith("...")


def test_shorten_does_not_alter_normal_text():
    text = "Rave Night <b>&amp; friends</b> 12.12.2026, slot 2"
    assert shorten(text) == text


# --- actors --------------------------------------------------------------------------


def test_owner_actor():
    assert OWNER == Actor("owner", None, "Owner")


def test_actor_from_user():
    user = SimpleNamespace(id=99, display_name="DJ Mara", name="mara")
    assert actor_from(user) == Actor("admin", 99, "DJ Mara")


# --- registry ------------------------------------------------------------------------


def test_every_area_is_known():
    for action in ACTIONS.values():
        assert action.area in AREAS, action


def test_keys_match_their_action():
    for key, action in ACTIONS.items():
        assert isinstance(action, Action)
        assert action.key == key


def test_every_right_and_owner_command_is_registered():
    keys = {r.key for r in RIGHTS} | set(OWNER_ONLY_COMMANDS)
    assert keys <= set(ACTIONS)


def test_read_only_commands_are_exempt():
    for key in ("config show", "schedule show", "list all djs", "poster show",
                "announcements show", "admins list", "button:lineup-info"):
        assert ACTIONS[key].exempt, key
    for key in ("dj add", "admins add", "button:dj-application-review", "web:POST /djs/add"):
        assert ACTIONS[key].exempt is None, key


def test_web_checks_and_previews_are_exempt():
    for key in ACTIONS:
        if key.startswith("web:") and (key.endswith("/check") or "preview" in key):
            assert ACTIONS[key].exempt, key


def test_registry_module_is_light():
    """The registry imports without the web app, disnake or the database driver."""
    import subprocess
    import sys

    code = (
        "import sys, bot.services.history_actions; "
        "heavy = [m for m in sys.modules if m.split('.')[0] in "
        "('aiohttp', 'disnake', 'asyncpg') or m.startswith('bot.web')]; "
        "print(heavy)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True)
    assert out.stdout.strip() == "[]"


# --- record --------------------------------------------------------------------------


async def test_record_stores_area_and_shortened_values(repo):
    await _service().record(ADMIN, "dj edit", "changed the genre of Mara",
                            old="a" * 200, new="b\nc", count=None)
    assert len(repo.rows) == 1
    row = repo.rows[0]
    assert row["guild_id"] == GUILD
    assert row["area"] == "DJs"
    assert row["action"] == "dj edit"
    assert row["actor_kind"] == "admin"
    assert row["actor_id"] == 42
    assert row["actor_name"] == "Mara"
    assert row["summary"] == "changed the genre of Mara"
    assert len(row["old_value"]) == 120 and row["old_value"].endswith("...")
    assert row["new_value"] == "b c"
    assert row["count"] is None


async def test_record_shortens_a_long_summary_and_takes_a_non_str_one(repo):
    await _service().record(ADMIN, "dj edit", "changed " + "x" * 500)
    await _service().record(ADMIN, "dj edit", 12345)  # type: ignore[arg-type]
    long_row, number_row = repo.rows
    assert len(long_row["summary"]) == history_mod.SUMMARY_LIMIT == 300
    assert long_row["summary"].startswith("changed x") and long_row["summary"].endswith("...")
    assert number_row["summary"] == "12345"


async def test_record_owner_with_count(repo):
    await _service().record(OWNER, "web:POST /schedule/apply", "applied changes", count=4)
    row = repo.rows[0]
    assert (row["actor_kind"], row["actor_id"], row["actor_name"]) == ("owner", None, "Owner")
    assert row["area"] == "Schedule"
    assert row["count"] == 4


async def test_record_keeps_normal_text(repo):
    text = "booked Mara into slot 2 of Rave Night 12.12.2026"
    await _service().record(ADMIN, "book dj slot", text, old="Techno & House", new="<none>")
    row = repo.rows[0]
    assert row["summary"] == text
    assert row["old_value"] == "Techno & House"
    assert row["new_value"] == "<none>"


async def test_record_unknown_key_stores_nothing(repo, caplog):
    with caplog.at_level(logging.ERROR):
        await _service().record(ADMIN, "no such action", "x")
    assert repo.rows == []
    assert "no such action" in caplog.text


async def test_record_exempt_key_stores_nothing(repo, caplog):
    with caplog.at_level(logging.ERROR):
        await _service().record(ADMIN, "config show", "x")
    assert repo.rows == []
    assert "config show" in caplog.text


async def test_record_repository_failure_does_not_raise(repo, caplog):
    repo.fail = True
    with caplog.at_level(logging.ERROR):
        await _service().record(ADMIN, "dj add", "added Mara")
    assert repo.rows == []
    assert caplog.records


async def test_record_without_guild_stores_nothing(repo):
    await _service(guild=None).record(ADMIN, "dj add", "added Mara")
    assert repo.rows == []


async def test_record_guild_lookup_failure_does_not_raise(repo):
    def boom() -> int | None:
        raise RuntimeError("no bot")

    await HistoryService(object(), boom).record(ADMIN, "dj add", "added Mara")
    assert repo.rows == []


# --- sweep ---------------------------------------------------------------------------


async def test_sweep_deletes_old_and_keeps_new(repo):
    now = datetime.datetime(2027, 6, 1, 12, tzinfo=UTC)
    old = now - datetime.timedelta(days=RETENTION_DAYS, seconds=1)
    edge = now - datetime.timedelta(days=RETENTION_DAYS) + datetime.timedelta(seconds=1)
    fresh = now - datetime.timedelta(days=1)
    for at in (old, edge, fresh):
        repo.rows.append({"id": len(repo.rows) + 1, "at": at})
    service = _service()
    assert await service.sweep(now) == 1
    assert [r["at"] for r in repo.rows] == [edge, fresh]
    assert await service.sweep(now) == 0  # safe to run twice
    assert len(repo.rows) == 2


def test_retention_is_92_days():
    assert RETENTION_DAYS == 92


async def test_sweep_default_now(repo):
    repo.rows.append({"id": 1, "at": datetime.datetime(2000, 1, 1, tzinfo=UTC)})
    assert await _service().sweep() == 1


async def test_sweep_never_raises(repo, caplog):
    repo.fail = True
    with caplog.at_level(logging.ERROR):
        assert await _service().sweep() == 0
    assert caplog.records


# --- context helper ------------------------------------------------------------------


def _ctx() -> BotContext:
    return BotContext(config=SimpleNamespace(admin_user_ids=frozenset()))  # type: ignore[arg-type]


async def test_context_record_history_without_service_does_nothing():
    ctx = _ctx()
    assert ctx.history_service is None
    await ctx.record_history(ADMIN, "dj add", "added Mara")


async def test_context_record_history_forwards(repo):
    ctx = _ctx()
    ctx.history_service = _service()
    await ctx.record_history(ADMIN, "dj remove", "removed Mara", count=3)
    assert repo.rows[0]["action"] == "dj remove"
    assert repo.rows[0]["count"] == 3


async def test_context_record_history_swallows_errors():
    class Broken:
        async def record(self, *args, **kw):
            raise RuntimeError("boom")

    ctx = _ctx()
    ctx.history_service = Broken()
    await ctx.record_history(ADMIN, "dj add", "added Mara")


# --- sweep loop (bot/main.py) --------------------------------------------------------


async def test_history_sweep_loop_runs_at_start_and_survives_errors():
    import asyncio

    from bot.main import start_history_sweep

    calls: list[int] = []
    swept = asyncio.Event()

    class Sweeper:
        async def sweep(self):
            calls.append(1)
            swept.set()
            raise RuntimeError("boom")  # a broken sweep must not stop the loop or startup

    ctx = _ctx()
    ctx.history_service = Sweeper()
    loop = start_history_sweep(ctx)
    try:
        assert loop is not None
        await asyncio.wait_for(swept.wait(), timeout=10)
        for _ in range(5):  # let the loop handle the error of the first cycle
            await asyncio.sleep(0)
        assert calls == [1]
        assert loop.is_running()
        assert loop.hours == 1
    finally:
        loop.cancel()


def test_history_sweep_loop_without_service():
    from bot.main import start_history_sweep

    assert start_history_sweep(_ctx()) is None
