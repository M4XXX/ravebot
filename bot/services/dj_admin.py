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
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import asyncpg

from bot.db import events as db_events
from bot.db import mirror as db_mirror
from bot.db.bookings import get_dj_slot_locks
from bot.db.djs import (
    delete_dj,
    dj_name_exists,
    get_all_dj_rows,
    get_dj_row,
    get_logo_image,
    insert_dj,
    next_guest_id,
    update_dj_fields,
)
from bot.guild import home_guild
from bot.services.discord_lookup import find_member_by_username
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
NAME_ON_SERVER_TEXT = "This Discord user is on the server. Enter their Discord user ID instead."
GUEST_ONLY_TEXT = "A Discord user name can be stored only for a guest DJ."
_NAME_PATTERN = re.compile(r"[a-z0-9_.]{2,32}")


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

    def reply_text(self) -> str:
        """The message with the warnings appended, for a chat reply."""
        return "\n".join([self.message, *(f"Warning: {w}" for w in self.warnings)])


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
        self._lock = asyncio.Lock()  # one add/edit at a time: name checks and guest ids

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
    ) -> DjResult:
        """Add a DJ. With ``discord_name`` (never together with ``discord_id``) a member of
        the server with that name is added with their ID; otherwise the DJ is a guest that
        keeps the name (linked when the member joins)."""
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
            member = await self._find_member(wanted)
            if member is not None:
                discord_id = int(member.id)
            else:
                stored_name = wanted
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
        await self._log(admin_name, "added", clean_name)
        what = "guest DJ" if is_guest(dj_id) else "DJ"
        return DjResult(True, f"Added the {what} {clean_name}.", warnings)

    # --- edit ---

    async def edit_dj(
        self,
        *,
        admin_name: str,
        dj_id: int,
        fields: dict[str, str | None],
        logo: bytes | None = None,
    ) -> DjResult:
        """Change the given fields. Keys: name, link, alt_link, vrchat, discord_name.

        An empty alt_link, vrchat or discord_name clears it; name and link cannot be empty.
        discord_name is only for a guest, and not for a name of a member of the server.
        """
        db = self._ctx.db
        if db is None:
            return DjResult(False, NOT_READY)
        row = await get_dj_row(db, dj_id)
        if row is None:
            return DjResult(False, UNKNOWN_DJ)
        updates: dict[str, object] = {}
        warnings: tuple[str, ...] = ()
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
            if wanted is not None and await self._find_member(wanted) is not None:
                return DjResult(False, NAME_ON_SERVER_TEXT)
            updates["discord_name"] = wanted
        image, err = await self._logo(logo)
        if err:
            return DjResult(False, err)
        if image is not None:
            updates["logo_image"] = image
        if not updates:
            return DjResult(False, "Nothing to change.")
        async with self._lock:
            new_name = updates.get("dj_name")
            if isinstance(new_name, str) and await dj_name_exists(
                db, new_name, exclude_user_id=dj_id
            ):
                return DjResult(False, f'There is already a DJ called "{new_name}".')
            try:
                updated = await update_dj_fields(db, dj_id, **updates)
            except asyncpg.UniqueViolationError as exc:
                stored = updates.get("discord_name")
                taken = stored if isinstance(stored, str) else None
                return DjResult(False, _duplicate_text(exc, str(new_name), taken))
            if not updated:
                return DjResult(False, UNKNOWN_DJ)
        notify_management(self._ctx)
        fresh = await get_dj_row(db, dj_id)
        name = fresh["dj_name"] if fresh is not None else row["dj_name"]
        await sync_dj(self._ctx, dj_id)
        await self._log(admin_name, "edited", name)
        return DjResult(True, f"Saved {name}.", warnings)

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
        return DjResult(True, f"Deleted {name}.{extra}")

    # --- helpers ---

    async def _find_member(self, name: str) -> Any:
        """The member of the home server with this account name, or None.

        A failed lookup counts as not found: the DJ can still be saved (as a guest).
        """
        guild = home_guild(self._bot)
        if guild is None:
            return None
        try:
            return await find_member_by_username(guild, name)
        except Exception:
            logger.warning("Could not look up a Discord user name", exc_info=True)
            return None

    async def _log(self, admin_name: str, action: str, dj_name: str) -> None:
        service = self._ctx.log_service
        if service is None:
            return
        try:
            await service.log_dj_list_change(admin_name, action, dj_name)
        except Exception:
            logger.warning("Could not log the DJ list change", exc_info=True)
