"""Tests for PosterReviewView: the persistent poster review buttons."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.ui import texts
from bot.ui.poster_review import PosterReviewView
from tests.conftest import make_real_ctx

ADMIN = 111


def _ctx():
    ctx = make_real_ctx(db=MagicMock())
    ctx.config.admin_user_ids = frozenset({ADMIN})
    ctx.poster_service = MagicMock()
    ctx.poster_service.vote = AsyncMock(return_value="voted")
    ctx.poster_service.new_background = AsyncMock(return_value="new")
    return ctx


def _inter(author_id=ADMIN):
    inter = MagicMock()
    inter.author.id = author_id
    inter.message.id = 500
    inter.response.is_done = MagicMock(return_value=False)
    inter.response.send_message = AsyncMock()
    inter.response.defer = AsyncMock()
    inter.followup.send = AsyncMock()
    return inter


def _button(view, custom_id):
    return next(item for item in view.children if item.custom_id == custom_id)


async def test_view_is_persistent_with_three_buttons() -> None:
    view = PosterReviewView(_ctx())
    assert view.is_persistent()
    assert [c.custom_id for c in view.children] == ["poster:accept", "poster:block", "poster:new"]


@pytest.mark.parametrize(
    ("custom_id", "method", "args", "reply"),
    [
        ("poster:accept", "vote", (500, ADMIN, "accept"), "voted"),
        ("poster:block", "vote", (500, ADMIN, "block"), "voted"),
        ("poster:new", "new_background", (500, ADMIN), "new"),
    ],
)
async def test_buttons_defer_then_call_the_service_with_the_message_id(
    custom_id, method, args, reply
) -> None:
    ctx = _ctx()
    view = PosterReviewView(ctx)
    inter = _inter()
    order = []
    inter.response.defer.side_effect = lambda **kw: order.append(("defer", kw))
    getattr(ctx.poster_service, method).side_effect = lambda *a: order.append("call") or reply
    await _button(view, custom_id).callback(inter)
    getattr(ctx.poster_service, method).assert_awaited_once_with(*args)
    assert order == [("defer", {"ephemeral": True}), "call"]
    inter.followup.send.assert_awaited_once_with(reply, ephemeral=True)


async def test_non_admin_is_refused_privately_without_calling_the_service() -> None:
    ctx = _ctx()
    view = PosterReviewView(ctx)
    inter = _inter(author_id=7)
    await _button(view, "poster:accept").callback(inter)
    inter.response.send_message.assert_awaited_once_with(texts.POSTER_ADMINS_ONLY, ephemeral=True)
    ctx.poster_service.vote.assert_not_awaited()


async def test_maintenance_is_refused() -> None:
    ctx = _ctx()
    ctx.maintenance = "restoring"
    inter = _inter()
    await _button(PosterReviewView(ctx), "poster:new").callback(inter)
    inter.response.send_message.assert_awaited_once_with(texts.MAINTENANCE, ephemeral=True)
    ctx.poster_service.new_background.assert_not_awaited()


async def test_a_service_error_gives_a_private_failure_text() -> None:
    ctx = _ctx()
    ctx.poster_service.vote.side_effect = RuntimeError("boom")
    inter = _inter()
    await _button(PosterReviewView(ctx), "poster:block").callback(inter)
    inter.followup.send.assert_awaited_once_with(texts.POSTER_ACTION_FAILED, ephemeral=True)
