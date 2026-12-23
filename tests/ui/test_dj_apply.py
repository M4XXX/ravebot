"""Tests for the DJ application buttons: Apply, Accept, Decline, Clear decline."""
from unittest.mock import AsyncMock, MagicMock, patch

import disnake
import pytest

from bot.services.dj_apply_settings import CLEAR_RIGHT, REVIEW_RIGHT
from bot.ui import texts
from bot.ui.dj_apply import ApplicationReviewView, ApplyModal, ApplyView, ClearDeclineView
from tests.conftest import make_real_ctx

ADMIN = 111
USER = 222


def _ctx():
    ctx = make_real_ctx(db=MagicMock())
    ctx.config.admin_user_ids = frozenset({ADMIN})
    ctx.maintenance = None
    ctx.dj_application_service = MagicMock()
    ctx.dj_application_service.apply = AsyncMock(return_value="applied")
    ctx.dj_application_service.wants_text = AsyncMock(return_value=False)
    ctx.dj_application_service.decide = AsyncMock(return_value="decided")
    ctx.dj_application_service.clear = AsyncMock(return_value="cleared")
    return ctx


def _inter(author_id=ADMIN, member=True):
    inter = MagicMock()
    inter.author = MagicMock(spec=disnake.Member if member else disnake.User)
    inter.author.id = author_id
    inter.message.id = 500
    inter.response.is_done = MagicMock(return_value=False)
    inter.response.send_message = AsyncMock()
    inter.response.defer = AsyncMock()
    inter.response.send_modal = AsyncMock()
    inter.followup.send = AsyncMock()
    return inter


def _button(view, custom_id):
    return next(item for item in view.children if item.custom_id == custom_id)


async def test_custom_ids_labels_and_styles() -> None:
    ctx = _ctx()
    apply_view, review, clear = ApplyView(ctx), ApplicationReviewView(ctx), ClearDeclineView(ctx)
    for view in (apply_view, review, clear):
        assert view.is_persistent()
    assert [(c.custom_id, c.label, c.style) for c in apply_view.children] == [
        ("djapply:apply", "Apply as DJ", disnake.ButtonStyle.success)
    ]
    assert [(c.custom_id, c.label, c.style) for c in review.children] == [
        ("djapply:accept", "Accept", disnake.ButtonStyle.success),
        ("djapply:decline", "Decline", disnake.ButtonStyle.danger),
    ]
    assert [(c.custom_id, c.label, c.style) for c in clear.children] == [
        ("djapply:clear", "Clear decline", disnake.ButtonStyle.secondary)
    ]


async def test_apply_works_for_a_non_admin_and_defers_first() -> None:
    ctx = _ctx()
    inter = _inter(USER)
    order = []
    inter.response.defer.side_effect = lambda **kw: order.append(("defer", kw))
    ctx.dj_application_service.apply.side_effect = lambda m: order.append("call") or "applied"
    await _button(ApplyView(ctx), "djapply:apply").callback(inter)
    assert order == [("defer", {"ephemeral": True}), "call"]
    ctx.dj_application_service.apply.assert_awaited_once_with(inter.author)
    inter.followup.send.assert_awaited_once_with("applied", ephemeral=True)


async def test_apply_by_a_non_member_is_not_available() -> None:
    ctx = _ctx()
    inter = _inter(USER, member=False)
    await _button(ApplyView(ctx), "djapply:apply").callback(inter)
    ctx.dj_application_service.apply.assert_not_awaited()
    inter.response.send_message.assert_awaited_once_with(texts.DJ_APPLY_UNAVAILABLE, ephemeral=True)


async def test_apply_without_a_service_is_not_available() -> None:
    ctx = _ctx()
    ctx.dj_application_service = None
    inter = _inter(USER)
    await _button(ApplyView(ctx), "djapply:apply").callback(inter)
    inter.response.send_message.assert_awaited_once_with(texts.DJ_APPLY_UNAVAILABLE, ephemeral=True)


async def test_apply_in_maintenance_is_refused() -> None:
    ctx = _ctx()
    ctx.maintenance = "import"
    inter = _inter(USER)
    await _button(ApplyView(ctx), "djapply:apply").callback(inter)
    ctx.dj_application_service.apply.assert_not_awaited()
    inter.response.send_message.assert_awaited_once_with(texts.MAINTENANCE, ephemeral=True)


async def test_apply_failure_answers_with_the_failed_text() -> None:
    ctx = _ctx()
    ctx.dj_application_service.apply.side_effect = RuntimeError("boom")
    inter = _inter(USER)
    await _button(ApplyView(ctx), "djapply:apply").callback(inter)
    inter.followup.send.assert_awaited_once_with(texts.DJ_APPLY_FAILED, ephemeral=True)


@pytest.mark.parametrize(
    ("custom_id", "accept"), [("djapply:accept", True), ("djapply:decline", False)]
)
async def test_review_buttons_defer_then_call_decide(custom_id, accept) -> None:
    ctx = _ctx()
    inter = _inter(ADMIN)
    await _button(ApplicationReviewView(ctx), custom_id).callback(inter)
    inter.response.defer.assert_awaited_once_with(ephemeral=True)
    ctx.dj_application_service.decide.assert_awaited_once_with(500, ADMIN, accept)
    inter.followup.send.assert_awaited_once_with("decided", ephemeral=True)


async def test_clear_button_calls_clear() -> None:
    ctx = _ctx()
    inter = _inter(ADMIN)
    await _button(ClearDeclineView(ctx), "djapply:clear").callback(inter)
    ctx.dj_application_service.clear.assert_awaited_once_with(500, ADMIN)
    inter.followup.send.assert_awaited_once_with("cleared", ephemeral=True)


@pytest.mark.parametrize(
    ("view_cls", "custom_id", "method"),
    [
        (ApplicationReviewView, "djapply:accept", "decide"),
        (ApplicationReviewView, "djapply:decline", "decide"),
        (ClearDeclineView, "djapply:clear", "clear"),
    ],
)
async def test_a_non_admin_is_refused_with_the_admins_only_text(
    view_cls, custom_id, method
) -> None:
    ctx = _ctx()
    inter = _inter(USER)
    await _button(view_cls(ctx), custom_id).callback(inter)
    getattr(ctx.dj_application_service, method).assert_not_awaited()
    inter.response.send_message.assert_awaited_once_with(texts.DJ_APPLY_ADMINS_ONLY, ephemeral=True)


@pytest.mark.parametrize(
    ("view_cls", "custom_id", "right"),
    [
        (ApplicationReviewView, "djapply:accept", REVIEW_RIGHT),
        (ClearDeclineView, "djapply:clear", CLEAR_RIGHT),
    ],
)
async def test_each_button_checks_its_right(view_cls, custom_id, right) -> None:
    ctx = _ctx()
    inter = _inter(ADMIN)
    with patch("bot.ui.dj_apply.require_right", AsyncMock(return_value=False)) as req:
        await _button(view_cls(ctx), custom_id).callback(inter)
    assert req.await_args.args[2] == right


async def test_review_without_a_service_is_not_available() -> None:
    ctx = _ctx()
    ctx.dj_application_service = None
    inter = _inter(ADMIN)
    await _button(ApplicationReviewView(ctx), "djapply:accept").callback(inter)
    inter.response.send_message.assert_awaited_once_with(texts.DJ_APPLY_UNAVAILABLE, ephemeral=True)


async def test_review_failure_answers_with_the_failed_text() -> None:
    ctx = _ctx()
    ctx.dj_application_service.decide.side_effect = RuntimeError("boom")
    inter = _inter(ADMIN)
    await _button(ApplicationReviewView(ctx), "djapply:accept").callback(inter)
    inter.followup.send.assert_awaited_once_with(texts.DJ_APPLY_FAILED, ephemeral=True)


# --- the application form --------------------------------------------------------------


async def test_apply_opens_the_form_before_any_other_answer() -> None:
    ctx = _ctx()
    ctx.dj_application_service.wants_text.return_value = True
    inter = _inter(USER)
    await _button(ApplyView(ctx), "djapply:apply").callback(inter)
    modal = inter.response.send_modal.await_args.args[0]
    assert isinstance(modal, ApplyModal)
    inter.response.defer.assert_not_awaited()
    ctx.dj_application_service.apply.assert_not_awaited()


async def test_the_form_respects_the_discord_limits() -> None:
    data = ApplyModal(_ctx()).to_components()
    assert len(data["title"]) <= 45 and len(data["components"]) == 4
    labels = data["components"][1:]
    assert [c["component"]["custom_id"] for c in labels] == [
        "about", "genres", "style"
    ]
    assert [label["label"] for label in labels] == [
        "About you and experience", "Main Genre", "Live or presets"
    ]
    for label in labels:
        assert len(label["label"]) <= 45 and len(label["description"]) <= 100
        assert label["component"]["required"] is True
    assert all(label["component"]["max_length"] <= 500 for label in labels[:2])
    style = labels[2]["component"]
    assert [o["label"] for o in style["options"]] == [
        "Preset", "Live stream", "Preset & live stream"
    ]
    assert style["min_values"] == style["max_values"] == 1


async def test_submitting_the_form_applies_with_the_answers() -> None:
    ctx = _ctx()
    inter = _inter(USER)
    inter.values = {"about": "a", "genres": "b", "style": ["Live stream"]}
    await ApplyModal(ctx).callback(inter)
    ctx.dj_application_service.apply.assert_awaited_once_with(
        inter.author, {"about": "a", "genres": "b", "style": "Live stream"}
    )
    inter.followup.send.assert_awaited_once_with("applied", ephemeral=True)


async def test_the_form_is_refused_in_maintenance_and_for_non_members() -> None:
    ctx = _ctx()
    inter = _inter(USER, member=False)
    inter.values = {}
    await ApplyModal(ctx).callback(inter)
    ctx.maintenance = "restore"
    await ApplyModal(ctx).callback(_inter(USER))
    ctx.dj_application_service.apply.assert_not_awaited()
