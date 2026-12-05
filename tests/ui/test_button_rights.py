"""Admin rights on buttons, views and popups: checked at click or submit time.

Every class in BUTTON_RIGHTS is created while its right is on; the right is then switched
off. A blocked admin is refused with RIGHT_DENIED at the click, an allowed admin and an
owner get through.
"""
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.services.admin_registry import AdminRegistry
from bot.services.admin_rights import BUTTON_RIGHTS
from bot.ui import gates, texts
from tests.conftest import allow_all, make_real_ctx

OWNER = 1
ADMIN = 2
GUILD = 10


def _ctx() -> Any:
    ctx = make_real_ctx(db=MagicMock())
    ctx.config.admin_user_ids = frozenset({OWNER})
    registry = AdminRegistry(frozenset({OWNER}), ctx.db)
    registry._added = [ADMIN]
    registry._loaded = True
    allow_all(registry)
    ctx.admins = registry
    ctx.maintenance = None
    return ctx


def _block(ctx: Any, *keys: str) -> None:
    for key in keys:
        ctx.admins._defaults[key] = False


def _inter(user: int) -> Any:
    inter = MagicMock()
    inter.author.id = user
    inter.author.name = "orga"
    inter.guild_id = GUILD
    inter.message.id = 500
    inter.message.embeds = []
    inter.response.is_done = MagicMock(return_value=False)
    inter.response.send_message = AsyncMock()
    inter.response.send_modal = AsyncMock()
    inter.response.defer = AsyncMock()
    inter.response.edit_message = AsyncMock()
    inter.followup.send = AsyncMock()
    inter.edit_original_message = AsyncMock()
    inter.text_values = {"message": "hi", "v": "x"}
    inter.values = {"field": "genre", "value": "Techno", "every": "1"}
    return inter


def _denied(inter: Any) -> bool:
    sent = [c.args[0] for c in inter.response.send_message.await_args_list]
    sent += [c.args[0] for c in inter.followup.send.await_args_list]
    return texts.RIGHT_DENIED in sent


# Each case: build the view while allowed, return a click(user) that answers "reached".
Click = Callable[[int], Awaitable[tuple[bool, Any]]]


def _poster_review(ctx: Any) -> Click:
    from bot.ui.poster_review import PosterReviewView

    ctx.poster_service = MagicMock()
    ctx.poster_service.vote = AsyncMock(return_value="voted")
    view = PosterReviewView(ctx)

    async def click(user: int) -> tuple[bool, Any]:
        inter = _inter(user)
        ctx.poster_service.vote.reset_mock()
        await view.accept.callback(inter)
        return ctx.poster_service.vote.await_count == 1, inter

    return click


def _dj_review(ctx: Any) -> Click:
    from bot.ui.dj_apply import ApplicationReviewView

    ctx.dj_application_service = MagicMock()
    ctx.dj_application_service.decide = AsyncMock(return_value="decided")
    view = ApplicationReviewView(ctx)

    async def click(user: int) -> tuple[bool, Any]:
        inter = _inter(user)
        ctx.dj_application_service.decide.reset_mock()
        await view.accept.callback(inter)
        return ctx.dj_application_service.decide.await_count == 1, inter

    return click


def _dj_clear(ctx: Any) -> Click:
    from bot.ui.dj_apply import ClearDeclineView

    ctx.dj_application_service = MagicMock()
    ctx.dj_application_service.clear = AsyncMock(return_value="cleared")
    view = ClearDeclineView(ctx)

    async def click(user: int) -> tuple[bool, Any]:
        inter = _inter(user)
        ctx.dj_application_service.clear.reset_mock()
        await view.clear.callback(inter)
        return ctx.dj_application_service.clear.await_count == 1, inter

    return click


def _lineup_info(ctx: Any) -> Click:
    from bot.ui.management_lineup import ManagementInfoView

    view = ManagementInfoView(ctx)

    async def click(user: int) -> tuple[bool, Any]:
        inter = _inter(user)
        lookup = AsyncMock(return_value=None)
        with patch("bot.ui.management_lineup.get_record_by_message", lookup):
            await view.send_info.callback(inter)
        return lookup.await_count == 1, inter

    return click


def _log_reply_view(ctx: Any) -> Click:
    from bot.ui.log_reply import LogReplyView

    view = LogReplyView(ctx)

    async def click(user: int) -> tuple[bool, Any]:
        inter = _inter(user)
        lookup = AsyncMock(return_value=None)
        with patch("bot.ui.log_reply.get_log_reply_user", lookup):
            await view.reply.callback(inter)
        return lookup.await_count == 1, inter

    return click


def _reply_modal(ctx: Any) -> Click:
    from bot.ui.log_reply import ReplyModal

    modal = ReplyModal(ctx, 42, "Sam", MagicMock())

    async def click(user: int) -> tuple[bool, Any]:
        inter = _inter(user)
        dm = AsyncMock(return_value=False)
        with patch("bot.ui.log_reply.dm_user", dm):
            await modal.callback(inter)
        return dm.await_count == 1, inter

    return click


def _setup_view(ctx: Any) -> Click:
    from bot.ui.setup_wizard import SetupWizardView

    view = SetupWizardView(ctx)

    async def click(user: int) -> tuple[bool, Any]:
        inter = _inter(user)
        return await view.interaction_check(inter), inter

    return click


def _values_modal(ctx: Any) -> Click:
    from bot.ui.setup_wizard import SetupWizardView, ValuesModal

    parser = MagicMock(return_value=({}, ["bad"]))
    modal = ValuesModal(SetupWizardView(ctx), 500, "Title", "cid", [("v", "V", "")], parser)

    async def click(user: int) -> tuple[bool, Any]:
        inter = _inter(user)
        parser.reset_mock()
        await modal.callback(inter)
        return parser.call_count == 1, inter

    return click


def _rule_modal(ctx: Any) -> Click:
    from bot.ui.setup_rules import RuleModal
    from bot.ui.setup_wizard import SetupWizardView

    modal = RuleModal(500, SetupWizardView(ctx).on_rule_submitted)

    async def click(user: int) -> tuple[bool, Any]:
        inter = _inter(user)
        parse = MagicMock(return_value=(None, "bad"))
        with patch("bot.ui.setup_wizard.setup_rules.parse_rule_fields", parse):
            await modal.callback(inter)
        return parse.call_count == 1, inter

    return click


def _confirm_delete(ctx: Any) -> Click:
    from bot.cogs.admin import _ConfirmDelete

    async def click(user: int) -> tuple[bool, Any]:
        view = _ConfirmDelete(ctx, MagicMock(), 5, user)  # opened by the clicker
        inter = _inter(user)
        return await view.interaction_check(inter), inter

    return click


def _confirm_cancel(ctx: Any) -> Click:
    from bot.cogs.admin import _ConfirmCancelEvent

    async def click(user: int) -> tuple[bool, Any]:
        view = _ConfirmCancelEvent(ctx, MagicMock(), "Rave", user, MagicMock())
        inter = _inter(user)
        return await view.interaction_check(inter), inter

    return click


def _apply_view(ctx: Any) -> Click:
    from bot.ui.schedule_views import ApplyChangesView

    async def click(user: int) -> tuple[bool, Any]:
        view = ApplyChangesView(ctx, GUILD, user, [], opened_by="schedule apply")
        inter = _inter(user)
        return await view.interaction_check(inter), inter

    return click


CASES: dict[str, Callable[[Any], Click]] = {
    "bot.ui.poster_review.PosterReviewView": _poster_review,
    "bot.ui.dj_apply.ApplicationReviewView": _dj_review,
    "bot.ui.dj_apply.ClearDeclineView": _dj_clear,
    "bot.ui.management_lineup.ManagementInfoView": _lineup_info,
    "bot.ui.log_reply.LogReplyView": _log_reply_view,
    "bot.ui.log_reply.ReplyModal": _reply_modal,
    "bot.ui.setup_wizard.SetupWizardView": _setup_view,
    "bot.ui.setup_wizard.ValuesModal": _values_modal,
    "bot.ui.setup_rules.RuleModal": _rule_modal,
    "bot.cogs.admin._ConfirmDelete": _confirm_delete,
    "bot.cogs.admin._ConfirmCancelEvent": _confirm_cancel,
    "bot.ui.schedule_views.ApplyChangesView": _apply_view,
}


@pytest.fixture
def active():
    with patch("bot.services.activation.bot_is_active", AsyncMock(return_value=True)):
        yield


def test_every_mapped_class_has_a_click_test() -> None:
    assert set(CASES) == set(BUTTON_RIGHTS)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", sorted(CASES))
async def test_allowed_admin_gets_through(path, active) -> None:
    click = CASES[path](_ctx())
    reached, inter = await click(ADMIN)
    assert reached and not _denied(inter)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", sorted(CASES))
async def test_admin_blocked_after_the_view_was_made_is_refused_at_click(path, active) -> None:
    ctx = _ctx()
    click = CASES[path](ctx)
    _block(ctx, BUTTON_RIGHTS[path])
    with patch.object(gates.logger, "info") as info:
        reached, inter = await click(ADMIN)
    assert not reached
    assert _denied(inter)
    info.assert_called_once()
    assert ADMIN in info.call_args.args and BUTTON_RIGHTS[path] in info.call_args.args


@pytest.mark.asyncio
@pytest.mark.parametrize("path", sorted(CASES))
async def test_owner_is_never_refused(path, active) -> None:
    ctx = _ctx()
    click = CASES[path](ctx)
    _block(ctx, *BUTTON_RIGHTS.values())
    reached, inter = await click(OWNER)
    assert reached and not _denied(inter)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", sorted(CASES))
async def test_non_admin_is_refused_without_the_rights_text(path, active) -> None:
    click = CASES[path](_ctx())
    reached, inter = await click(999)
    assert not reached and not _denied(inter)


# --- ApplyChangesView: the opening command's right and "schedule apply" ------------------


def _apply(ctx: Any, opened_by: str, user: int = ADMIN) -> Any:
    from bot.ui.schedule_views import ApplyChangesView

    return ApplyChangesView(ctx, GUILD, user, [], opened_by=opened_by)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("blocked", "allowed"),
    [((), True), (("schedule rule add",), False), (("schedule apply",), False)],
)
async def test_apply_view_needs_the_opening_right_and_apply(blocked, allowed) -> None:
    ctx = _ctx()
    view = _apply(ctx, "schedule rule add")
    _block(ctx, *blocked)
    inter = _inter(ADMIN)
    assert await view.interaction_check(inter) is allowed
    assert _denied(inter) is (not allowed)


@pytest.mark.asyncio
async def test_apply_view_from_setup_needs_only_setup() -> None:
    ctx = _ctx()
    view = _apply(ctx, "setup")
    _block(ctx, "schedule apply")
    assert await view.interaction_check(_inter(ADMIN)) is True
    _block(ctx, "setup")
    inter = _inter(ADMIN)
    assert await view.interaction_check(inter) is False
    assert _denied(inter)


@pytest.mark.asyncio
async def test_apply_view_answers_another_admin_with_not_yours() -> None:
    ctx = _ctx()
    view = _apply(ctx, "schedule apply", user=OWNER)
    inter = _inter(ADMIN)
    assert await view.interaction_check(inter) is False
    inter.response.send_message.assert_awaited_once_with(texts.APPLY_NOT_YOURS, ephemeral=True)


@pytest.mark.asyncio
async def test_setup_wizard_opens_the_apply_view_with_setup() -> None:
    assert _apply(_ctx(), "setup").required_rights == ("setup",)


# --- require_right with several keys and a custom non-admin text --------------------------


@pytest.mark.asyncio
async def test_require_right_with_a_tuple_needs_every_key() -> None:
    ctx = _ctx()
    assert await gates.require_right(ctx, _inter(ADMIN), ("setup", "schedule apply"))
    _block(ctx, "schedule apply")
    inter = _inter(ADMIN)
    with patch.object(gates.logger, "info") as info:
        assert not await gates.require_right(ctx, inter, ("setup", "schedule apply"))
    inter.response.send_message.assert_awaited_once_with(texts.RIGHT_DENIED, ephemeral=True)
    assert "schedule apply" in info.call_args.args


@pytest.mark.asyncio
async def test_require_right_uses_the_given_non_admin_text() -> None:
    ctx = _ctx()
    inter = _inter(999)
    assert not await gates.require_right(ctx, inter, "setup", non_admin_text="nope")
    inter.response.send_message.assert_awaited_once_with("nope", ephemeral=True)
    blocked = _inter(ADMIN)
    _block(ctx, "setup")
    assert not await gates.require_right(ctx, blocked, "setup", non_admin_text="nope")
    blocked.response.send_message.assert_awaited_once_with(texts.RIGHT_DENIED, ephemeral=True)


def test_button_rights_document_the_apply_view() -> None:
    assert BUTTON_RIGHTS["bot.ui.schedule_views.ApplyChangesView"] == "schedule apply"
