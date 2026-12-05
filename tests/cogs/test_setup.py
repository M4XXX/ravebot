"""Tests for the /setup command (bot/cogs/setup.py)."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from disnake.ext import commands

from bot.cogs.setup import SetupCog
from bot.db.setup_drafts import SetupDraft
from bot.ui import setup_wizard as sw
from bot.ui import texts
from tests.conftest import allow_all, command_data
from tests.ui.test_setup_wizard import (  # noqa: F401
    ADMIN,
    GUILD,
    Store,
    make_ctx,
    make_guild,
    make_inter,
    store,
)


def _inter(user=ADMIN):
    inter = make_inter(make_guild(), user=user)
    inter.data = command_data("setup")
    sent = SimpleNamespace(id=777, jump_url="https://x/777")
    inter.edit_original_message = AsyncMock(return_value=sent)
    inter.bot.get_channel = MagicMock(return_value=None)
    return inter


async def test_setup_command_qualified_name_and_admin_check():
    cog = SetupCog(make_ctx())
    assert cog.setup.qualified_name == "setup"
    assert await cog.cog_slash_command_check(_inter(ADMIN)) is True
    assert await cog.cog_slash_command_check(_inter(999)) is False


async def test_setup_check_accepts_an_added_admin():
    from bot.services.admin_registry import AdminRegistry

    ctx = make_ctx()
    registry = AdminRegistry(frozenset({ADMIN}), ctx.db)
    registry._added = [777]  # as loaded from the table
    registry._loaded = True
    allow_all(registry)
    ctx.admins = registry
    ctx.is_admin = registry.is_admin
    ctx.can = registry.can
    cog = SetupCog(ctx)
    assert await cog.cog_slash_command_check(_inter(777)) is True
    assert await cog.cog_slash_command_check(_inter(999)) is False


@pytest.mark.asyncio
async def test_non_admin_is_refused_with_permission_text():
    cog = SetupCog(make_ctx())
    inter = _inter(999)
    await cog.cog_slash_command_error(inter, commands.CheckFailure("x"))
    inter.response.send_message.assert_awaited_once_with(texts.SETUP_NO_PERMISSION, ephemeral=True)


@pytest.mark.asyncio
async def test_setup_posts_step_one_and_saves_draft(store):  # noqa: F811
    cog = SetupCog(make_ctx())
    inter = _inter()
    await cog.setup.callback(cog, inter)
    inter.response.defer.assert_awaited_once()  # a normal, not ephemeral, message
    assert "Step 1 of" in inter.edit_original_message.await_args.kwargs["content"]
    d = store.drafts[GUILD]
    assert (d.message_id, d.channel_id, d.step) == (777, 7, 0)
    assert store.writes == []


@pytest.mark.asyncio
async def test_second_setup_reuses_open_message(store):  # noqa: F811
    cog = SetupCog(make_ctx())
    store.drafts[GUILD] = SetupDraft(GUILD, 777, 7, 1, {})
    inter = _inter()
    channel = MagicMock()
    channel.fetch_message = AsyncMock(return_value=SimpleNamespace(jump_url="https://x/777"))
    inter.bot.get_channel = MagicMock(return_value=channel)
    await cog.setup.callback(cog, inter)
    text = inter.response.send_message.await_args.args[0]
    assert text == texts.SETUP_ALREADY_OPEN.format(url="https://x/777")
    assert store.drafts[GUILD].message_id == 777
    inter.edit_original_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_setup_reposts_when_draft_message_is_gone(store):  # noqa: F811
    cog = SetupCog(make_ctx())
    store.drafts[GUILD] = SetupDraft(GUILD, 1, 7, 1, {"dj_channel": 100})
    inter = _inter()
    await cog.setup.callback(cog, inter)
    d = store.drafts[GUILD]
    assert d.message_id == 777 and d.step == 1 and d.data == {"dj_channel": 100}


@pytest.mark.asyncio
async def test_setup_while_active_offers_change_settings(store):  # noqa: F811
    cog = SetupCog(make_ctx())
    store.config[(GUILD, "bot_active")] = "true"
    inter = _inter()
    await cog.setup.callback(cog, inter)
    args, kwargs = inter.response.send_message.await_args
    assert args[0] == (
        "The bot is already active. You can go through the steps again to change settings: "
        "nothing changes until you press Save."
    )
    assert {c.custom_id for c in kwargs["view"].children} == {sw.ID_CHANGE}
    assert kwargs.get("ephemeral") is not True
    assert GUILD not in store.drafts


@pytest.mark.asyncio
async def test_setup_in_a_dm_replies_privately(store):  # noqa: F811
    cog = SetupCog(make_ctx())
    inter = _inter()
    inter.guild_id = None
    await cog.setup.callback(cog, inter)
    inter.response.send_message.assert_awaited_once_with(
        "Please use this command in a server channel.", ephemeral=True
    )


def test_setup_command_is_server_only():
    ctx = SetupCog(make_ctx()).setup.body.contexts
    assert ctx is not None
    assert (ctx.guild, ctx.bot_dm, ctx.private_channel) == (True, False, False)


@pytest.mark.parametrize("user", [ADMIN, 999])
async def test_setup_check_in_a_private_message_answers_server_only(user):
    cog = SetupCog(make_ctx())
    inter = _inter(user)
    inter.guild_id = None
    assert await cog.cog_slash_command_check(inter) is False
    inter.response.send_message.assert_awaited_once_with(texts.ADMIN_SERVER_ONLY, ephemeral=True)
    inter.response.is_done = MagicMock(return_value=True)  # the check answered
    await cog.cog_slash_command_error(inter, commands.CheckFailure())
    inter.response.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_reposted_old_draft_keeps_the_stored_poster_settings(store):  # noqa: F811
    store.config[(GUILD, "poster_enabled")] = "true"
    store.config[(GUILD, "poster_channel")] = "904"
    store.legacy.add(GUILD)  # saved before the poster step: no markers
    store.drafts[GUILD] = SetupDraft(GUILD, 777, 7, 18, {sw.DRAFT_MARKER: True})
    cog = SetupCog(make_ctx())
    inter = _inter()  # the wizard message is gone
    await cog.setup.callback(cog, inter)
    data = store.drafts[GUILD].data
    assert data[sw.STEPS_V7_MARKER] is True
    assert data["poster_enabled"] is True and data["poster_channel"] == 904
    assert data["orig_poster_enabled"] is True and data["orig_poster_channel"] == 904


async def test_setup_check_refuses_another_server():
    from bot import guild
    from bot.guild import NOT_HOME_TEXT

    inter = _inter(ADMIN)
    guild.configure(inter.guild_id + 1)
    assert await SetupCog(make_ctx()).cog_slash_command_check(inter) is False
    inter.response.send_message.assert_awaited_once_with(NOT_HOME_TEXT, ephemeral=True)


def _rights_cog(off: tuple[str, ...] = ()):
    from bot.services.admin_registry import AdminRegistry

    ctx = make_ctx()
    registry = AdminRegistry(frozenset({ADMIN}), ctx.db)
    registry._added = [777]
    registry._loaded = True
    allow_all(registry)
    for key in off:
        registry._defaults[key] = False
    ctx.admins = registry
    ctx.is_admin = registry.is_admin
    ctx.can = registry.can
    return SetupCog(ctx)


@pytest.mark.asyncio
async def test_setup_on_an_idle_bot_refuses_an_admin_without_the_right(monkeypatch):
    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=False))
    inter = _inter(777)
    assert await _rights_cog(off=("setup",)).cog_slash_command_check(inter) is False
    inter.response.send_message.assert_awaited_once_with(texts.RIGHT_DENIED, ephemeral=True)
    assert await _rights_cog().cog_slash_command_check(_inter(777)) is True
    assert await _rights_cog(off=("setup",)).cog_slash_command_check(_inter(ADMIN)) is True


@pytest.mark.asyncio
async def test_setup_refusal_is_not_answered_twice(monkeypatch):
    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=True))
    cog = _rights_cog(off=("setup",))
    inter = _inter(777)
    state = {"done": False}
    inter.response.send_message = AsyncMock(side_effect=lambda *a, **k: state.update(done=True))
    inter.response.is_done = MagicMock(side_effect=lambda: state["done"])
    assert await cog.cog_slash_command_check(inter) is False
    await cog.cog_slash_command_error(inter, commands.CheckFailure("x"))
    inter.response.send_message.assert_awaited_once_with(texts.RIGHT_DENIED, ephemeral=True)
