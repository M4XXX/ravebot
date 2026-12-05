"""Tests for linking a guest DJ when a member joins (OnboardingCog.on_member_join)."""
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from bot.cogs import onboarding as mod
from bot.cogs.onboarding import OnboardingCog


def _cog(link=None):
    ctx = MagicMock()
    ctx.dj_admin_service = MagicMock(link_guest=link or AsyncMock(return_value=True))
    cog = OnboardingCog(ctx)
    cog.bot = MagicMock()
    return cog, ctx.dj_admin_service


def _member(guild_id=1):
    return SimpleNamespace(id=5, name="luna_dj", guild=SimpleNamespace(id=guild_id))


async def test_join_in_the_home_guild_links_the_guest() -> None:
    cog, service = _cog()
    member = _member()
    with patch.object(mod, "is_home", return_value=True):
        await cog.on_member_join(member)
    service.link_guest.assert_awaited_once_with(member)


async def test_join_in_another_guild_does_nothing() -> None:
    cog, service = _cog()
    with patch.object(mod, "is_home", return_value=False):
        await cog.on_member_join(_member(2))
    service.link_guest.assert_not_awaited()


async def test_join_without_the_service_does_nothing() -> None:
    cog, _ = _cog()
    cog.ctx.dj_admin_service = None
    cog.ctx.db = MagicMock()
    with patch.object(mod, "is_home", return_value=True):
        assert await cog.on_member_join(_member()) is None
    assert cog.ctx.db.mock_calls == []
    assert cog.ctx.log_service.mock_calls == []


async def test_an_error_while_linking_is_logged_not_raised(caplog) -> None:
    cog, _ = _cog(AsyncMock(side_effect=RuntimeError("db down")))
    with patch.object(mod, "is_home", return_value=True), caplog.at_level(logging.ERROR):
        await cog.on_member_join(_member())
    assert any("guest" in r.getMessage().lower() for r in caplog.records)
