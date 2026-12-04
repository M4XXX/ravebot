"""Tests for bot.services.discord_lookup (finding a member by the unique Discord name)."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from bot.services.discord_lookup import find_member_by_username


def _m(uid: int, name: str, nick: str | None = None, global_name: str | None = None):
    return SimpleNamespace(
        id=uid, name=name, nick=nick, global_name=global_name,
        display_name=nick or global_name or name,
    )


def _guild(members, queried=()):
    guild = MagicMock()
    guild.members = list(members)
    guild.query_members = AsyncMock(return_value=list(queried))
    return guild


async def test_found_in_the_cache_ignoring_case() -> None:
    luna = _m(1, "Luna_DJ")
    guild = _guild([_m(2, "other"), luna])
    assert await find_member_by_username(guild, "luna_dj") is luna
    guild.query_members.assert_not_awaited()


async def test_nick_or_display_name_never_matches() -> None:
    nicked = _m(1, "someone", nick="luna_dj", global_name="luna_dj")
    guild = _guild([nicked], queried=[nicked])
    assert await find_member_by_username(guild, "luna_dj") is None


async def test_cache_miss_falls_back_to_query_members() -> None:
    luna = _m(3, "luna_dj")
    near = _m(4, "luna_dj2")
    guild = _guild([_m(2, "other")], queried=[near, luna])
    assert await find_member_by_username(guild, "luna_dj") is luna
    guild.query_members.assert_awaited_once_with(query="luna_dj", limit=100)


async def test_query_without_an_exact_match_is_none() -> None:
    guild = _guild([], queried=[_m(4, "luna_dj2")])
    assert await find_member_by_username(guild, "luna_dj") is None


async def test_bots_and_legacy_accounts_never_match() -> None:
    robot = SimpleNamespace(id=5, name="luna_dj", bot=True, discriminator="0")
    legacy = SimpleNamespace(id=6, name="luna_dj", bot=False, discriminator="1234")
    guild = _guild([robot, legacy], queried=[robot, legacy])
    assert await find_member_by_username(guild, "luna_dj") is None
    person = SimpleNamespace(id=7, name="luna_dj", bot=False, discriminator="0")
    assert await find_member_by_username(_guild([person]), "luna_dj") is person


async def test_query_limit_is_100() -> None:
    guild = _guild([], queried=[])
    await find_member_by_username(guild, "luna_dj")
    guild.query_members.assert_awaited_once_with(query="luna_dj", limit=100)


async def test_cache_only_lookup_skips_the_query() -> None:
    guild = _guild([], queried=[_m(3, "luna_dj")])
    assert await find_member_by_username(guild, "luna_dj", query=False) is None
    guild.query_members.assert_not_awaited()
