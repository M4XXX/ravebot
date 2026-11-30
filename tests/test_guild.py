"""Tests for bot/guild.py: the one server the bot works on."""
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

from bot import guild

A, B = SimpleNamespace(id=111111111111111111), SimpleNamespace(id=222222222222222222)


def _bot(*servers: SimpleNamespace) -> MagicMock:
    bot = MagicMock()
    bot.guilds = list(servers)
    by_id = {g.id: g for g in servers}
    bot.get_guild = MagicMock(side_effect=by_id.get)
    return bot


def test_the_only_server_is_home_without_guild_id() -> None:
    assert guild.home_guild(_bot(A)) is A
    assert guild.home_guild_id(_bot(A)) == A.id


def test_no_server_and_no_bot_give_none() -> None:
    assert guild.home_guild(_bot()) is None
    assert guild.home_guild(None) is None
    assert guild.home_guild_id(None) is None


def test_several_servers_without_guild_id_are_not_guessed(caplog) -> None:
    caplog.set_level(logging.WARNING)
    bot = _bot(A, B)
    assert guild.home_guild(bot) is None
    assert guild.home_guild(bot) is None
    warnings = [r for r in caplog.records if "GUILD_ID is not set" in r.getMessage()]
    assert len(warnings) == 1  # warned once, not on every lookup


def test_guild_id_picks_that_server_in_any_order() -> None:
    guild.configure(B.id)
    assert guild.home_guild(_bot(A, B)) is B
    assert guild.home_guild(_bot(B, A)) is B
    assert guild.configured_id() == B.id


def test_guild_id_of_a_server_the_bot_is_not_on(caplog) -> None:
    caplog.set_level(logging.WARNING)
    guild.configure(B.id)
    assert guild.home_guild(_bot(A)) is None
    assert any("not on this server" in r.getMessage() for r in caplog.records)


def test_is_home() -> None:
    bot = _bot(A, B)
    assert not guild.is_home(bot, A.id)  # several servers without GUILD_ID: none
    assert guild.is_home(_bot(A), A.id)
    assert not guild.is_home(_bot(A), B.id)
    assert guild.is_home(_bot(), A.id)  # server list not known yet: nothing refused
    guild.configure(A.id)
    assert guild.is_home(bot, A.id)
    assert not guild.is_home(bot, B.id)
    assert guild.is_home(bot, None)  # direct messages


def test_configure_resets_the_warnings(caplog) -> None:
    caplog.set_level(logging.WARNING)
    guild.home_guild(_bot(A, B))
    guild.configure(None)
    guild.home_guild(_bot(A, B))
    assert len([r for r in caplog.records if "GUILD_ID is not set" in r.getMessage()]) == 2
