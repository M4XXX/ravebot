"""Admin management of the DJ list: add, edit and delete DJs (guests included).

Used by the admin page and the /dj commands. A guest is a DJ without a Discord
account. The djs table is keyed by Discord user id, so a guest gets a negative id
made up by the bot (see next_guest_id); Discord ids are positive. The bot never
contacts guests (no invites, reminders or booking notices).

Every method returns a DjResult and never raises for expected problems. Changes are
written to Postgres; the Notion mirror follows in the background (changed()).
"""
import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import asyncpg

from bot.db import events as db_events
from bot.db import mirror as db_mirror
from bot.db.bookings import get_dj_slot_locks
from bot.db.djs import (
    DjChanged,
    convert_guest,
    delete_dj,
    dj_name_exists,
    find_guest_by_discord_name,
    get_all_dj_rows,
    get_dj_row,
    get_logo_image,
    insert_dj,
    list_named_guests,
    next_guest_id,
    update_dj_fields,
    update_dj_fields_if,
)
from bot.guild import home_guild
from bot.services.discord_lookup import find_member_by_username, is_person
from bot.services.dj_fingerprint import dj_fingerprint
from bot.services.dj_sync import sync_dj
from bot.services.dj_validation import (
    check_link,
    check_name,
    check_optional_link,
    check_vrchat,
    clean_text,
)
from bot.services.logo import LogoError, process_logo_async
from bot.services.management_lineup import notify_management
from bot.sync.worker import changed
from bot.ui import texts
from bot.ui.embeds import _safe_dj_name

if TYPE_CHECKING:
    from bot.context import BotContext
    from bot.notion.models import EventInfo

logger = logging.getLogger(__name__)

NOT_READY = "The bot is not ready yet. Please try again in a moment."
UNKNOWN_DJ = "There is no DJ with this name."
_LOGO_TEXT = {
    "too_big": "The logo is too big. Use a PNG or JPEG under 5 MB.",
    "not_image": "The logo is not a usable image. Use a PNG or JPEG under 5 MB.",
}
_LOGO_DEFAULT = "The logo could not be read. Use a PNG or JPEG under 5 MB."
BOTH_TEXT = "Enter either a Discord user ID or a Discord user name, not both."
BAD_NAME_TEXT = (
    "This is not a valid Discord user name (2 to 32 characters: letters a to z, digits, "
    "_ and .)."
)
LOOKUP_FAILED_TEXT = "The Discord user name could not be checked; saved as a guest."
LINK_FAILED_TEXT = "Saved. Linking to the Discord account failed and will be retried."
GUEST_ONLY_TEXT = "A Discord user name can be stored only for a guest DJ."
ALREADY_DJ_NOT_LINKED_TEXT = "Saved. @{name} is already a DJ, so the guest was not linked."
DJ_CHANGED_TEXT = "The DJ was changed meanwhile, so nothing was saved."
_NAME_PATTERN = re.compile(r"[a-z0-9_.]{2,32}")
# Most Discord member queries one member_resolver makes (a server not fully cached)
MAX_MEMBER_QUERIES = 50


def logo_error_text(exc: LogoError) -> str:
    """The text shown to an admin for an unusable DJ logo."""
    return _LOGO_TEXT.get(exc.reason, _LOGO_DEFAULT)


def _duplicate_text(
    exc: asyncpg.UniqueViolationError, name: str, discord_name: str | None = None
) -> str:
    constraint = getattr(exc, "constraint_name", None)
    if constraint == "ux_djs_dj_name_norm":
        return f'There is already a DJ called "{name}".'
    if constraint == "ux_djs_discord_name":
        return f'Another DJ already has the Discord user name "{discord_name}".'
    return "This DJ already exists."


def normalize_discord_name(raw: str | None) -> str | None:
    """A Discord user name typed by an admin, lowercase without a leading @; None if empty.

    Raises ValueError unless it is a valid account name (2 to 32 of a-z, 0-9, _ and .).
    """
    text = (raw or "").strip()
    if text.startswith("@"):
        text = text[1:]
    text = text.lower()
    if not text:
        return None
    if _NAME_PATTERN.fullmatch(text) is None:
        raise ValueError(BAD_NAME_TEXT)
    return text


@dataclass
class DjResult:
    ok: bool
    message: str
    warnings: tuple[str, ...] = ()
    # For the admin history: the DJ's name, the changed fields (label, old, new) of an
    # edit, and the number of bookings a delete cancelled.
    dj_name: str | None = None
    changes: tuple[tuple[str, object, object], ...] = ()
    count: int = 0
    # An edit linked the guest to a server member (the DJ now has their Discord ID).
    linked: bool = False

    def reply_text(self) -> str:
        """The message with the warnings appended, for a chat reply."""
        return "\n".join([self.message, *(f"Warning: {w}" for w in self.warnings)])


# edit column -> label in the admin history
_FIELD_LABELS = {
    "dj_name": "name",
    "stream_url_primary": "link",
    "stream_url_backup": "backup link",
    "vrchat_name": "VRChat name",
    "discord_name": "Discord name",
}


def _changes(row: dict, updates: dict[str, object]) -> tuple[tuple[str, object, object], ...]:
    """The fields of an edit whose value really changes: (label, old, new). A new logo is
    listed without values (the image is not shown)."""
    out: list[tuple[str, object, object]] = []
    for column, label in _FIELD_LABELS.items():
        if column in updates and updates[column] != row.get(column):
            out.append((label, row.get(column), updates[column]))
    if "logo_image" in updates and (updates["logo_image"] is not None or row.get("has_logo")):
        out.append(("logo", None, None))
    return tuple(out)


def is_guest(dj_id: int) -> bool:
    return dj_id < 0


def parse_discord_id(raw: str | None) -> int | None:
    """A Discord user id typed by an admin, or None when it is not one."""
    text = (raw or "").strip()
    if not (text.isascii() and text.isdigit() and 17 <= len(text) <= 20):
        return None
    value = int(text)
    return value if value < 2**63 else None


class DjAdminService:
    def __init__(self, ctx: "BotContext", bot: Any) -> None:
        self._ctx = ctx
        self._bot = bot
        self._lock = asyncio.Lock()  # one add/edit/link at a time: name checks and guest ids
        # (guest id, member id) pairs already reported as "already a DJ": one note each
        self._noted: set[tuple[int, int]] = set()

    # --- reading ---

    async def list_djs(self) -> list[dict]:
        if self._ctx.db is None:
            return []
        return await get_all_dj_rows(self._ctx.db)

    async def get_dj(self, dj_id: int) -> dict | None:
        if self._ctx.db is None:
            return None
        return await get_dj_row(self._ctx.db, dj_id)

    async def get_dj_logo(self, dj_id: int) -> bytes | None:
        """The stored (already processed) logo of a DJ, or None."""
        if self._ctx.db is None:
            return None
        return await get_logo_image(self._ctx.db, dj_id)

    async def find_by_name(self, name: str) -> dict | None:
        wanted = clean_text(name).lower()
        for row in await self.list_djs():
            if clean_text(row["dj_name"]).lower() == wanted:
                return row
        return None

    async def future_bookings(self, dj_id: int) -> "list[tuple[EventInfo, int]]":
        """The DJ's bookings in events that are still upcoming: (event, slot_index)."""
        db = self._ctx.db
        if db is None:
            return []
        locks = await get_dj_slot_locks(db, dj_id)
        if not locks:
            return []
        events = {e.page_id: e for e in await db_events.list_events(db)}
        found = [(events[x["event_id"]], x["slot_index"]) for x in locks if x["event_id"] in events]
        return sorted(found, key=lambda item: (item[0].date, item[1]))

    # --- validation ---

    @staticmethod
    async def _logo(data: bytes | None) -> tuple[bytes | None, str | None]:
        if not data:
            return None, None
        try:
            return await process_logo_async(data), None
        except LogoError as exc:
            return None, logo_error_text(exc)

    # --- add ---

    async def add_dj(
        self,
        *,
        admin_name: str,
        name: str,
        link: str,
        alt_link: str | None = None,
        vrchat: str | None = None,
        discord_id: int | None = None,
        logo: bytes | None = None,
        discord_name: str | None = None,
        notify: bool = True,
    ) -> DjResult:
        """Add a DJ. With ``discord_name`` (never together with ``discord_id``) a member of
        the server with that name is added with their ID; otherwise the DJ is a guest that
        keeps the name (linked when the member joins). ``notify=False`` skips the admin log
        note."""
        db = self._ctx.db
        if db is None:
            return DjResult(False, NOT_READY)
        if discord_id is not None and (discord_name or "").strip():
            return DjResult(False, BOTH_TEXT)
        try:
            wanted = normalize_discord_name(discord_name)
        except ValueError:
            return DjResult(False, BAD_NAME_TEXT)
        clean_name, err = check_name(name)
        if err:
            return DjResult(False, err)
        link_check = check_link(link, "stream link")
        if link_check.error:
            return DjResult(False, link_check.error)
        clean_link = link_check.value
        alt_check = check_optional_link(alt_link)
        if alt_check.error:
            return DjResult(False, alt_check.error)
        clean_alt = alt_check.value
        warnings = (*link_check.warnings, *alt_check.warnings)
        clean_vrchat, err = check_vrchat(vrchat)
        if err:
            return DjResult(False, err)
        image, err = await self._logo(logo)
        if err:
            return DjResult(False, err)
        assert clean_name is not None and clean_link is not None
        stored_name = None
        if wanted is not None:
            member, failed = await self._find_member(wanted)
            if member is not None:
                discord_id = int(member.id)
            else:
                stored_name = wanted
                if failed:
                    warnings = (*warnings, LOOKUP_FAILED_TEXT)
        async with self._lock:
            if await dj_name_exists(db, clean_name):
                return DjResult(False, f'There is already a DJ called "{clean_name}".')
            if discord_id is not None and await get_dj_row(db, discord_id) is not None:
                return DjResult(False, "This Discord user is already a DJ.")
            dj_id = discord_id if discord_id is not None else await next_guest_id(db)
            try:
                await insert_dj(
                    db,
                    discord_user_id=dj_id,
                    dj_name=clean_name,
                    vrchat_name=clean_vrchat,
                    logo_url=None,
                    stream_url_primary=clean_link,
                    stream_url_backup=clean_alt,
                    logo_image=image,
                    active_booking=discord_id is not None,
                    discord_name=stored_name,
                )
            except asyncpg.UniqueViolationError as exc:
                return DjResult(False, _duplicate_text(exc, clean_name, stored_name))
        await sync_dj(self._ctx, dj_id)
        if notify:
            await self._log(admin_name, "added", clean_name)
        what = "guest DJ" if is_guest(dj_id) else "DJ"
        return DjResult(True, f"Added the {what} {clean_name}.", warnings, dj_name=clean_name)

    # --- edit ---

    async def edit_dj(
        self,
        *,
        admin_name: str,
        dj_id: int,
        fields: dict[str, str | None],
        logo: bytes | None = None,
        clear_logo: bool = False,
        notify: bool = True,
        expected_fingerprint: str | None = None,
    ) -> DjResult:
        """Change the given fields. Keys: name, link, alt_link, vrchat, discord_name.

        ``clear_logo`` removes the stored logo (not together with ``logo``); ``notify=False``
        skips the admin log note. With ``expected_fingerprint`` (dj_fingerprint of the DJ
        as the caller saw it) the DJ is checked again in the write transaction, row
        locked, and a DJ changed since is not written: DjResult(False, DJ_CHANGED_TEXT).

        An empty alt_link, vrchat or discord_name clears it; name and link cannot be empty.
        discord_name is only for a guest, and not for a name of a member of the server.
        """
        db = self._ctx.db
        if db is None:
            return DjResult(False, NOT_READY)
        row = await get_dj_row(db, dj_id)
        if row is None:
            return DjResult(False, UNKNOWN_DJ)
        if clear_logo and logo:
            return DjResult(False, "Give a new logo or clear it, not both.")
        updates: dict[str, object] = {}
        warnings: tuple[str, ...] = ()
        link_to: Any = None  # the member a guest's new Discord user name belongs to
        relink: Any = None  # the member a guest's unchanged Discord user name belongs to
        if "name" in fields:
            clean_name, err = check_name(fields["name"] or "")
            if err:
                return DjResult(False, err)
            updates["dj_name"] = clean_name
        if "link" in fields:
            link_check = check_link(fields["link"] or "", "stream link")
            if link_check.error:
                return DjResult(False, link_check.error)
            warnings += link_check.warnings
            updates["stream_url_primary"] = link_check.value
        if "alt_link" in fields:
            alt_check = check_optional_link(fields["alt_link"])
            if alt_check.error:
                return DjResult(False, alt_check.error)
            warnings += alt_check.warnings
            updates["stream_url_backup"] = alt_check.value
        if "vrchat" in fields:
            clean_vrchat, err = check_vrchat(fields["vrchat"])
            if err:
                return DjResult(False, err)
            updates["vrchat_name"] = clean_vrchat
        if "discord_name" in fields:
            if not is_guest(dj_id):
                return DjResult(False, GUEST_ONLY_TEXT)
            try:
                wanted = normalize_discord_name(fields["discord_name"])
            except ValueError:
                return DjResult(False, BAD_NAME_TEXT)
            if wanted is not None and wanted != row.get("discord_name"):
                link_to, _ = await self._find_member(wanted)
            elif wanted is not None:
                # The member of an unchanged name may have joined since: linked on save,
                # as the event poll would (the Check on the edit page says so)
                relink, _ = await self._find_member(wanted)
            updates["discord_name"] = wanted
        image, err = await self._logo(logo)
        if err:
            return DjResult(False, err)
        if image is not None:
            updates["logo_image"] = image
        elif clear_logo and row.get("has_logo"):
            updates["logo_image"] = None
        if not updates:
            return DjResult(False, "Nothing to change.")
        changes = _changes(row, updates)
        linked = False
        async with self._lock:
            new_name = updates.get("dj_name")
            if isinstance(new_name, str) and await dj_name_exists(
                db, new_name, exclude_user_id=dj_id
            ):
                return DjResult(False, f'There is already a DJ called "{new_name}".')
            if link_to is not None:
                existing = await get_dj_row(db, int(link_to.id))
                if existing is not None:
                    return DjResult(
                        False,
                        f"@{updates['discord_name']} is already the DJ "
                        f"{existing['dj_name']}. The guest was not linked.",
                    )
            try:
                if expected_fingerprint is None:
                    updated = await update_dj_fields(db, dj_id, **updates)
                else:
                    wanted_print = expected_fingerprint
                    updated = await update_dj_fields_if(
                        db, dj_id, lambda current: dj_fingerprint([current]) == wanted_print,
                        **updates,
                    )
            except DjChanged:
                return DjResult(False, DJ_CHANGED_TEXT)
            except asyncpg.UniqueViolationError as exc:
                stored = updates.get("discord_name")
                taken = stored if isinstance(stored, str) else None
                return DjResult(False, _duplicate_text(exc, str(new_name), taken))
            if not updated:
                return DjResult(False, UNKNOWN_DJ)
            if link_to is not None:
                try:
                    linked = await convert_guest(db, dj_id, int(link_to.id))
                except Exception:
                    # The edit is saved; the event poll (link_all_guests) tries again
                    logger.exception("Linking guest DJ %s failed", dj_id)
                    warnings = (*warnings, LINK_FAILED_TEXT)
        notify_management(self._ctx)
        if relink is not None:
            username = str(updates["discord_name"])
            relinked, note = await self._link_unchanged(dj_id, relink, username)
            if note is not None:
                warnings = (*warnings, note)
            if relinked:
                fresh = await get_dj_row(db, int(relink.id))
                name = fresh["dj_name"] if fresh is not None else row["dj_name"]
                if notify:
                    await self._log(admin_name, "edited", name)
                return DjResult(
                    True, f"Saved {name} and linked the guest to @{username}.", warnings,
                    dj_name=name, changes=changes, linked=True,
                )
        final_id = int(link_to.id) if linked and link_to is not None else dj_id
        fresh = await get_dj_row(db, final_id)
        name = fresh["dj_name"] if fresh is not None else row["dj_name"]
        if notify:
            await self._log(admin_name, "edited", name)
        if linked:
            await self._after_link(dj_id, final_id, name, str(updates["discord_name"]))
            return DjResult(
                True, f"Saved {name} and linked the guest to @{updates['discord_name']}.",
                warnings, dj_name=name, changes=changes, linked=True,
            )
        await sync_dj(self._ctx, dj_id)
        return DjResult(True, f"Saved {name}.", warnings, dj_name=name, changes=changes)

    async def _link_unchanged(
        self, dj_id: int, member: Any, username: str
    ) -> tuple[bool, str | None]:
        """Link the saved guest ``dj_id`` to ``member`` (`_link`: a member who is already a
        DJ is not merged and the admin log gets one note). (linked, warning or None)."""
        db = self._ctx.db
        assert db is not None
        guest = await get_dj_row(db, dj_id)
        if guest is None:
            return False, None
        try:
            if await self._link({**guest, "discord_name": username}, member):
                return True, None
        except Exception:
            # The edit is saved; the event poll (link_all_guests) tries again
            logger.exception("Linking guest DJ %s failed", dj_id)
            return False, LINK_FAILED_TEXT
        if await get_dj_row(db, int(member.id)) is not None:
            return False, ALREADY_DJ_NOT_LINKED_TEXT.format(name=username)
        return False, None

    # --- linking a guest to the member with their Discord user name ---

    async def link_guest(self, member: Any) -> bool:
        """Link the guest that stores ``member``'s Discord user name to the member.

        Called when a member joins. True when a guest became a normal DJ. When the member
        is already a DJ nothing is merged and the admin log gets one note.
        """
        db = self._ctx.db
        if db is None or self._ctx.maintenance or not is_person(member):
            return False
        name = str(getattr(member, "name", "") or "").lower()
        if not name:
            return False
        guest = await find_guest_by_discord_name(db, name)
        if guest is None:
            return False
        return await self._link(guest, member)

    async def link_all_guests(self, guild: Any) -> int:
        """Link every guest whose member is on the server already; returns how many.

        Run on the event poll, so a join missed while the bot was offline is not lost.
        Stops at the first failed Discord lookup (tried again on the next poll).
        """
        db = self._ctx.db
        if db is None or guild is None or self._ctx.maintenance:
            return 0
        guests = await list_named_guests(db)
        # A fully cached member list answers without asking Discord for each guest
        query = getattr(guild, "chunked", False) is not True
        linked = 0
        for guest in guests:
            try:
                member = await find_member_by_username(
                    guild, guest["discord_name"].lower(), query=query
                )
            except Exception:
                logger.warning("Could not look up the members for guest DJs", exc_info=True)
                break
            if member is None:
                continue
            try:
                if await self._link(guest, member):
                    linked += 1
            except Exception:
                logger.exception("Linking guest DJ %s failed", guest["discord_user_id"])
        return linked

    async def _link(self, guest: dict, member: Any) -> bool:
        db = self._ctx.db
        assert db is not None
        guest_id = int(guest["discord_user_id"])
        real_id = int(member.id)
        username = str(guest["discord_name"]).lower()
        async with self._lock:
            converted = await convert_guest(db, guest_id, real_id)
        if not converted:
            # Note only a real conflict: another DJ owns the id while the guest still
            # exists. Guest gone means a concurrent path already linked it. The real-id
            # row is read first: a link finishing in between then leaves no guest row.
            if (
                (guest_id, real_id) not in self._noted
                and await get_dj_row(db, real_id) is not None
                and await get_dj_row(db, guest_id) is not None
            ):
                self._noted.add((guest_id, real_id))
                await self._post(
                    "attention",
                    f"Guest {_safe_dj_name(guest['dj_name'])} matches "
                    f"@{_safe_dj_name(username)}, who is already a DJ. Not linked.",
                )
            return False
        notify_management(self._ctx)
        await self._after_link(guest_id, real_id, guest["dj_name"], username)
        return True

    async def _after_link(self, guest_id: int, real_id: int, dj_name: str, username: str) -> None:
        """Notion mirror and admin log after a guest became the DJ ``real_id``."""
        # The old key has no row any more, so the worker trashes its page; the new key
        # gets a fresh page, and the moved slots point at it.
        await sync_dj(self._ctx, guest_id)
        await sync_dj(self._ctx, real_id)
        db = self._ctx.db
        if db is not None:
            try:
                for lock in await get_dj_slot_locks(db, real_id):
                    changed(self._ctx, "slot", f"{lock['event_id']}:{lock['slot_index']}")
            except Exception:
                logger.warning("Could not queue the slots of DJ %s", real_id, exc_info=True)
        logger.info("Linked guest DJ %s to Discord user %s", guest_id, real_id)
        await self._post(
            "notice",
            f"The bot linked guest {_safe_dj_name(dj_name)} to @{_safe_dj_name(username)}.",
        )

    # --- delete ---

    async def delete_dj(self, *, admin_name: str, dj_id: int) -> DjResult:
        """Delete a DJ and cancel their bookings in upcoming events.

        If a booking cannot be cancelled, nothing is deleted. Past bookings stay.
        """
        db = self._ctx.db
        booking = self._ctx.admin_booking_service
        if db is None or booking is None:
            return DjResult(False, NOT_READY)
        row = await get_dj_row(db, dj_id)
        if row is None:
            return DjResult(False, UNKNOWN_DJ)
        name = row["dj_name"]
        # A DJ in the middle of booking or cancelling must not be deleted under it
        flow = None if is_guest(dj_id) else self._ctx.get_user_lock(dj_id)
        if flow is not None:
            if flow.locked():
                return DjResult(
                    False, f"{name} is booking or cancelling right now. Try again in a minute."
                )
            await flow.acquire()
        try:
            return await self._delete(admin_name, dj_id, name)
        finally:
            if flow is not None:
                flow.release_if(flow.token, notify=False)  # the DJ did nothing: no menu

    async def _delete(self, admin_name: str, dj_id: int, name: str) -> DjResult:
        db = self._ctx.db
        booking = self._ctx.admin_booking_service
        assert db is not None and booking is not None
        try:
            bookings = await self.future_bookings(dj_id)
        except Exception:
            logger.warning("Could not list the bookings of DJ %s", dj_id, exc_info=True)
            return DjResult(False, "Could not read the bookings. Try again.")
        for event, slot_index in bookings:
            ok, message = await booking.cancel_slot_override(
                admin_name=admin_name,
                dj_id=dj_id,
                dj_name=name,
                event_name=event.event_id,
                slot_num=slot_index + 1,
            )
            if not ok:
                return DjResult(
                    False,
                    f"Could not cancel {name} in {event.event_id}: {message} "
                    "The DJ was not deleted.",
                )
        key = str(dj_id)
        try:
            # Read before the delete: the worker trashes this Notion page afterwards
            known = await db_mirror.get(db, "dj", key)
            await delete_dj(db, dj_id)
        except Exception:
            logger.exception("Deleting DJ %s failed", dj_id)
            return DjResult(False, "The database could not be updated. The DJ was not deleted.")
        changed(
            self._ctx, "dj", key, op="delete",
            notion_page_id=known.notion_page_id if known is not None else None,
        )
        await self._log(admin_name, "removed", name)
        count = len(bookings)
        extra = f" {count} upcoming booking{'s' if count != 1 else ''} cancelled." if count else ""
        return DjResult(True, f"Deleted {name}.{extra}", dj_name=name, count=count)

    # --- helpers ---

    async def member_id(self, name: str) -> int | None:
        """The Discord ID of the home server member with this (normalized) account name,
        resolved as add_dj resolves a Discord user name; None when there is no such member
        or the lookup failed (add_dj then saves a guest)."""
        member, _failed = await self._find_member(name)
        return int(member.id) if member is not None else None

    def member_resolver(self) -> "Callable[[str], Awaitable[int | None]]":
        """A member_id for many names (the DJ import): the account names of the home
        server's member cache are read once (persons only, case ignored); a name not in
        it is asked from Discord only when the member list is not fully cached, and at
        most MAX_MEMBER_QUERIES times, after which it counts as no member."""
        guild = home_guild(self._bot)
        cached: dict[str, int] = {}
        for member in (getattr(guild, "members", ()) or ()) if guild is not None else ():
            raw = getattr(member, "name", None)
            if isinstance(raw, str) and is_person(member):
                cached.setdefault(raw.lower(), int(member.id))
        can_query = guild is not None and getattr(guild, "chunked", False) is not True
        left = MAX_MEMBER_QUERIES

        async def resolve(name: str) -> int | None:
            nonlocal left
            if name in cached:
                return cached[name]
            if not can_query or left <= 0:
                return None
            left -= 1
            try:
                member = await find_member_by_username(guild, name)
            except Exception:
                logger.warning("Could not look up a Discord user name", exc_info=True)
                return None
            return int(member.id) if member is not None else None

        return resolve

    async def _find_member(self, name: str) -> tuple[Any, bool]:
        """(The member of the home server with this account name or None, lookup failed).

        A failed lookup counts as not found: the DJ can still be saved (as a guest).
        No home server to look in is a failed lookup.
        """
        guild = home_guild(self._bot)
        if guild is None:
            return None, True
        try:
            return await find_member_by_username(guild, name), False
        except Exception:
            logger.warning("Could not look up a Discord user name", exc_info=True)
            return None, True

    async def _post(self, kind: str, text: str) -> None:
        """An admin log entry about guest linking (text already escaped). Never raises."""
        service = self._ctx.log_service
        if service is None:
            return
        try:
            if kind == "attention":
                await service.log_attention(texts.LOG_DJ_LIST_TITLE, text)
            else:
                await service.log_notice(texts.LOG_DJ_LIST_TITLE, text)
        except Exception:
            logger.warning("Could not log the guest link", exc_info=True)

    async def _log(self, admin_name: str, action: str, dj_name: str) -> None:
        service = self._ctx.log_service
        if service is None:
            return
        try:
            await service.log_dj_list_change(admin_name, action, dj_name)
        except Exception:
            logger.warning("Could not log the DJ list change", exc_info=True)
