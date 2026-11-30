"""The one Discord server the bot works on.

RaveBot runs one rave on one server. Every service asks ``home_guild(bot)`` for that
server instead of taking the first entry of ``bot.guilds``: Discord does not promise an
order, so with a second server the bot could switch between the two.

- With ``GUILD_ID`` set, the home server is that server (None while the bot is not on it).
- Without it, the home server is the only server the bot is on. On several servers the
  bot does not guess: there is no home server until ``GUILD_ID`` is set.

Commands, buttons and member events from any other server are ignored (see main.py and
the onboarding cog).
"""
import logging
from typing import Any

logger = logging.getLogger(__name__)

_configured: int | None = None
_warned: set[str] = set()

NOT_HOME_TEXT = "RaveBot works on another server. Nothing was done here."


def configure(guild_id: int | None) -> None:
    """Set the GUILD_ID from the configuration (None: the only server the bot is on)."""
    global _configured  # noqa: PLW0603 - one value for the whole process, like the time zone
    _configured = guild_id
    _warned.clear()


def configured_id() -> int | None:
    return _configured


def _warn_once(key: str, message: str, *args: object) -> None:
    if key not in _warned:
        _warned.add(key)
        logger.warning(message, *args)


def home_guild(bot: Any) -> Any | None:
    """The server the bot works on, or None (no server yet, not on GUILD_ID, or several
    servers without GUILD_ID)."""
    if bot is None:
        return None
    if _configured is not None:
        guild = bot.get_guild(_configured)
        if guild is None and getattr(bot, "guilds", None):
            _warn_once(
                "missing",
                "GUILD_ID %s: the bot is not on this server, so it does nothing. "
                "Invite it to that server or correct GUILD_ID.",
                _configured,
            )
        return guild
    guilds = list(getattr(bot, "guilds", None) or ())
    if len(guilds) == 1:
        return guilds[0]
    if len(guilds) > 1:
        _warn_once(
            "several",
            "The bot is on %d servers and GUILD_ID is not set, so it does nothing. "
            "Set GUILD_ID to the server it should work on.",
            len(guilds),
        )
    return None


def home_guild_id(bot: Any) -> int | None:
    guild = home_guild(bot)
    return None if guild is None else guild.id


def is_home(bot: Any, guild_id: int | None) -> bool:
    """False for an event or command from a server that is not the home server.

    Direct messages (no server) always pass. While the bot knows no server yet (before
    Discord sent the list) nothing is refused; with GUILD_ID only that server passes, and
    on several servers without GUILD_ID none does.
    """
    if guild_id is None:
        return True
    if _configured is not None:
        return guild_id == _configured
    guilds = list(getattr(bot, "guilds", None) or ())
    if not guilds:
        return True
    return guild_id == home_guild_id(bot)
