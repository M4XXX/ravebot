"""Find a member of the home server by their unique Discord user name (the @name).

Only the account name counts: a server nickname or display name never matches, so a
lookup finds zero or one member. The name must already be normalized (lowercase, no @;
see dj_admin.normalize_discord_name).
"""
from typing import Any

import disnake

_QUERY_LIMIT = 10


def _matches(member: Any, name: str) -> bool:
    raw = getattr(member, "name", None)
    return isinstance(raw, str) and raw.lower() == name


async def find_member_by_username(guild: Any, name: str) -> "disnake.Member | None":
    """The member whose account name is ``name``, or None.

    Looks in the member cache first, then asks Discord (query_members, a prefix search)
    and keeps only an exact match. Discord errors are raised.
    """
    for member in getattr(guild, "members", ()) or ():
        if _matches(member, name):
            return member
    for member in await guild.query_members(query=name, limit=_QUERY_LIMIT):
        if _matches(member, name):
            return member
    return None
