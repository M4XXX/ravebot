"""Tests for bot/cogs/admin.py — AdminCog slash commands and admin check.

[Source: _bmad-output/implementation-artifacts/1-4-admin-channel-configuration-commands.md#Task 4]
"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from disnake.ext import commands

from tests.conftest import allow_all, command_data
from tests.fake_events import fake_events


def make_mock_ctx(admin_ids: frozenset[int]) -> MagicMock:
    """Build a minimal mock BotContext with config.admin_user_ids set."""
    ctx = MagicMock()
    ctx.config.admin_user_ids = admin_ids
    ctx.is_admin = lambda user_id: user_id in admin_ids
    ctx.can = lambda user_id, key: user_id in admin_ids
    ctx.db = MagicMock()
    ctx.maintenance = None
    ctx.record_history = AsyncMock()
    return ctx


def make_mock_inter(
    user_id: int, guild_id: int = 111, command: str = "list all djs"
) -> MagicMock:
    """Build a minimal mock ApplicationCommandInteraction for the leaf `command`.

    ``inter.order`` records "defer", "followup" and "send_message" in call order.
    """
    inter = MagicMock()
    inter.data = command_data(command)
    inter.author.id = user_id
    inter.guild_id = guild_id
    inter.response = AsyncMock()
    inter.response.is_done = MagicMock(return_value=False)
    inter.order = []
    inter.response.defer.side_effect = lambda *a, **k: inter.order.append("defer")
    inter.response.send_message.side_effect = (
        lambda *a, **k: inter.order.append("send_message")
    )
    inter.followup = MagicMock()
    inter.followup.send = AsyncMock(side_effect=lambda *a, **k: inter.order.append("followup"))
    return inter


def assert_deferred_reply(inter: MagicMock) -> tuple[str, dict]:
    """The handler deferred (ephemeral) first and replied once via followup; return it."""
    inter.response.defer.assert_awaited_once_with(ephemeral=True)
    inter.response.send_message.assert_not_awaited()
    inter.followup.send.assert_awaited_once()
    assert inter.order == ["defer", "followup"]
    args, kwargs = inter.followup.send.call_args
    assert kwargs.get("ephemeral") is True
    return args[0], kwargs


@pytest.mark.asyncio
async def test_cog_check_allows_admin() -> None:
    """cog_slash_command_check returns True for a user in ADMIN_USER_IDS."""
    from bot.cogs.admin import AdminCog

    cog = AdminCog(make_mock_ctx(frozenset({123, 456})))
    inter = make_mock_inter(user_id=123)
    assert await cog.cog_slash_command_check(inter) is True


@pytest.mark.asyncio
async def test_cog_check_rejects_non_admin() -> None:
    """cog_slash_command_check returns False for a user not in ADMIN_USER_IDS."""
    from bot.cogs.admin import AdminCog

    cog = AdminCog(make_mock_ctx(frozenset({123})))
    inter = make_mock_inter(user_id=999)
    assert await cog.cog_slash_command_check(inter) is False


async def _registry_ctx(added: int):
    from bot.context import BotContext
    from bot.services.admin_registry import AdminRegistry

    ctx = BotContext(config=MagicMock(admin_user_ids=frozenset({123})))
    ctx.db = MagicMock()
    ctx.admins = AdminRegistry(frozenset({123}), ctx.db)
    with patch("bot.services.admin_registry.add_web_admin", AsyncMock(return_value=True)):
        await ctx.admins.add(added)
    allow_all(ctx.admins)
    return ctx


@pytest.mark.asyncio
async def test_cog_check_accepts_an_added_admin_and_rejects_a_stranger() -> None:
    from bot.cogs.admin import AdminCog

    cog = AdminCog(await _registry_ctx(777))
    assert await cog.cog_slash_command_check(make_mock_inter(user_id=777)) is True
    assert await cog.cog_slash_command_check(make_mock_inter(user_id=999)) is False


@pytest.mark.asyncio
async def test_event_autocomplete_without_a_guild_returns_empty(monkeypatch) -> None:
    cog, _ = _lineup_cog(monkeypatch, [_lineup_event("E1", 3)])
    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=True))
    inter = make_mock_inter(user_id=123)
    inter.guild_id = None
    assert await cog.post_event_autocomplete(inter, "") == []


@pytest.mark.asyncio
async def test_registry_add_and_remove_change_the_next_cog_check() -> None:
    from bot.cogs.admin import AdminCog

    ctx = await _registry_ctx(777)  # 777 is added through the registry
    cog = AdminCog(ctx)
    assert await cog.cog_slash_command_check(make_mock_inter(user_id=777)) is True
    with patch("bot.services.admin_registry.remove_web_admin", AsyncMock(return_value=True)):
        assert await ctx.admins.remove(777) is True
    assert await cog.cog_slash_command_check(make_mock_inter(user_id=777)) is False
    with patch("bot.services.admin_registry.add_web_admin", AsyncMock(return_value=True)):
        await ctx.admins.add(777)
    assert await cog.cog_slash_command_check(make_mock_inter(user_id=777)) is True


@pytest.mark.asyncio
async def test_event_autocomplete_accepts_an_added_admin(monkeypatch) -> None:
    cog, _ = _lineup_cog(monkeypatch, [_lineup_event("E1", 3)])
    registry_ctx = await _registry_ctx(777)
    cog.ctx.is_admin = registry_ctx.is_admin
    cog.ctx.can = registry_ctx.can
    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=True))
    assert await cog.post_event_autocomplete(make_mock_inter(user_id=777), "") == ["E1"]
    assert await cog.post_event_autocomplete(make_mock_inter(user_id=999), "") == []


@pytest.mark.asyncio
async def test_cog_error_responds_on_check_failure() -> None:
    """cog_slash_command_error sends ephemeral permission denial on CheckFailure."""
    from disnake.ext import commands

    from bot.cogs.admin import AdminCog

    cog = AdminCog(make_mock_ctx(frozenset({1})))
    inter = make_mock_inter(user_id=999)
    await cog.cog_slash_command_error(inter, commands.CheckFailure())
    inter.response.send_message.assert_awaited_once()
    call_args = inter.response.send_message.call_args
    assert "permission" in call_args[0][0].lower()
    assert call_args[1].get("ephemeral") is True


@pytest.mark.asyncio
@pytest.mark.asyncio
# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


def make_mock_member(user_id: int = 42, display_name: str = "DJ Test") -> MagicMock:
    """Build a minimal mock disnake.Member."""
    member = MagicMock()
    member.id = user_id
    member.display_name = display_name
    member.mention = f"<@{user_id}>"
    return member


@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
# ---------------------------------------------------------------------------
# /book dj slot and /cancel dj slot tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_book_calls_service_and_replies() -> None:
    """admin_book calls book_slot_override and sends success reply on (True, '')."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.admin_booking_service = MagicMock()
    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1)
    ctx.admin_booking_service.book_slot_override = AsyncMock(
        return_value=(True, ""), side_effect=lambda **k: inter.order.append("service") or (True, "")
    )
    dj = make_mock_member(user_id=42, display_name="DJ Scope")

    await cog.book_dj_slot.callback(cog, inter, "Rave Night #12", 2, dj, None)

    ctx.admin_booking_service.book_slot_override.assert_awaited_once_with(
        admin_name=inter.author.name,
        dj_id=42,
        dj_name="DJ Scope",
        event_name="Rave Night #12",
        slot_num=2,
    )
    assert inter.order[:2] == ["defer", "service"]
    inter.order.remove("service")
    reply, _ = assert_deferred_reply(inter)
    assert "done" in reply.lower()


@pytest.mark.asyncio
async def test_admin_book_service_returns_error_replies_with_error() -> None:
    """admin_book sends the service error message when service returns (False, msg)."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.admin_booking_service = MagicMock()
    ctx.admin_booking_service.book_slot_override = AsyncMock(
        return_value=(False, "Event 'Ghost' not found in Notion.")
    )

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1)
    dj = make_mock_member(user_id=42)

    await cog.book_dj_slot.callback(cog, inter, "Ghost", 1, dj, None)

    reply, _ = assert_deferred_reply(inter)
    assert "not found" in reply.lower()


@pytest.mark.asyncio
async def test_admin_book_returns_not_ready_when_service_none() -> None:
    """admin_book replies 'not ready' when admin_booking_service is None."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.admin_booking_service = None

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1)
    dj = make_mock_member()

    await cog.book_dj_slot.callback(cog, inter, "Event", 1, dj, None)

    inter.response.send_message.assert_awaited_once()
    assert "not ready" in inter.response.send_message.call_args[0][0].lower()
    inter.response.defer.assert_not_awaited()


@pytest.mark.asyncio
async def test_admin_cancel_calls_service_and_replies() -> None:
    """admin_cancel calls cancel_slot_override and sends success reply on (True, '')."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.admin_booking_service = MagicMock()
    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1)
    ctx.admin_booking_service.cancel_slot_override = AsyncMock(
        side_effect=lambda **k: inter.order.append("service") or (True, "")
    )
    dj = make_mock_member(user_id=7, display_name="DJ Wave")

    await cog.cancel_dj_slot.callback(cog, inter, "Rave Night #12", 1, dj, None)

    ctx.admin_booking_service.cancel_slot_override.assert_awaited_once_with(
        admin_name=inter.author.name,
        dj_id=7,
        dj_name="DJ Wave",
        event_name="Rave Night #12",
        slot_num=1,
    )
    assert inter.order[:2] == ["defer", "service"]
    inter.order.remove("service")
    reply, _ = assert_deferred_reply(inter)
    assert "done" in reply.lower()


@pytest.mark.asyncio
async def test_admin_cancel_no_booking_replies_with_message() -> None:
    """admin_cancel relays 'No booking found' error from service."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.admin_booking_service = MagicMock()
    ctx.admin_booking_service.cancel_slot_override = AsyncMock(
        return_value=(False, "No booking found for @DJ Wave in that slot.")
    )

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1)
    dj = make_mock_member(user_id=7, display_name="DJ Wave")

    await cog.cancel_dj_slot.callback(cog, inter, "Rave Night #12", 1, dj, None)

    reply, _ = assert_deferred_reply(inter)
    assert "no booking found" in reply.lower()


# ---------------------------------------------------------------------------
# /automatic dj booking tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_dj_set_active_true_calls_service_and_replies() -> None:
    """automatic_dj_booking with active=True calls set_dj_active_status and replies."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.admin_booking_service = MagicMock()
    ctx.admin_booking_service.set_dj_active_status = AsyncMock(return_value=(True, ""))

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)
    dj = make_mock_member(user_id=42, display_name="DJ Scope")

    await cog.automatic_dj_booking.callback(cog, inter, dj, True)

    ctx.admin_booking_service.set_dj_active_status.assert_awaited_once_with(
        111, 42, "DJ Scope", True
    )
    call_args = inter.response.send_message.call_args
    assert "active" in call_args[0][0].lower()
    assert call_args[1].get("ephemeral") is True


@pytest.mark.asyncio
async def test_admin_dj_set_active_false_calls_service_and_replies() -> None:
    """automatic_dj_booking with active=False calls set_dj_active_status and replies."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.admin_booking_service = MagicMock()
    ctx.admin_booking_service.set_dj_active_status = AsyncMock(return_value=(True, ""))

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)
    dj = make_mock_member(user_id=42, display_name="DJ Exit")

    await cog.automatic_dj_booking.callback(cog, inter, dj, False)

    ctx.admin_booking_service.set_dj_active_status.assert_awaited_once_with(
        111, 42, "DJ Exit", False
    )
    call_args = inter.response.send_message.call_args
    assert "removed" in call_args[0][0].lower()
    assert call_args[1].get("ephemeral") is True


@pytest.mark.asyncio
async def test_admin_dj_set_active_dj_not_registered_replies_with_error() -> None:
    """automatic_dj_booking relays 'not registered' error from service."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.admin_booking_service = MagicMock()
    ctx.admin_booking_service.set_dj_active_status = AsyncMock(
        return_value=(False, "@DJ Ghost is not registered in the system.")
    )

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)
    dj = make_mock_member(user_id=99, display_name="DJ Ghost")

    await cog.automatic_dj_booking.callback(cog, inter, dj, True)

    call_args = inter.response.send_message.call_args
    assert "not registered" in call_args[0][0].lower()
    assert call_args[1].get("ephemeral") is True


@pytest.mark.asyncio
async def test_admin_dj_set_active_not_ready_when_service_none() -> None:
    """automatic_dj_booking replies 'not ready' when admin_booking_service is None."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.admin_booking_service = None

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)
    dj = make_mock_member()

    await cog.automatic_dj_booking.callback(cog, inter, dj, True)

    inter.response.send_message.assert_awaited_once()
    assert "not ready" in inter.response.send_message.call_args[0][0].lower()


# ---------------------------------------------------------------------------
# /list all djs tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
async def test_list_djs_returns_embed_with_all_djs(monkeypatch: pytest.MonkeyPatch) -> None:
    """list_djs builds a NEBULA_WHITE embed listing all registered DJs."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    monkeypatch.setattr(
        "bot.cogs.admin.get_all_djs",
        AsyncMock(return_value=[
            {"discord_user_id": 42, "dj_name": "DJ Scope", "active_booking": True},
            {"discord_user_id": 99, "dj_name": "DJ Wave", "active_booking": False},
        ]),
    )

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)

    await cog.list_all_djs.callback(cog, inter)

    call_kwargs = inter.response.send_message.call_args[1]
    assert call_kwargs.get("ephemeral") is True
    embed = call_kwargs.get("embeds")[0]
    assert embed is not None
    assert "DJ Scope" in embed.description
    assert "Active" in embed.description
    assert "Inactive" in embed.description


@pytest.mark.asyncio
async def test_list_djs_no_djs_replies_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """list_djs replies with plain text when no DJs are registered."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    monkeypatch.setattr("bot.cogs.admin.get_all_djs", AsyncMock(return_value=[]))

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)

    await cog.list_all_djs.callback(cog, inter)

    assert "no djs registered" in inter.response.send_message.call_args[0][0].lower()
    assert inter.response.send_message.call_args[1].get("ephemeral") is True


@pytest.mark.asyncio
async def test_list_djs_not_ready_when_db_none() -> None:
    """list_djs replies 'not ready' when db is None."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.db = None

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)

    await cog.list_all_djs.callback(cog, inter)

    assert "not ready" in inter.response.send_message.call_args[0][0].lower()


# ---------------------------------------------------------------------------
# /create event tests
# ---------------------------------------------------------------------------


def _add_event_patches(monkeypatch: pytest.MonkeyPatch, shape=None):
    """Patch default_event_shape, insert_event, mark_manual and changed in the admin cog.

    Returns (shape mock, insert_event mock); the changed() mock is ``admin_changed``.
    """
    import datetime

    from bot.services.event_defaults import EventShape
    from tests.notion.factories import make_event

    shape = shape or EventShape(start=datetime.time(19, 30), slot_minutes=45, slot_count=5)
    shape_mock = AsyncMock(return_value=shape)
    insert = AsyncMock(return_value=make_event(page_id="p", slot_count=shape.slot_count))
    monkeypatch.setattr("bot.cogs.admin.default_event_shape", shape_mock)
    monkeypatch.setattr("bot.cogs.admin.db_events.insert_event", insert)
    monkeypatch.setattr("bot.cogs.admin.mark_manual", AsyncMock())
    monkeypatch.setattr("bot.services.event_replenish.changed", MagicMock())
    return shape_mock, insert


@pytest.mark.asyncio
async def test_add_event_creates_event_and_replies(monkeypatch: pytest.MonkeyPatch) -> None:
    """/create event writes Postgres with the configured shape and queues event and slots."""
    import datetime
    from unittest.mock import call

    import bot.services.event_replenish as replenish
    from bot.cogs.admin import AdminCog
    from tests.notion.factories import make_event

    future_date = datetime.date.today() + datetime.timedelta(days=7)
    ctx = make_mock_ctx(frozenset({1}))
    ctx.notion_client = MagicMock()
    shape_mock, insert = _add_event_patches(monkeypatch)
    created = make_event(
        page_id="new-evt-page", event_id="x", date=future_date, start=datetime.time(19, 30),
        slot_count=2,
    )
    insert.return_value = created

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)
    shape = shape_mock.return_value
    shape_mock.side_effect = lambda *a: inter.order.append("shape") or shape

    await cog.create_event.callback(
        cog, inter, future_date.isoformat(), None, None, None, None, None, None, name=None,
    )
    assert inter.order[:2] == ["defer", "shape"]
    inter.order.remove("shape")

    shape_mock.assert_awaited_once_with(ctx.db, 111)
    insert.assert_awaited_once_with(ctx.db, _draft(future_date, datetime.time(19, 30), 5, 45))
    assert replenish.changed.call_args_list == [
        call(ctx, "event", "new-evt-page"),
        call(ctx, "slot", "new-evt-page:0"),
        call(ctx, "slot", "new-evt-page:1"),
    ]
    assert ctx.notion_client.method_calls == []
    reply, _ = assert_deferred_reply(inter)
    from bot.ui import texts

    assert reply == f"Event created for {texts.slot_when(created, 0)}."


@pytest.mark.asyncio
async def test_add_event_duplicate_id_replies_message(monkeypatch: pytest.MonkeyPatch) -> None:
    import datetime

    import bot.services.event_replenish as replenish
    from bot.cogs.admin import AdminCog
    from bot.db.events import DuplicateEventError
    from bot.ui import texts

    ctx = make_mock_ctx(frozenset({1}))
    _, insert = _add_event_patches(monkeypatch)
    insert.side_effect = DuplicateEventError("dup")

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)

    future_date = (datetime.date.today() + datetime.timedelta(days=7)).isoformat()
    await cog.create_event.callback(
        cog, inter, future_date, None, None, None, None, None, None, name=None
    )

    assert_deferred_reply(inter)
    inter.followup.send.assert_awaited_once_with(
        texts.NAME_TAKEN, ephemeral=True
    )
    replenish.changed.assert_not_called()


@pytest.mark.asyncio
async def test_add_event_past_date_replies_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """add_event rejects a past date with 'invalid date' reply and creates nothing."""
    import datetime

    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    _, insert = _add_event_patches(monkeypatch)

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)

    past_date = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    await cog.create_event.callback(
        cog, inter, past_date, None, None, None, None, None, None, name=None
    )

    insert.assert_not_called()
    reply = inter.response.send_message.call_args[0][0].lower()
    assert "invalid date" in reply
    assert inter.response.send_message.call_args[1].get("ephemeral") is True
    inter.response.defer.assert_not_awaited()


@pytest.mark.asyncio
async def test_add_event_invalid_format_replies_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """add_event rejects a non-date string with 'invalid date' reply."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    _, insert = _add_event_patches(monkeypatch)

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)

    await cog.create_event.callback(
        cog, inter, "not-a-date", None, None, None, None, None, None, name=None
    )

    insert.assert_not_called()
    reply = inter.response.send_message.call_args[0][0].lower()
    assert "invalid date" in reply
    assert inter.response.send_message.call_args[1].get("ephemeral") is True
    inter.response.defer.assert_not_awaited()


@pytest.mark.asyncio
async def test_add_event_works_without_notion(monkeypatch: pytest.MonkeyPatch) -> None:
    """Notion is optional: /create event writes Postgres with no Notion client."""
    import datetime

    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.notion_client = None
    _, insert = _add_event_patches(monkeypatch)

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)

    future_date = (datetime.date.today() + datetime.timedelta(days=7)).isoformat()
    await cog.create_event.callback(
        cog, inter, future_date, None, None, None, None, None, None, name=None
    )

    insert.assert_awaited_once()
    reply, _ = assert_deferred_reply(inter)
    assert reply.startswith("Event created for")


@pytest.mark.asyncio
async def test_add_event_not_ready_without_db() -> None:
    import datetime

    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.db = None

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)

    future_date = (datetime.date.today() + datetime.timedelta(days=7)).isoformat()
    await cog.create_event.callback(
        cog, inter, future_date, None, None, None, None, None, None, name=None
    )

    reply = inter.response.send_message.call_args[0][0].lower()
    assert "not ready" in reply
    assert inter.response.send_message.call_args[1].get("ephemeral") is True


@pytest.mark.asyncio
async def test_add_event_db_error_replies_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """add_event replies 'could not create' when the database write fails."""
    import datetime

    import bot.services.event_replenish as replenish
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    _, insert = _add_event_patches(monkeypatch)
    insert.side_effect = OSError("db down")

    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)

    future_date = (datetime.date.today() + datetime.timedelta(days=7)).isoformat()
    await cog.create_event.callback(
        cog, inter, future_date, None, None, None, None, None, None, name=None
    )

    reply, _ = assert_deferred_reply(inter)
    assert reply == "Could not create the event. Please try again in a moment."
    replenish.changed.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
# ---------------------------------------------------------------------------
# /config show tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.asyncio
async def test_config_show_db_none_replies_not_ready() -> None:
    """config_show replies 'not ready' when db is None."""
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.db = None
    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)

    await cog.config_show.callback(cog, inter)

    call_args = inter.response.send_message.call_args
    assert "not ready" in call_args[0][0].lower()
    assert call_args[1].get("ephemeral") is True


@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
@pytest.mark.asyncio
# ---------------------------------------------------------------------------
# /config show field count
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.asyncio
async def test_cog_error_after_defer_sends_followup() -> None:
    """An unexpected error after defer is answered via followup, not send_message."""
    from bot.cogs.admin import AdminCog

    cog = AdminCog(make_mock_ctx(frozenset({1})))
    inter = make_mock_inter(user_id=1)
    inter.response.is_done = MagicMock(return_value=True)
    await cog.cog_slash_command_error(inter, RuntimeError("boom"))
    inter.followup.send.assert_awaited_once_with(
        "Something went wrong. Please try again in a moment.", ephemeral=True
    )
    inter.response.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_cog_error_before_response_uses_send_message() -> None:
    from bot.cogs.admin import AdminCog

    cog = AdminCog(make_mock_ctx(frozenset({1})))
    inter = make_mock_inter(user_id=1)
    inter.response.is_done = MagicMock(return_value=False)
    await cog.cog_slash_command_error(inter, RuntimeError("boom"))
    inter.response.send_message.assert_awaited_once_with(
        "Something went wrong. Please try again in a moment.", ephemeral=True
    )
    inter.followup.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_cog_error_followup_http_exception_does_not_propagate() -> None:
    import disnake

    from bot.cogs.admin import AdminCog

    cog = AdminCog(make_mock_ctx(frozenset({1})))
    inter = make_mock_inter(user_id=1)
    inter.response.is_done = MagicMock(return_value=True)
    inter.followup.send = AsyncMock(
        side_effect=disnake.HTTPException(MagicMock(status=500, reason="x"), "boom")
    )
    await cog.cog_slash_command_error(inter, RuntimeError("boom"))
    inter.followup.send.assert_awaited_once()


# ---------------------------------------------------------------------------
# /post lineup update
# ---------------------------------------------------------------------------

import datetime as _dt  # noqa: E402

_TODAY = _dt.date(2026, 11, 6)


def _lineup_event(event_id: str, days: int, status: str | None = "Planned"):
    from bot.notion.models import EventInfo

    return EventInfo(
        page_id=f"page-{event_id}",
        event_id=event_id,
        date=_TODAY + _dt.timedelta(days=days),
        status=status,
        genre=None,
        notes=None,
        slot_count=2,
        start=_dt.time(20, 0),
        slot_minutes=60,
        slots=(),
    )


def _lineup_cog(monkeypatch: pytest.MonkeyPatch, events, post_ok: bool = True):
    from bot.cogs import admin as admin_mod
    from bot.cogs.admin import AdminCog

    monkeypatch.setattr(admin_mod, "_today", lambda: _TODAY)
    ctx = make_mock_ctx(frozenset({1}))
    ctx.notion_client = MagicMock()
    fake_events.list_events = AsyncMock(return_value=events)
    ctx.lineup_service = MagicMock()
    ctx.lineup_service.post_event = AsyncMock(return_value=post_ok)
    return AdminCog(ctx), ctx


@pytest.mark.asyncio
async def test_lineup_post_defaults_to_upcoming(monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = _lineup_event("E1", 3), _lineup_event("E2", 10)
    cog, ctx = _lineup_cog(monkeypatch, [second, first])
    inter = make_mock_inter(user_id=1)
    await cog.post_lineup_update.callback(cog, inter, None)
    ctx.lineup_service.post_event.assert_awaited_once_with(first)
    assert assert_deferred_reply(inter)[0] == "Lineup posted."


@pytest.mark.asyncio
async def test_lineup_post_specific_event_case_insensitive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = _lineup_event("E1", 3), _lineup_event("E2", 10)
    cog, ctx = _lineup_cog(monkeypatch, [first, second])
    inter = make_mock_inter(user_id=1)
    await cog.post_lineup_update.callback(cog, inter, "e2")
    ctx.lineup_service.post_event.assert_awaited_once_with(second)
    assert assert_deferred_reply(inter)[0] == "Lineup posted."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event",
    [
        _lineup_event("UNKNOWN-NOT-IN-LIST", 5).event_id + "x",
        "DONE1",
        "CANC1",
        "PAST1",
    ],
)
async def test_lineup_post_unavailable_event(
    monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    events = [
        _lineup_event("E1", 3),
        _lineup_event("DONE1", 4, "Done"),
        _lineup_event("CANC1", 5, "Canceled"),
        _lineup_event("PAST1", -2),
    ]
    cog, ctx = _lineup_cog(monkeypatch, events)
    inter = make_mock_inter(user_id=1)
    await cog.post_lineup_update.callback(cog, inter, event)
    ctx.lineup_service.post_event.assert_not_awaited()
    text = assert_deferred_reply(inter)[0]
    assert text == "That event is not available. Pick one from the list."


@pytest.mark.asyncio
async def test_lineup_post_no_future_events(monkeypatch: pytest.MonkeyPatch) -> None:
    from bot.ui import texts

    cog, ctx = _lineup_cog(monkeypatch, [_lineup_event("PAST1", -2)])
    inter = make_mock_inter(user_id=1)
    await cog.post_lineup_update.callback(cog, inter, None)
    ctx.lineup_service.post_event.assert_not_awaited()
    assert assert_deferred_reply(inter)[0] == texts.NO_LINEUP


@pytest.mark.asyncio
async def test_lineup_post_failure_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    cog, _ = _lineup_cog(monkeypatch, [_lineup_event("E1", 3)], post_ok=False)
    inter = make_mock_inter(user_id=1)
    await cog.post_lineup_update.callback(cog, inter, None)
    text = assert_deferred_reply(inter)[0]
    assert "—" not in text
    assert text != "Lineup posted."


@pytest.mark.asyncio
async def test_lineup_post_not_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    cog, ctx = _lineup_cog(monkeypatch, [])
    ctx.lineup_service = None
    inter = make_mock_inter(user_id=1)
    await cog.post_lineup_update.callback(cog, inter, None)
    text = inter.response.send_message.call_args[0][0]
    assert "not ready" in text.lower() and "—" not in text


@pytest.mark.asyncio
async def test_lineup_post_notion_error(monkeypatch: pytest.MonkeyPatch) -> None:
    cog, ctx = _lineup_cog(monkeypatch, [])
    fake_events.list_events = AsyncMock(side_effect=RuntimeError("boom"))
    inter = make_mock_inter(user_id=1)
    await cog.post_lineup_update.callback(cog, inter, None)
    ctx.lineup_service.post_event.assert_not_awaited()
    assert "—" not in assert_deferred_reply(inter)[0]


@pytest.mark.asyncio
async def test_lineup_autocomplete_filters_eligible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = [
        _lineup_event("RAVE-1", 3),
        _lineup_event("RAVE-2", 4),
        _lineup_event("OTHER", 5),
        _lineup_event("RAVE-DONE", 6, "Done"),
        _lineup_event("RAVE-OLD", -1),
    ]
    cog, _ = _lineup_cog(monkeypatch, events)
    inter = make_mock_inter(user_id=1)
    assert await cog.post_event_autocomplete(inter, "rave") == ["RAVE-1", "RAVE-2"]
    assert await cog.post_event_autocomplete(inter, "") == ["RAVE-1", "RAVE-2", "OTHER"]


@pytest.mark.asyncio
async def test_lineup_autocomplete_max_25_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cog, ctx = _lineup_cog(monkeypatch, [_lineup_event(f"E{i}", i) for i in range(40)])
    assert len(await cog.post_event_autocomplete(make_mock_inter(1), "")) == 25
    fake_events.list_events = AsyncMock(side_effect=RuntimeError("x"))
    assert await cog.post_event_autocomplete(make_mock_inter(1), "") == []


@pytest.mark.asyncio
async def test_lineup_post_is_admin_gated() -> None:
    from bot.cogs.admin import AdminCog

    cog = AdminCog(make_mock_ctx(frozenset({1})))
    assert await cog.cog_slash_command_check(make_mock_inter(user_id=2)) is False


# ---------------------------------------------------------------------------
# Command tree
# ---------------------------------------------------------------------------


def _tree_names() -> set[str]:
    from bot.cogs.admin import AdminCog
    from bot.cogs.setup import SetupCog

    names: set[str] = set()
    for cog in (AdminCog(make_mock_ctx(frozenset({1}))), SetupCog(make_mock_ctx(frozenset({1})))):
        for cmd in cog.get_slash_commands():
            children = getattr(cmd, "children", None) or {}
            if not children:
                names.add(cmd.qualified_name)
            for child in children.values():
                grand = getattr(child, "children", None) or {}
                if not grand:
                    names.add(child.qualified_name)
                for g in grand.values():
                    names.add(g.qualified_name)
    return names


def test_command_tree_is_exactly_the_new_set() -> None:
    assert _tree_names() == {
        "setup",
        "config show",
        "create event",
        "edit event",
        "post lineup update",
        "book dj slot",
        "cancel dj slot",
        "cancel event",
        "invite dj",
        "dj add",
        "dj edit",
        "dj remove",
        "list all djs",
        "automatic dj booking",
    }


def test_old_commands_are_gone() -> None:
    from bot.cogs.admin import AdminCog

    cog = AdminCog(make_mock_ctx(frozenset({1})))
    top = {c.name for c in cog.get_slash_commands()}
    for old in ("status", "intervene", "admin", "add-event", "lineup", "list-djs"):
        assert old not in top
    assert "set" not in {c.name for c in cog.config_base.children.values()}
    assert top == {
        "config", "create", "edit", "post", "book", "cancel", "dj", "list", "automatic", "invite",
    }


def test_idle_exempt_names_match_the_tree() -> None:
    from bot.cogs.admin import IDLE_EXEMPT_COMMANDS

    assert IDLE_EXEMPT_COMMANDS <= _tree_names()


# ---------------------------------------------------------------------------
# Autocomplete of /book dj slot and /cancel dj slot
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["book_event_autocomplete", "cancel_event_autocomplete"])
async def test_book_cancel_autocomplete_future_open_events_only(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    events = [
        _lineup_event("RAVE-1", 3),
        _lineup_event("RAVE-DONE", 4, "Done"),
        _lineup_event("RAVE-CANCELED", 5, "Canceled"),
        _lineup_event("RAVE-OLD", -1),
        _lineup_event("RAVE-TODAY", 0),
    ]
    cog, _ = _lineup_cog(monkeypatch, events)
    result = await getattr(cog, name)(make_mock_inter(user_id=1), "rave")
    assert result == ["RAVE-TODAY", "RAVE-1"]


def test_book_and_cancel_event_options_have_autocomplete() -> None:
    from bot.cogs.admin import AdminCog

    cog = AdminCog(make_mock_ctx(frozenset({1})))
    for cmd in (cog.book_dj_slot, cog.cancel_dj_slot):
        opt = next(o for o in cmd.body.options if o.name == "event")
        assert opt.autocomplete is True


# ---------------------------------------------------------------------------
# /config show
# ---------------------------------------------------------------------------


async def _show(
    monkeypatch: pytest.MonkeyPatch, stored: dict[str, str], active: bool = True
) -> str:
    from bot.cogs.admin import AdminCog

    async def get_value(pool: object, guild_id: int, key: str) -> str | None:
        return stored.get(key)

    monkeypatch.setattr("bot.db.config.get_value", get_value)
    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=active))
    cog = AdminCog(make_mock_ctx(frozenset({1})))
    inter = make_mock_inter(user_id=1, guild_id=111)
    await cog.config_show.callback(cog, inter)
    inter.response.send_message.assert_awaited_once()
    assert inter.response.send_message.call_args.kwargs.get("ephemeral") is True
    return inter.response.send_message.call_args.args[0]


@pytest.mark.asyncio
async def test_config_show_lists_defaults_and_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    text = await _show(monkeypatch, {})
    for label in (
        "DJ channel: not set",
        "Log channel: not set",
        "DJ role: DJ (default)",
        "Invites role: Active Booking (default)",
        "Time zone: Europe/Berlin (default)",
        "Slots per event: 6 (default)",
        "Start time (local): 20:00 (default)",
        "Slot length (minutes): 60 (default)",
        "One event every (days): 7 (default)",
        "Future events kept ready: 6 (default)",
        "Automatic invites: on",
        "(days before an event): 14 (default)",
        "(hours): 12 (default)",
        "Bot status: active",
    ):
        assert label in text
    assert text.endswith("To change a setting, run /setup again.")
    assert text.splitlines()[-1] == "To change a setting, run /setup again."
    assert "outreach_max_contacts" not in text and "recurrence" not in text.lower()
    assert "\u2014" not in text


@pytest.mark.asyncio
async def test_config_show_shows_stored_values(monkeypatch: pytest.MonkeyPatch) -> None:
    text = await _show(
        monkeypatch,
        {
            "dj_channel": "5",
            "log_channel": "6",
            "dj_role_id": "7",
            "invites_role_id": "8",
            "timezone": "Europe/Paris",
            "slots_per_event": "4",
            "default_start_time": "21:30",
            "outreach_enabled": "false",
            "outreach_days_before": "10",
        },
    )
    assert "DJ channel: <#5>" in text
    assert "Log channel: <#6>" in text
    assert "DJ role: <@&7>" in text
    assert "Invites role: <@&8>" in text
    assert "Time zone: Europe/Paris" in text
    assert "Slots per event: 4" in text
    assert "Start time (local): 21:30" in text
    assert "Automatic invites: off" in text
    assert "days before an event): 10" in text


@pytest.mark.asyncio
async def test_config_show_lists_the_stored_booking_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = await _show(
        monkeypatch,
        {
            "slot_limit_enabled": "true",
            "slot_limit_max": "3",
            "cancel_cutoff_enabled": "false",
        },
    )
    lines = text.splitlines()
    assert "Slot limit: on, 3 per event" in lines
    assert "Cancellation cutoff: off" in lines
    assert lines.index("Slot limit: on, 3 per event") > lines.index(
        "Slot length (minutes): 60 (default)"
    )
    assert "\u2014" not in text


@pytest.mark.asyncio
async def test_config_show_lists_the_default_booking_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = await _show(monkeypatch, {})
    lines = text.splitlines()
    assert "Slot limit: on, 2 per event" in lines
    assert "Cancellation cutoff: on, 60 minutes before the start" in lines


@pytest.mark.asyncio
async def test_config_show_idle_keeps_not_finished_line(monkeypatch: pytest.MonkeyPatch) -> None:
    from bot.ui import texts

    text = await _show(monkeypatch, {}, active=False)
    assert text.startswith(texts.SETUP_NOT_FINISHED)
    assert "Bot status: idle" in text
    assert text.endswith("To change a setting, run /setup again.")


# ---------------------------------------------------------------------------
# Source scans: removals
# ---------------------------------------------------------------------------


def _bot_sources() -> dict[str, str]:
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2] / "bot"
    return {str(p): p.read_text() for p in root.rglob("*.py")}


def test_no_reference_to_the_intervention_flow_in_bot() -> None:
    for path, text in _bot_sources().items():
        low = text.lower()
        assert "intervention" not in low, path
        assert "/intervene" not in low, path


def test_no_reference_to_removed_commands_or_settings_in_bot() -> None:
    import re

    commands_re = re.compile(
        r"(?<![\w/.])/(config set|status\b|admin\b|add-event|lineup\b|list-djs)"
    )
    needles = ("set-active", "outreach_max_contacts", "event_recurrence_cron")
    for path, text in _bot_sources().items():
        assert not commands_re.search(text), path
        for needle in needles:
            assert needle not in text, (path, needle)


# ---------------------------------------------------------------------------
# Real disnake can_run on every nesting level
# ---------------------------------------------------------------------------


def _real_commands():
    """Every real command object (all levels) of AdminCog and SetupCog, with its cog set."""
    from bot.cogs.admin import AdminCog
    from bot.cogs.setup import SetupCog

    found = {}

    def walk(cmd, cog):
        cmd.cog = cog  # normally set when the cog is added to the bot
        found[cmd.qualified_name] = cmd
        for child in (getattr(cmd, "children", None) or {}).values():
            walk(child, cog)

    for cog in (AdminCog(make_mock_ctx(frozenset({1}))), SetupCog(make_mock_ctx(frozenset({1})))):
        for cmd in cog.get_slash_commands():
            walk(cmd, cog)
    return found


def _can_run_inter(user_id: int):
    import disnake

    inter = make_mock_inter(user_id=user_id)
    inter.data.type = disnake.ApplicationCommandType.chat_input
    inter.bot.application_command_can_run = AsyncMock(return_value=True)
    return inter


async def _run_chain(chain: list[str], user_id: int, active: bool, monkeypatch) -> tuple:
    """Run can_run for each level like disnake does; returns (allowed, inter)."""
    from disnake.ext import commands as dcommands

    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=active))
    cmds = _real_commands()
    inter = _can_run_inter(user_id)
    inter.data = command_data(chain[-1])
    for name in chain:
        try:
            ok = await cmds[name].can_run(inter)
        except dcommands.CheckFailure:
            return False, inter
        if not ok:
            return False, inter
    return True, inter


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chain",
    [["config", "config show"], ["setup"]],
)
async def test_idle_admin_can_run_exempt_commands(monkeypatch, chain) -> None:
    allowed, inter = await _run_chain(chain, 1, False, monkeypatch)
    assert allowed
    inter.response.send_message.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chain",
    [
        ["book", "book dj", "book dj slot"],
        ["cancel", "cancel dj", "cancel dj slot"],
        ["create", "create event"],
        ["post", "post lineup", "post lineup update"],
        ["list", "list all", "list all djs"],
        ["automatic", "automatic dj", "automatic dj booking"],
    ],
)
async def test_idle_admin_refused_once_for_other_commands(monkeypatch, chain) -> None:
    from bot.ui.gates import ADMIN_IDLE_REPLY

    allowed, inter = await _run_chain(chain, 1, False, monkeypatch)
    assert not allowed
    inter.response.send_message.assert_awaited_once_with(ADMIN_IDLE_REPLY, ephemeral=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chain",
    [
        ["config", "config show"],
        ["book", "book dj", "book dj slot"],
        ["create", "create event"],
        ["setup"],
    ],
)
async def test_active_admin_can_run_everything(monkeypatch, chain) -> None:
    allowed, inter = await _run_chain(chain, 1, True, monkeypatch)
    assert allowed
    inter.response.send_message.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize(
    "chain", [["config", "config show"], ["book", "book dj", "book dj slot"], ["setup"]]
)
async def test_non_admin_refused_first_without_idle_text(monkeypatch, chain, active) -> None:
    allowed, inter = await _run_chain(chain, 2, active, monkeypatch)
    assert not allowed
    inter.response.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_event_autocomplete_empty_for_non_admin_and_idle(monkeypatch) -> None:
    cog, _ = _lineup_cog(monkeypatch, [_lineup_event("E1", 3)])
    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=True))
    assert await cog.post_event_autocomplete(make_mock_inter(user_id=1), "") == ["E1"]
    assert await cog.post_event_autocomplete(make_mock_inter(user_id=2), "") == []
    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=False))
    for name in ("post_event_autocomplete", "book_event_autocomplete", "cancel_event_autocomplete"):
        assert await getattr(cog, name)(make_mock_inter(user_id=1), "") == []


@pytest.mark.asyncio
async def test_config_show_in_a_dm_replies_privately() -> None:
    from bot.cogs.admin import AdminCog

    cog = AdminCog(make_mock_ctx(frozenset({123})))
    inter = make_mock_inter(user_id=123)
    inter.guild_id = None
    await cog.config_show.callback(cog, inter)
    inter.response.send_message.assert_awaited_once_with(
        "Please use this command in a server channel.", ephemeral=True
    )


def test_every_admin_command_is_server_only() -> None:
    from bot.cogs.admin import AdminCog

    cog = AdminCog(make_mock_ctx(frozenset({123})))
    names = {"config", "create", "edit", "post", "book", "cancel", "automatic", "list"}
    found = {c.name: c for c in cog.get_slash_commands()}
    assert names <= set(found)
    for name in names:
        ctx = found[name].body.contexts
        assert ctx is not None, name
        assert (ctx.guild, ctx.bot_dm, ctx.private_channel) == (True, False, False), name
        assert found[name].body.to_dict()["contexts"] == [0], name


@pytest.mark.asyncio
@pytest.mark.parametrize("user_id", [123, 999])
async def test_cog_check_in_a_private_message_answers_server_only(user_id: int) -> None:
    from bot.cogs.admin import AdminCog
    from bot.ui import texts

    cog = AdminCog(make_mock_ctx(frozenset({123})))
    inter = make_mock_inter(user_id=user_id)
    inter.guild_id = None
    assert await cog.cog_slash_command_check(inter) is False
    inter.response.send_message.assert_awaited_once_with(texts.ADMIN_SERVER_ONLY, ephemeral=True)
    inter.response.is_done = MagicMock(return_value=True)
    await cog.cog_slash_command_error(inter, commands.CheckFailure())
    inter.response.send_message.assert_awaited_once()


# ---------------------------------------------------------------------------
# /create event: own shape per event, manual marker
# ---------------------------------------------------------------------------


async def _create(
    monkeypatch, *, slots=None, start=None, slot_minutes=None, date_str=None,
    genre=None, location=None, note=None,
):
    """Run /create event with a future date; return (ctx, inter, future_date, insert)."""
    import datetime

    from bot.cogs.admin import AdminCog
    from tests.notion.factories import make_event

    future_date = datetime.date.today() + datetime.timedelta(days=2)
    ctx = make_mock_ctx(frozenset({1}))
    _, insert = _add_event_patches(monkeypatch)
    insert.return_value = make_event(page_id="manual-page", event_id="x", date=future_date)
    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)
    await cog.create_event.callback(
        cog, inter, date_str or future_date.isoformat(), slots, start, slot_minutes,
        genre, location, note, name=None,
    )
    return ctx, inter, future_date, insert


def _draft(day, start, slot_count, slot_minutes):
    from bot.db.events import EventDraft

    return EventDraft(
        event_id=f"{day.isoformat()} Rave Night", date=day, start=start,
        slot_minutes=slot_minutes, slot_count=slot_count,
    )


@pytest.mark.asyncio
async def test_create_event_uses_given_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    import datetime

    ctx, _, day, insert = await _create(monkeypatch, slots=4, start="22:00", slot_minutes=45)
    insert.assert_awaited_once_with(ctx.db, _draft(day, datetime.time(22, 0), 4, 45))


@pytest.mark.asyncio
async def test_create_event_falls_back_to_defaults_per_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import datetime

    ctx, _, day, insert = await _create(monkeypatch, slots=8)
    # defaults of _add_event_patches: start 19:30, slot length 45
    insert.assert_awaited_once_with(ctx.db, _draft(day, datetime.time(19, 30), 8, 45))


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["25:00", "abc", "9"])
async def test_create_event_rejects_bad_start(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    ctx, inter, _, insert = await _create(monkeypatch, start=bad)
    insert.assert_not_called()
    sent = inter.response.send_message.call_args
    assert "start" in sent.args[0].lower() and sent.kwargs.get("ephemeral") is True


@pytest.mark.asyncio
async def test_create_event_rejects_out_of_range_numbers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kwargs in ({"slots": 0}, {"slots": 101}, {"slot_minutes": 0}, {"slot_minutes": 1441}):
        ctx, inter, _, insert = await _create(monkeypatch, **kwargs)
        insert.assert_not_called()
        assert inter.response.send_message.call_args.kwargs.get("ephemeral") is True


@pytest.mark.asyncio
async def test_create_event_marks_manual(monkeypatch: pytest.MonkeyPatch) -> None:
    import bot.cogs.admin as admin

    ctx, _, _, _ = await _create(monkeypatch)
    admin.mark_manual.assert_awaited_once_with(ctx.db, "manual-page")


@pytest.mark.asyncio
async def test_create_event_survives_marker_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    import bot.cogs.admin as admin

    ctx, inter, _, _ = await _create(monkeypatch)  # patches in place
    admin.mark_manual.side_effect = RuntimeError("db down")
    from bot.cogs.admin import AdminCog

    cog = AdminCog(ctx)
    inter2 = make_mock_inter(user_id=1, guild_id=111)
    import datetime

    day = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
    await cog.create_event.callback(
        cog, inter2, day, None, None, None, None, None, None, name=None
    )
    reply, _ = assert_deferred_reply(inter2)
    assert reply.startswith("Event created for")


@pytest.mark.asyncio
async def test_config_show_lists_schedule_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    text = await _show(monkeypatch, {})
    assert "Scheduled events: on" in text
    assert "First event date: not set" in text
    off = await _show(
        monkeypatch, {"event_schedule_enabled": "false", "first_event_date": "2026-11-14"}
    )
    assert "Scheduled events: off" in off
    assert "First event date: 2026-11-14" in off


@pytest.mark.asyncio
async def test_create_event_holds_replenish_lock_while_creating_and_marking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import datetime

    import bot.cogs.admin as admin
    from bot.cogs.admin import AdminCog
    from bot.services.event_replenish import _replenish_lock
    from tests.notion.factories import make_event

    seen: dict[str, bool] = {}
    day = datetime.date.today() + datetime.timedelta(days=2)

    async def create(*args, **kwargs):
        seen["create"] = _replenish_lock().locked()
        return make_event(page_id="p", event_id="x", date=day)

    async def mark(*args, **kwargs):
        seen["mark"] = _replenish_lock().locked()

    ctx = make_mock_ctx(frozenset({1}))
    _, insert = _add_event_patches(monkeypatch)
    insert.side_effect = create
    monkeypatch.setattr(admin, "mark_manual", AsyncMock(side_effect=mark))
    cog = AdminCog(ctx)
    await cog.create_event.callback(
        cog, make_mock_inter(user_id=1, guild_id=111), day.isoformat(), None, None, None,
        None, None, None, name=None,
    )
    assert seen == {"create": True, "mark": True}
    assert not _replenish_lock().locked()


@pytest.mark.asyncio
async def test_create_event_tells_organizer_when_marker_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import datetime

    import bot.cogs.admin as admin
    from bot.cogs.admin import AdminCog

    ctx, _, _, _ = await _create(monkeypatch)
    admin.mark_manual.side_effect = RuntimeError("db down")
    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)
    day = (datetime.date.today() + datetime.timedelta(days=4)).isoformat()
    await cog.create_event.callback(
        cog, inter, day, None, None, None, None, None, None, name=None
    )
    reply, _ = assert_deferred_reply(inter)
    assert reply.startswith("Event created for")
    assert "scheduled" in reply and "could not" in reply.lower()


# ---------------------------------------------------------------------------
# /dj add, /dj edit, /dj remove and the guest option of /book and /cancel
# ---------------------------------------------------------------------------

GUEST_ROW = {"discord_user_id": -1, "dj_name": "Moonbeat"}


def _dj_cog():
    from bot.cogs.admin import AdminCog
    from bot.services.dj_admin import DjResult

    ctx = make_mock_ctx(frozenset({1}))
    ctx.dj_admin_service = MagicMock()
    ctx.dj_admin_service.add_dj = AsyncMock(return_value=DjResult(True, "Added."))
    ctx.dj_admin_service.edit_dj = AsyncMock(return_value=DjResult(True, "Saved."))
    ctx.dj_admin_service.delete_dj = AsyncMock(return_value=DjResult(True, "Deleted."))
    ctx.dj_admin_service.find_by_name = AsyncMock(return_value=GUEST_ROW)
    ctx.dj_admin_service.future_bookings = AsyncMock(return_value=[])
    ctx.dj_admin_service.list_djs = AsyncMock(return_value=[GUEST_ROW])
    return AdminCog(ctx), ctx


def _attachment(size=10, data=b"png"):
    attachment = MagicMock()
    attachment.size = size
    attachment.read = AsyncMock(return_value=data)
    return attachment


async def test_dj_add_guest_with_logo() -> None:
    cog, ctx = _dj_cog()
    inter = make_mock_inter(user_id=1)
    await cog.dj_add.callback(
        cog, inter, "Moonbeat", "twitch.tv/m", None, "Moon", _attachment(), None
    )
    ctx.dj_admin_service.add_dj.assert_awaited_once_with(
        admin_name=inter.author.name, name="Moonbeat", link="twitch.tv/m", alt_link=None,
        vrchat="Moon", discord_id=None, logo=b"png",
    )
    assert assert_deferred_reply(inter)[0] == "Added."


async def test_dj_add_with_discord_user_and_big_logo() -> None:
    cog, ctx = _dj_cog()
    inter = make_mock_inter(user_id=1)
    user = MagicMock(id=42)
    await cog.dj_add.callback(cog, inter, "Nova", "https://a.b", None, None, None, user)
    assert ctx.dj_admin_service.add_dj.call_args.kwargs["discord_id"] == 42
    inter = make_mock_inter(user_id=1)
    ctx.dj_admin_service.add_dj.reset_mock()
    await cog.dj_add.callback(
        cog, inter, "Nova", "https://a.b", None, None, _attachment(size=6_000_000), None
    )
    ctx.dj_admin_service.add_dj.assert_not_awaited()
    assert "too big" in inter.followup.send.call_args.args[0]


async def test_dj_edit_clears_with_a_dash_and_changes_only_given_fields() -> None:
    cog, ctx = _dj_cog()
    inter = make_mock_inter(user_id=1)
    await cog.dj_edit.callback(cog, inter, "moonbeat", None, "twitch.tv/new", "-", None, None)
    ctx.dj_admin_service.edit_dj.assert_awaited_once_with(
        admin_name=inter.author.name, dj_id=-1,
        fields={"link": "twitch.tv/new", "alt_link": ""}, logo=None,
    )
    ctx.dj_admin_service.find_by_name = AsyncMock(return_value=None)
    inter = make_mock_inter(user_id=1)
    await cog.dj_edit.callback(cog, inter, "ghost", None, None, None, None, None)
    assert "no DJ" in inter.followup.send.call_args.args[0]


async def test_dj_remove_asks_first_and_deletes_on_confirm() -> None:
    from bot.cogs.admin import _ConfirmDelete

    cog, ctx = _dj_cog()
    ctx.dj_admin_service.future_bookings = AsyncMock(
        return_value=[(MagicMock(event_id="Rave One"), 0)]
    )
    inter = make_mock_inter(user_id=1)
    with patch("bot.cogs.admin.texts.dj_booking_line", return_value="- Rave One, slot 1, <t:1:F>"):
        await cog.dj_remove.callback(cog, inter, "Moonbeat")
    text = inter.followup.send.call_args.args[0]
    view = inter.followup.send.call_args.kwargs["view"]
    assert "Moonbeat" in text and "- Rave One, slot 1, <t:1:F>" in text
    assert isinstance(view, _ConfirmDelete)
    ctx.dj_admin_service.delete_dj.assert_not_awaited()

    click = MagicMock()
    click.author.id = 1
    click.author.name = "Admin"
    click.response.defer = AsyncMock()
    click.edit_original_message = AsyncMock()
    assert await view.interaction_check(click) is True
    await view.confirm.callback(click)
    ctx.dj_admin_service.delete_dj.assert_awaited_once_with(admin_name="Admin", dj_id=-1)
    click.edit_original_message.assert_awaited_once_with(content="Deleted.", view=None)
    other = MagicMock()
    other.author.id = 2
    assert await view.interaction_check(other) is False


async def test_book_and_cancel_accept_a_guest_by_name() -> None:
    cog, ctx = _dj_cog()
    ctx.admin_booking_service = MagicMock()
    ctx.admin_booking_service.book_slot_override = AsyncMock(return_value=(True, ""))
    ctx.admin_booking_service.cancel_slot_override = AsyncMock(return_value=(True, ""))
    inter = make_mock_inter(user_id=1)
    await cog.book_dj_slot.callback(cog, inter, "Rave", 2, None, "Moonbeat")
    ctx.admin_booking_service.book_slot_override.assert_awaited_once_with(
        admin_name=inter.author.name, dj_id=-1, dj_name="Moonbeat", event_name="Rave", slot_num=2
    )
    assert "**Moonbeat** is booked into slot 2" in assert_deferred_reply(inter)[0]
    inter = make_mock_inter(user_id=1)
    await cog.cancel_dj_slot.callback(cog, inter, "Rave", 2, None, "Moonbeat")
    assert ctx.admin_booking_service.cancel_slot_override.call_args.kwargs["dj_id"] == -1


async def test_book_needs_exactly_one_of_member_and_guest() -> None:
    cog, ctx = _dj_cog()
    ctx.admin_booking_service = MagicMock(book_slot_override=AsyncMock())
    member = make_mock_member(user_id=42, display_name="X")
    for dj, guest in ((None, None), (member, "Moonbeat")):
        inter = make_mock_inter(user_id=1)
        await cog.book_dj_slot.callback(cog, inter, "Rave", 1, dj, guest)
        assert "exactly one" in inter.followup.send.call_args.args[0]
    ctx.admin_booking_service.book_slot_override.assert_not_awaited()
    inter = make_mock_inter(user_id=1)
    ctx.dj_admin_service.find_by_name = AsyncMock(return_value=None)
    await cog.book_dj_slot.callback(cog, inter, "Rave", 1, None, "ghost")
    assert "no DJ" in inter.followup.send.call_args.args[0]


async def test_dj_name_autocomplete_is_admin_only_and_filters() -> None:
    cog, ctx = _dj_cog()
    inter = make_mock_inter(user_id=1)
    with patch("bot.cogs.admin.activation.is_active", new=AsyncMock(return_value=True)):
        assert await cog.dj_name_autocomplete(inter, "moon", key="dj edit") == ["Moonbeat"]
        assert await cog.dj_name_autocomplete(inter, "zzz", key="dj edit") == []
        assert await cog.dj_name_autocomplete(make_mock_inter(user_id=2), "", key="dj edit") == []



async def test_list_djs_splits_a_long_list_into_several_embeds() -> None:
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1)
    djs = [
        {"discord_user_id": 100000000000000000 + i, "dj_name": f"DJ {'x' * 60} {i}",
         "active_booking": True}
        for i in range(200)
    ]
    with patch("bot.cogs.admin.get_all_djs", new=AsyncMock(return_value=djs)):
        await cog.list_all_djs.callback(cog, inter)
    embeds = inter.response.send_message.call_args.kwargs["embeds"]
    assert len(embeds) > 1
    assert all(len(e.description) <= 4096 for e in embeds)


# ---------------------------------------------------------------------------
# /cancel event
# ---------------------------------------------------------------------------


def _cancel_event_cog(djs=(), preview=True):
    import datetime

    from bot.cogs.admin import AdminCog
    from bot.services.event_cancel import BookedDj, CancelPreview, CancelResult
    from tests.notion.factories import make_event

    event = make_event(
        event_id="2026-11-28 Rave Night",
        date=datetime.date(2026, 11, 28),
        start=datetime.time(22, 0),
        slot_minutes=30,
        slot_count=4,
    )
    booked = tuple(BookedDj(*dj) for dj in djs)
    ctx = make_mock_ctx(frozenset({1}))
    ctx.event_cancel_service = MagicMock()
    ctx.event_cancel_service.preview = AsyncMock(
        return_value=CancelPreview(event, booked) if preview else None
    )
    ctx.event_cancel_service.cancel_event = AsyncMock(
        return_value=CancelResult(True, "Canceled it.")
    )
    return AdminCog(ctx), ctx, event


def _click(user_id: int = 1) -> MagicMock:
    click = MagicMock()
    click.author.id = user_id
    click.author.name = "Admin"
    click.response.defer = AsyncMock()
    click.response.edit_message = AsyncMock()
    click.edit_original_message = AsyncMock()
    return click


@pytest.mark.asyncio
async def test_cancel_event_not_ready_when_service_none() -> None:
    cog, ctx, _ = _cancel_event_cog()
    ctx.event_cancel_service = None
    inter = make_mock_inter(user_id=1)
    await cog.cancel_event.callback(cog, inter, "2026-11-28 Rave Night")
    inter.response.send_message.assert_awaited_once()
    assert "not ready" in inter.response.send_message.call_args[0][0].lower()
    assert inter.response.send_message.call_args.kwargs["ephemeral"] is True
    inter.response.defer.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancel_event_unknown_event_replies_error() -> None:
    from bot.ui import texts

    cog, ctx, _ = _cancel_event_cog(preview=False)
    inter = make_mock_inter(user_id=1)
    await cog.cancel_event.callback(cog, inter, "nope")
    reply, kwargs = assert_deferred_reply(inter)
    assert reply == texts.EVENT_NOT_CANCELABLE
    assert "view" not in kwargs
    ctx.event_cancel_service.cancel_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancel_event_shows_the_confirm_view_and_changes_nothing() -> None:
    from bot.cogs.admin import _ConfirmCancelEvent
    from bot.ui import texts

    cog, ctx, event = _cancel_event_cog(djs=[(101, "DJ Alpha", (0, 2))])
    inter = make_mock_inter(user_id=1)
    await cog.cancel_event.callback(cog, inter, "2026-11-28 rave night")
    ctx.event_cancel_service.preview.assert_awaited_once_with("2026-11-28 rave night")
    reply, kwargs = assert_deferred_reply(inter)
    assert reply == texts.cancel_event_confirm(
        event, [texts.dj_line("DJ Alpha", event, (0, 2))], []
    )
    assert isinstance(kwargs["view"], _ConfirmCancelEvent)
    ctx.event_cancel_service.cancel_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancel_event_confirm_lists_a_guest_as_by_hand() -> None:
    from bot.ui import texts

    cog, _ctx, event = _cancel_event_cog(
        djs=[(101, "DJ Alpha", (0,)), (-5, "Guesty", (1,)), (None, "Handmade", (2,))]
    )
    inter = make_mock_inter(user_id=1)
    await cog.cancel_event.callback(cog, inter, "2026-11-28 Rave Night")
    reply, _ = assert_deferred_reply(inter)
    assert reply == texts.cancel_event_confirm(
        event, [texts.dj_line("DJ Alpha", event, (0,))], ["Guesty", "Handmade"]
    )


async def _confirm_view(djs=()):
    cog, ctx, event = _cancel_event_cog(djs=djs)
    inter = make_mock_inter(user_id=1)
    inter.edit_original_message = AsyncMock()
    await cog.cancel_event.callback(cog, inter, "2026-11-28 rave night")
    return inter.followup.send.call_args.kwargs["view"], ctx, inter, event


@pytest.mark.asyncio
async def test_confirm_button_runs_the_service_and_shows_the_result() -> None:
    view, ctx, _inter, event = await _confirm_view()
    click = _click()
    await view.confirm.callback(click)
    # the event's own ID is used, not what the admin typed
    ctx.event_cancel_service.cancel_event.assert_awaited_once_with(
        admin_name="Admin", event_name=event.event_id
    )
    click.edit_original_message.assert_awaited_once_with(content="Canceled it.", view=None)
    assert view.is_finished()


@pytest.mark.asyncio
async def test_confirm_button_service_error_gives_the_generic_text() -> None:
    from bot.ui import texts

    view, ctx, _inter, _event = await _confirm_view()
    ctx.event_cancel_service.cancel_event = AsyncMock(side_effect=RuntimeError("boom"))
    click = _click()
    await view.confirm.callback(click)
    click.edit_original_message.assert_awaited_once_with(
        content=texts.GENERIC_ERROR, view=None
    )


@pytest.mark.asyncio
async def test_keep_button_changes_nothing() -> None:
    from bot.ui import texts

    view, ctx, _inter, _event = await _confirm_view()
    click = _click()
    await view.keep.callback(click)
    click.response.edit_message.assert_awaited_once_with(
        content=texts.EVENT_CANCEL_KEPT, view=None
    )
    ctx.event_cancel_service.cancel_event.assert_not_awaited()
    assert view.is_finished()


@pytest.mark.asyncio
async def test_confirm_view_rejects_another_user() -> None:
    view, _ctx, _inter, _event = await _confirm_view()
    assert await view.interaction_check(_click(1)) is True
    assert await view.interaction_check(_click(2)) is False


@pytest.mark.asyncio
async def test_confirm_view_times_out_after_two_minutes_and_edits_the_message() -> None:
    from bot.ui import texts

    view, ctx, inter, _event = await _confirm_view()
    assert view.timeout == 120
    await view.on_timeout()
    inter.edit_original_message.assert_awaited_once_with(
        content=texts.EVENT_CANCEL_KEPT, view=None
    )
    ctx.event_cancel_service.cancel_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_confirm_view_timeout_swallows_a_failed_edit() -> None:
    view, _ctx, inter, _event = await _confirm_view()
    inter.edit_original_message = AsyncMock(side_effect=RuntimeError("gone"))
    await view.on_timeout()


@pytest.mark.asyncio
async def test_cancel_event_autocomplete_uses_future_events(monkeypatch) -> None:
    cog, _ = _lineup_cog(
        monkeypatch,
        [_lineup_event("E1", 3), _lineup_event("E2", 5, status="Canceled")],
    )
    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=True))
    assert await cog.cancel_whole_event_autocomplete(make_mock_inter(user_id=1), "") == ["E1"]
    assert await cog.cancel_whole_event_autocomplete(make_mock_inter(user_id=999), "") == []


def test_cancel_event_is_a_sub_command_of_cancel() -> None:
    from bot.cogs.admin import AdminCog

    assert AdminCog.cancel_event.qualified_name == "cancel event"


@pytest.mark.parametrize(
    ("command", "args"),
    [
        ("create_event", ("2099-01-01", None, None, None)),
        ("book_dj_slot", ("Rave", 1, None, "Guest")),
        ("cancel_dj_slot", ("Rave", 1, None, "Guest")),
        ("cancel_event", ("Rave",)),
        ("dj_add", ()),
        ("dj_edit", ()),
        ("dj_remove", ()),
    ],
)
async def test_admin_writes_refused_in_maintenance(command, args) -> None:
    from bot.cogs.admin import AdminCog
    from bot.ui import texts

    ctx = make_mock_ctx(frozenset({1}))
    ctx.maintenance = texts.MAINTENANCE
    cog = AdminCog(ctx)
    inter = make_mock_inter(1)
    cmd = getattr(cog, command)
    params = list(cmd.callback.__code__.co_varnames[2:cmd.callback.__code__.co_argcount])
    call_args = list(args) + [None] * (len(params) - len(args))
    await cmd.callback(cog, inter, *call_args)
    inter.response.send_message.assert_awaited_once_with(texts.MAINTENANCE, ephemeral=True)
    assert inter.order == ["send_message"]
    ctx.admin_booking_service.book_slot_override.assert_not_called()
    ctx.event_cancel_service.preview.assert_not_called()
    ctx.dj_admin_service.add_dj.assert_not_called()


# --- /edit event and the new /create event options ------------------------------------


async def _edit(monkeypatch, error=None, **options):
    """Run /edit event for 'Rave Night' on a stored event; return (service, inter)."""
    import datetime

    from bot.cogs.admin import AdminCog
    from tests.notion.factories import make_event

    day = datetime.date.today() + datetime.timedelta(days=5)
    stored = make_event(page_id="uid-1", event_id=f"{day.isoformat()} Rave Night", date=day)
    ctx = make_mock_ctx(frozenset({1}))
    ctx.schedule_service = MagicMock()
    ctx.schedule_service.set_event_values = AsyncMock(return_value=stored, side_effect=error)
    monkeypatch.setattr("bot.cogs.admin.db_events.list_events", AsyncMock(return_value=[stored]))
    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1, guild_id=111)
    args = {"genre": None, "location": None, "note": None, "clear": None, **options}
    await cog.edit_event.callback(cog, inter, stored.event_id, **{"name": None, **args})
    return ctx.schedule_service, inter


@pytest.mark.asyncio
async def test_edit_event_sets_values(monkeypatch: pytest.MonkeyPatch) -> None:
    from bot.services.schedule import UNSET

    service, inter = await _edit(monkeypatch, genre="Techno", note="Bring ID")
    service.set_event_values.assert_awaited_once_with(
        111, "uid-1", name=UNSET, genre="Techno", location=UNSET, note="Bring ID"
    )
    assert_deferred_reply(inter)


@pytest.mark.asyncio
async def test_edit_event_clear_passes_none(monkeypatch: pytest.MonkeyPatch) -> None:
    from bot.services.schedule import UNSET

    service, _ = await _edit(monkeypatch, clear="location")
    service.set_event_values.assert_awaited_once_with(
        111, "uid-1", name=UNSET, genre=UNSET, location=None, note=UNSET
    )


@pytest.mark.asyncio
async def test_edit_event_clear_and_value_same_field_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from bot.ui import texts

    service, inter = await _edit(monkeypatch, genre="House", clear="genre")
    service.set_event_values.assert_not_awaited()
    assert inter.response.send_message.call_args.args[0] == texts.EDIT_EVENT_CLEAR_CONFLICT


@pytest.mark.asyncio
async def test_edit_event_needs_an_option(monkeypatch: pytest.MonkeyPatch) -> None:
    from bot.ui import texts

    service, inter = await _edit(monkeypatch)
    service.set_event_values.assert_not_awaited()
    assert inter.response.send_message.call_args.args[0] == texts.EDIT_EVENT_NEEDS_OPTION


@pytest.mark.asyncio
async def test_edit_event_limit_error_is_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    from bot.ui import texts

    _, inter = await _edit(monkeypatch, genre="x", error=ValueError(texts.GENRE_TOO_LONG))
    reply, _ = assert_deferred_reply(inter)
    assert reply == texts.GENRE_TOO_LONG


@pytest.mark.asyncio
async def test_create_event_with_genre_location_note(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = make_mock_ctx(frozenset({1}))
    ctx.schedule_service = MagicMock()
    ctx.schedule_service.set_event_values = AsyncMock()
    import datetime

    from bot.cogs.admin import AdminCog
    from tests.notion.factories import make_event

    day = datetime.date.today() + datetime.timedelta(days=2)
    _, insert = _add_event_patches(monkeypatch)
    created = make_event(page_id="manual-page", event_id="x", date=day)
    insert.return_value = created
    ctx.schedule_service.set_event_values.return_value = created
    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1)
    await cog.create_event.callback(
        cog, inter, day.isoformat(), None, None, None, "Techno", "Club A", "Doors 20:00", name=None,
    )
    ctx.schedule_service.set_event_values.assert_awaited_once_with(
        111, "manual-page", genre="Techno", location="Club A", note="Doors 20:00"
    )
    reply, _ = assert_deferred_reply(inter)
    assert reply.startswith("Event created for")


@pytest.mark.asyncio
async def test_create_event_refuses_too_long_genre(monkeypatch: pytest.MonkeyPatch) -> None:
    from bot.ui import texts

    _, inter, _, insert = await _create(monkeypatch, genre="g" * 41)
    insert.assert_not_called()
    assert inter.response.send_message.call_args.args[0] == texts.GENRE_TOO_LONG


@pytest.mark.asyncio
@pytest.mark.parametrize("service_down", [False, True])
async def test_create_event_warns_when_values_not_saved(
    monkeypatch: pytest.MonkeyPatch, service_down: bool
) -> None:
    import datetime

    from bot.cogs.admin import AdminCog
    from bot.ui import texts
    from tests.notion.factories import make_event

    ctx = make_mock_ctx(frozenset({1}))
    day = datetime.date.today() + datetime.timedelta(days=2)
    _, insert = _add_event_patches(monkeypatch)
    insert.return_value = make_event(page_id="manual-page", event_id="x", date=day)
    if service_down:
        ctx.schedule_service = None
    else:
        ctx.schedule_service = MagicMock()
        ctx.schedule_service.set_event_values = AsyncMock(side_effect=RuntimeError("db"))
    cog = AdminCog(ctx)
    inter = make_mock_inter(user_id=1)
    await cog.create_event.callback(
        cog, inter, day.isoformat(), None, None, None, "Techno", None, None, name=None,
    )
    reply, _ = assert_deferred_reply(inter)
    assert reply.startswith("Event created for")
    assert reply.endswith(texts.CREATE_EVENT_VALUES_NOT_SAVED)


@pytest.mark.asyncio
async def test_config_show_lists_the_management_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "DJ Management channel: not set" in await _show(monkeypatch, {})
    text = await _show(monkeypatch, {"management_channel": "9"})
    assert "DJ Management channel: <#9>" in text


@pytest.mark.asyncio
async def test_config_show_lists_the_announcement_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = await _show(monkeypatch, {})
    assert "Announcement channel: not set" in text
    assert "General announcements: off" in text
    assert "Event start announcements: off" in text
    text = await _show(
        monkeypatch,
        {
            "announcement_channel": "9",
            "announcement_general_enabled": "true",
            "announcement_start_enabled": "true",
        },
    )
    assert "Announcement channel: <#9>" in text
    assert "General announcements: on" in text
    assert "Event start announcements: on" in text


@pytest.mark.asyncio
async def test_config_show_lists_the_poster_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    text = await _show(monkeypatch, {})
    assert "Event posters: off" in text
    assert "Poster image channel: not set" in text
    text = await _show(monkeypatch, {"poster_enabled": "true", "poster_channel": "9"})
    assert "Event posters: on" in text
    assert "Poster image channel: <#9>" in text


async def test_dj_add_reply_appends_link_warnings() -> None:
    from bot.services.dj_admin import DjResult

    cog, ctx = _dj_cog()
    ctx.dj_admin_service.add_dj = AsyncMock(return_value=DjResult(True, "Added.", ("Odd link.",)))
    inter = make_mock_inter(user_id=1)
    await cog.dj_add.callback(cog, inter, "Nova", "my stream", None, None, None, None)
    assert assert_deferred_reply(inter)[0] == "Added.\nWarning: Odd link."


@pytest.mark.asyncio
async def test_cog_check_refuses_commands_from_another_server() -> None:
    from bot import guild
    from bot.cogs.admin import AdminCog
    from bot.guild import NOT_HOME_TEXT

    guild.configure(222222222222222222)
    cog = AdminCog(make_mock_ctx(frozenset({1})))
    inter = make_mock_inter(user_id=1, guild_id=111)
    assert await cog.cog_slash_command_check(inter) is False
    inter.response.send_message.assert_awaited_once_with(NOT_HOME_TEXT, ephemeral=True)


# --- admin rights: the leaf decides at the first level ------------------------------------

RIGHTS_OWNER = 1
RIGHTS_ADMIN = 777


def _rights_ctx(off: tuple[str, ...] = ()):
    from bot.context import BotContext
    from bot.services.admin_registry import AdminRegistry

    ctx = BotContext(config=MagicMock(admin_user_ids=frozenset({RIGHTS_OWNER})))
    ctx.db = MagicMock()
    registry = AdminRegistry(frozenset({RIGHTS_OWNER}), ctx.db)
    registry._added = [RIGHTS_ADMIN]
    registry._loaded = True
    allow_all(registry)
    for key in off:
        registry._defaults[key] = False
    ctx.admins = registry
    return ctx


def _invoke_inter(user_id: int, command: str) -> MagicMock:
    """An interaction that a real InvokableSlashCommand.invoke chain can run."""
    inter = make_mock_inter(user_id=user_id, command=command)
    done = {"v": False}

    def _mark(*a, **k):
        done["v"] = True

    inter.response.send_message.side_effect = _mark
    inter.response.is_done = MagicMock(side_effect=lambda: done["v"])
    inter.bot.application_command_can_run = AsyncMock(return_value=True)
    inter.bot._before_slash_command_invoke = None
    inter.bot._after_slash_command_invoke = None
    return inter


async def _invoke(ctx, command: str, inter: MagicMock) -> bool:
    """Run the real disnake chain of the top-level command; the cog error handler on failure."""
    from bot.cogs.admin import AdminCog

    cog = AdminCog(ctx)
    top = next(c for c in cog.get_slash_commands() if c.name == command.split()[0])

    def bind(cmd) -> None:
        cmd.cog = cog  # normally set when the cog is added to the bot
        for child in (getattr(cmd, "children", None) or {}).values():
            bind(child)

    bind(top)
    try:
        await top.invoke(inter)
    except commands.CommandError as error:
        await cog.cog_slash_command_error(inter, error)
        return False
    return True


@pytest.mark.asyncio
async def test_real_chain_refuses_a_blocked_admin_before_any_callback(monkeypatch) -> None:
    from bot.ui import texts

    active = AsyncMock(return_value=True)
    monkeypatch.setattr("bot.services.activation.is_active", active)
    djs = AsyncMock(return_value=[])
    monkeypatch.setattr("bot.cogs.admin.get_all_djs", djs)
    inter = _invoke_inter(RIGHTS_ADMIN, "list all djs")
    assert await _invoke(_rights_ctx(off=("list all djs",)), "list all djs", inter) is False
    inter.response.send_message.assert_called_once_with(texts.RIGHT_DENIED, ephemeral=True)
    djs.assert_not_awaited()
    active.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("user_id", [RIGHTS_ADMIN, RIGHTS_OWNER])
async def test_real_chain_runs_the_leaf_and_checks_once(monkeypatch, user_id) -> None:
    active = AsyncMock(return_value=True)
    monkeypatch.setattr("bot.services.activation.is_active", active)
    djs = AsyncMock(return_value=[])
    monkeypatch.setattr("bot.cogs.admin.get_all_djs", djs)
    from bot.services.admin_rights import RIGHT_KEYS

    # The admin holds only this right; the owner holds none and passes anyway
    off = RIGHT_KEYS if user_id == RIGHTS_OWNER else RIGHT_KEYS - {"list all djs"}
    inter = _invoke_inter(user_id, "list all djs")
    assert await _invoke(_rights_ctx(off=tuple(off)), "list all djs", inter) is True
    djs.assert_awaited_once()
    inter.response.send_message.assert_called_once_with(
        "No DJs registered yet.", ephemeral=True
    )
    active.assert_awaited_once()  # three nesting levels, one check


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["config show", "setup"])
async def test_exempt_commands_on_an_idle_bot_still_need_the_right(monkeypatch, key) -> None:
    from bot.cogs.admin import admin_command_check
    from bot.ui import texts
    from bot.ui.gates import ADMIN_IDLE_REPLY

    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=False))
    inter = make_mock_inter(user_id=RIGHTS_ADMIN, command=key)
    assert await admin_command_check(_rights_ctx(off=(key,)), inter) is False
    inter.response.send_message.assert_awaited_once_with(texts.RIGHT_DENIED, ephemeral=True)
    inter = make_mock_inter(user_id=RIGHTS_ADMIN, command=key)
    assert await admin_command_check(_rights_ctx(), inter) is True
    inter.response.send_message.assert_not_awaited()
    inter = make_mock_inter(user_id=RIGHTS_ADMIN, command="create event")
    assert await admin_command_check(_rights_ctx(), inter) is False
    inter.response.send_message.assert_awaited_once_with(ADMIN_IDLE_REPLY, ephemeral=True)


@pytest.mark.asyncio
async def test_a_failed_rights_load_is_retried_on_the_next_command(monkeypatch) -> None:
    from bot.cogs.admin import admin_command_check
    from bot.context import BotContext
    from bot.services.admin_registry import AdminRegistry
    from bot.services.admin_rights import RIGHTS
    from bot.ui import texts

    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=True))
    defaults = {r.key: True for r in RIGHTS}
    load_defaults = AsyncMock(side_effect=[OSError("db down"), defaults])
    monkeypatch.setattr(
        "bot.services.admin_registry.list_web_admins", AsyncMock(return_value=[RIGHTS_ADMIN])
    )
    monkeypatch.setattr("bot.services.admin_registry.load_defaults", load_defaults)
    monkeypatch.setattr("bot.services.admin_registry.load_custom", AsyncMock(return_value={}))
    ctx = BotContext(config=MagicMock(admin_user_ids=frozenset({RIGHTS_OWNER})))
    ctx.db = MagicMock()
    ctx.admins = AdminRegistry(frozenset({RIGHTS_OWNER}), ctx.db)

    first = make_mock_inter(user_id=RIGHTS_ADMIN, command="create event")
    assert await admin_command_check(ctx, first) is False
    first.response.send_message.assert_awaited_once_with(texts.RIGHT_DENIED, ephemeral=True)
    assert ctx.admins.loaded and not ctx.admins.rights_loaded

    second = make_mock_inter(user_id=RIGHTS_ADMIN, command="create event")
    assert await admin_command_check(ctx, second) is True
    assert load_defaults.await_count == 2


@pytest.mark.asyncio
async def test_an_unreadable_leaf_lets_only_owners_pass(monkeypatch) -> None:
    from bot.cogs.admin import admin_command_check
    from bot.ui import texts

    monkeypatch.setattr("bot.services.activation.is_active", AsyncMock(return_value=True))
    inter = make_mock_inter(user_id=RIGHTS_ADMIN)
    inter.data = MagicMock()  # no readable command name
    assert await admin_command_check(_rights_ctx(), inter) is False
    inter.response.send_message.assert_awaited_once_with(texts.RIGHT_DENIED, ephemeral=True)
    owner = make_mock_inter(user_id=RIGHTS_OWNER)
    owner.data = MagicMock()
    assert await admin_command_check(_rights_ctx(), owner) is True


def test_leaf_command_name_reads_groups_and_sub_commands() -> None:
    from bot.cogs.admin import leaf_command_name

    for name in ("setup", "config show", "book dj slot", "schedule rule add"):
        inter = MagicMock()
        inter.data = command_data(name, event="E1")
        assert leaf_command_name(inter) == name


def test_the_refusal_text() -> None:
    from bot.ui import texts

    assert texts.RIGHT_DENIED == (
        "You don't have permission to use this command. Ask an owner to switch it on."
    )


def _full_lineup_event(event_id: str, days: int):
    import dataclasses

    from tests.notion.factories import make_slot

    return dataclasses.replace(
        _lineup_event(event_id, days),
        slot_count=1,
        slots=(make_slot(1, dj_page_id="d", dj_name="A"),),
    )


@pytest.mark.asyncio
async def test_lineup_post_default_skips_fully_booked(monkeypatch: pytest.MonkeyPatch) -> None:
    full, free = _full_lineup_event("E1", 3), _lineup_event("E2", 10)
    cog, ctx = _lineup_cog(monkeypatch, [full, free])
    await cog.post_lineup_update.callback(cog, make_mock_inter(user_id=1), None)
    ctx.lineup_service.post_event.assert_awaited_once_with(free)


@pytest.mark.asyncio
async def test_lineup_post_chosen_full_event(monkeypatch: pytest.MonkeyPatch) -> None:
    full = _full_lineup_event("E1", 3)
    cog, ctx = _lineup_cog(monkeypatch, [full])
    await cog.post_lineup_update.callback(cog, make_mock_inter(user_id=1), "E1")
    ctx.lineup_service.post_event.assert_awaited_once_with(full)


@pytest.mark.asyncio
async def test_lineup_post_all_full(monkeypatch: pytest.MonkeyPatch) -> None:
    from bot.ui import texts

    cog, ctx = _lineup_cog(monkeypatch, [_full_lineup_event("E1", 3)])
    inter = make_mock_inter(user_id=1)
    await cog.post_lineup_update.callback(cog, inter, None)
    ctx.lineup_service.post_event.assert_not_awaited()
    assert assert_deferred_reply(inter)[0] == texts.NO_OPEN_LINEUP


@pytest.mark.asyncio
async def test_edit_event_sets_and_clears_the_name(monkeypatch: pytest.MonkeyPatch) -> None:
    from bot.services.schedule import UNSET

    service, _ = await _edit(monkeypatch, name="Rave Night x Club Vortex")
    rest = {"genre": UNSET, "location": UNSET, "note": UNSET}
    service.set_event_values.assert_awaited_once_with(
        111, "uid-1", name="Rave Night x Club Vortex", **rest
    )
    service, _ = await _edit(monkeypatch, clear="name")
    service.set_event_values.assert_awaited_once_with(111, "uid-1", name=None, **rest)


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "shown", "by_hand"), [
    (" Special ", "Special", True), (None, "House Nation", False), ("  ", "House Nation", False),
])
async def test_create_event_uses_its_name_or_the_default(
    monkeypatch: pytest.MonkeyPatch, name, shown, by_hand
) -> None:
    import datetime

    from bot.cogs.admin import AdminCog

    _, insert = _add_event_patches(monkeypatch)
    monkeypatch.setattr(
        "bot.services.event_names.get_value", AsyncMock(return_value="House Nation")
    )
    day = datetime.date.today() + datetime.timedelta(days=2)
    cog = AdminCog(make_mock_ctx(frozenset({1})))
    await cog.create_event.callback(
        cog, make_mock_inter(user_id=1, guild_id=111), day.isoformat(),
        None, None, None, None, None, None, name=name,
    )
    draft = insert.await_args.args[1]
    assert (draft.event_id, draft.name_by_hand) == (f"{day.isoformat()} {shown}", by_hand)


@pytest.mark.asyncio
async def test_create_event_refuses_too_long_name(monkeypatch: pytest.MonkeyPatch) -> None:
    import datetime

    from bot.cogs.admin import AdminCog
    from bot.ui import texts

    _, insert = _add_event_patches(monkeypatch)
    day = datetime.date.today() + datetime.timedelta(days=2)
    cog, inter = AdminCog(make_mock_ctx(frozenset({1}))), make_mock_inter(user_id=1, guild_id=111)
    await cog.create_event.callback(
        cog, inter, day.isoformat(), None, None, None, None, None, None, name="x" * 61
    )
    insert.assert_not_awaited()
    assert inter.response.send_message.call_args.args[0] == texts.NAME_TOO_LONG
