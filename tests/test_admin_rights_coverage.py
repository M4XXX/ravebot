"""Every slash command leaf is a right or owner-only, and every right maps to something real."""

import datetime
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from disnake.ext import commands

from bot.config import Config
from bot.context import BotContext
from bot.services.admin_registry import AdminRegistry
from bot.services.admin_rights import BUTTON_RIGHTS, OWNER_ONLY_COMMANDS, RIGHTS
from bot.ui import texts
from tests.conftest import allow_all, command_data
from tests.test_security_guard import _build, _cog_classes, _ctx


def _leaves(commands_) -> set[str]:
    found: set[str] = set()
    for command in commands_:
        children = getattr(command, "children", None)
        if children:
            found |= _leaves(children.values())
        else:
            found.add(command.qualified_name)
    return found


def _all_leaves() -> set[str]:
    ctx = _ctx()
    leaves: set[str] = set()
    for cls in _cog_classes():
        leaves |= _leaves(_build(cls, ctx).get_slash_commands())
    return leaves


def test_every_slash_command_leaf_is_a_right_or_owner_only() -> None:
    leaves = _all_leaves()
    assert len(leaves) >= 30
    command_rights = {r.key for r in RIGHTS if r.kind == "command"}
    assert not command_rights & OWNER_ONLY_COMMANDS
    for leaf in sorted(leaves):
        assert (leaf in command_rights) != (leaf in OWNER_ONLY_COMMANDS), (
            f"command '{leaf}' is not exactly one of a right and owner-only: add the right to "
            "bot/services/admin_rights.py, its default and its docs (or list it as owner-only)"
        )
    for key in sorted(command_rights | OWNER_ONLY_COMMANDS):
        assert key in leaves, f"'{key}' in the rights registry is not a real command"


def test_every_button_right_is_used() -> None:
    used = set(BUTTON_RIGHTS.values())
    all_keys = {r.key for r in RIGHTS}
    assert used <= all_keys, f"unknown rights in BUTTON_RIGHTS: {sorted(used - all_keys)}"
    for right in RIGHTS:
        if right.kind == "button":
            assert right.key in used, f"button right '{right.key}' is used by no view"


# --- enforcement: every command right, through the cog that owns the command ------------

OWNER = 1
ADMIN = 777
COMMAND_KEYS = sorted(r.key for r in RIGHTS if r.kind == "command")


def _rights_ctx(off: tuple[str, ...] = ()) -> BotContext:
    cfg = MagicMock(spec=Config)
    cfg.admin_user_ids = frozenset({OWNER})
    ctx = BotContext(config=cfg, db=MagicMock())
    registry = AdminRegistry(frozenset({OWNER}), ctx.db)
    registry._added = [ADMIN]
    registry._loaded = True
    allow_all(registry)
    for key in off:
        registry._defaults[key] = False
    ctx.admins = registry
    return ctx


def _command_inter(user_id: int, key: str) -> MagicMock:
    inter = MagicMock()
    inter.author.id = user_id
    inter.guild_id = 5
    inter.response.send_message = AsyncMock()
    inter.response.is_done = MagicMock(return_value=False)
    inter.data = command_data(key)
    return inter


def _owning_cogs(ctx: BotContext) -> dict[str, commands.Cog]:
    owners: dict[str, commands.Cog] = {}

    def walk(command, cog) -> None:
        children = getattr(command, "children", None)
        if children:
            for child in children.values():
                walk(child, cog)
        else:
            owners[command.qualified_name] = cog

    for cls in _cog_classes():
        cog = _build(cls, ctx)
        for command in cog.get_slash_commands():
            walk(command, cog)
    return owners


@pytest.fixture
def _active(monkeypatch):
    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=True))


@pytest.mark.asyncio
@pytest.mark.usefixtures("_active")
@pytest.mark.parametrize("key", COMMAND_KEYS)
async def test_admin_with_the_right_off_is_refused(key: str, caplog) -> None:
    ctx = _rights_ctx(off=(key,))
    cog = _owning_cogs(ctx)[key]
    inter = _command_inter(ADMIN, key)
    with caplog.at_level(logging.INFO):
        assert await cog.cog_slash_command_check(inter) is False
    inter.response.send_message.assert_awaited_once_with(texts.RIGHT_DENIED, ephemeral=True)
    assert any(
        r.levelno == logging.INFO and str(ADMIN) in r.getMessage() and key in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("_active")
@pytest.mark.parametrize("key", COMMAND_KEYS)
async def test_admin_with_the_right_on_passes(key: str) -> None:
    others = tuple(k for k in COMMAND_KEYS if k != key)
    ctx = _rights_ctx(off=others)
    cog = _owning_cogs(ctx)[key]
    inter = _command_inter(ADMIN, key)
    assert await cog.cog_slash_command_check(inter) is True
    inter.response.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("_active")
@pytest.mark.parametrize("key", COMMAND_KEYS)
async def test_owner_passes_with_every_right_off(key: str) -> None:
    ctx = _rights_ctx(off=tuple(COMMAND_KEYS))
    cog = _owning_cogs(ctx)[key]
    assert await cog.cog_slash_command_check(_command_inter(OWNER, key)) is True


@pytest.mark.asyncio
@pytest.mark.usefixtures("_active")
@pytest.mark.parametrize("key", COMMAND_KEYS)
async def test_a_right_with_no_stored_value_blocks(key: str) -> None:
    ctx = _rights_ctx()
    assert ctx.admins is not None
    ctx.admins._defaults.pop(key)
    cog = _owning_cogs(ctx)[key]
    assert await cog.cog_slash_command_check(_command_inter(ADMIN, key)) is False


@pytest.mark.asyncio
@pytest.mark.usefixtures("_active")
@pytest.mark.parametrize("key", sorted(OWNER_ONLY_COMMANDS))
async def test_owner_only_leaves_refuse_an_admin_with_every_right(key: str) -> None:
    from bot.cogs.admin import NotOwner, admin_command_check

    ctx = _rights_ctx()
    assert ctx.admins is not None
    ctx.admins._defaults[key] = True  # even a stored value does not make it a right
    with pytest.raises(NotOwner):
        await admin_command_check(ctx, _command_inter(ADMIN, key))
    cog = _owning_cogs(ctx)[key]
    assert await cog.cog_slash_command_check(_command_inter(OWNER, key)) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("key", sorted(OWNER_ONLY_COMMANDS))
async def test_owner_only_refusal_names_the_owners(key: str, monkeypatch) -> None:
    from bot.cogs.admins_cog import OWNER_ONLY

    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=True))
    ctx = _rights_ctx()
    cog = _owning_cogs(ctx)[key]
    inter = _command_inter(ADMIN, key)
    with pytest.raises(commands.CheckFailure) as caught:
        await cog.cog_slash_command_check(inter)
    await cog.cog_slash_command_error(inter, caught.value)
    inter.response.send_message.assert_awaited_once_with(OWNER_ONLY, ephemeral=True)


# --- autocompletes: each leaf's autocompleters with a blocked and an allowed admin ---------


def _autocompleted_leaves(ctx: BotContext) -> list[tuple[str, str, object, commands.Cog]]:
    found = []

    def walk(command, cog) -> None:
        children = getattr(command, "children", None)
        if children:
            for child in children.values():
                walk(child, cog)
            return
        for option, func in command.autocompleters.items():
            found.append((command.qualified_name, option, func, cog))

    for cls in _cog_classes():
        cog = _build(cls, ctx)
        for command in cog.get_slash_commands():
            walk(command, cog)
    return found


def _data_ctx(off: tuple[str, ...]) -> tuple[BotContext, list[AsyncMock]]:
    from bot.services.schedule import ScheduleDate
    from tests.fake_events import fake_events
    from tests.notion.factories import make_event

    ctx = _rights_ctx(off=off)
    day = datetime.date(2030, 1, 7)
    schedule = MagicMock()
    schedule.upcoming_dates = AsyncMock(
        return_value=[ScheduleDate(day, make_event(event_id="E", date=day))]
    )
    djs = MagicMock()
    djs.list_djs = AsyncMock(return_value=[{"dj_name": "Moonbeat"}])
    ctx.schedule_service = schedule
    ctx.dj_admin_service = djs
    fake_events.list_events = AsyncMock(return_value=[])
    return ctx, [schedule.upcoming_dates, djs.list_djs, fake_events.list_events]


def test_the_autocomplete_walk_finds_every_autocomplete() -> None:
    names = {(leaf, option) for leaf, option, _, _ in _autocompleted_leaves(_rights_ctx())}
    assert len(names) >= 12
    assert ("post lineup update", "event") in names


@pytest.mark.asyncio
async def test_every_autocomplete_is_empty_for_a_blocked_admin() -> None:
    from bot.db import schedule_rules

    ctx0 = _rights_ctx()
    for leaf, option, func, _ in _autocompleted_leaves(ctx0):
        ctx, data = _data_ctx(off=(leaf,))
        cog = _owning_cogs(ctx)[leaf]
        active = AsyncMock(return_value=True)
        rules = AsyncMock(return_value=[])
        with patch("bot.services.activation.is_active", active), patch.object(
            schedule_rules, "list_rules", rules
        ):
            result = await func(cog, _command_inter(ADMIN, leaf), "")  # type: ignore[operator]
        assert not result, f"{leaf} {option}: a blocked admin got choices"
        for mock in [*data, active, rules]:
            mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_every_autocomplete_reads_data_for_an_allowed_admin() -> None:
    from bot.db import schedule_rules

    ctx0 = _rights_ctx()
    for leaf, option, func, _ in _autocompleted_leaves(ctx0):
        others = tuple(k for k in COMMAND_KEYS if k != leaf)
        ctx, data = _data_ctx(off=others)
        cog = _owning_cogs(ctx)[leaf]
        rules = AsyncMock(return_value=[])
        with patch(
            "bot.services.activation.is_active", AsyncMock(return_value=True)
        ), patch.object(schedule_rules, "list_rules", rules):
            await func(cog, _command_inter(ADMIN, leaf), "")  # type: ignore[operator]
        assert any(m.await_count for m in [*data, rules]), (
            f"{leaf} {option}: an allowed admin read no data"
        )
