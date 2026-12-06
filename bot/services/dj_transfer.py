"""DJ export and import: build the file, preview an uploaded one, apply the owner's choices.

``prepare`` reads an uploaded DJ export (bot/services/dj_transfer_file.py) and splits its
DJs into new ones, collisions with existing DJs and DJs identical to an existing one. It
writes nothing; the result is held in memory (PreviewStore: 30 minutes, single use, at
most 2 previews) under a random token.

``apply`` takes the token and a choice per collision ("use" overwrites, anything else
keeps the existing DJ). It writes a safety export first, then adds and edits every DJ on
its own through DjAdminService (the same validation, Notion sync and guest linking as a
manual add or edit), so one failing DJ does not stop the others. A matched DJ that
changed since the preview, and a new DJ whose name or Discord identity was taken
meanwhile, are not applied and are reported.

A collision is a match on any one of: the Discord ID, the stored Discord user name (case
ignored) or the DJ name (spacing and case ignored, as dj_name_exists). A file guest's
Discord user name also matches a member DJ when it is that server member's account name
(resolved as add_dj resolves it, which would refuse the duplicate). An overwrite never
changes a DJ's identity; only a guest overwritten by a guest gets the file's stored
Discord user name.
"""
import asyncio
import hashlib
import json
import logging
import secrets
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from bot import maintenance
from bot.backup.export import write_safety_export
from bot.db.djs import get_all_dj_rows, get_dj_match_row, get_dj_match_rows, get_logo_image
from bot.results import Change
from bot.services.dj_admin import NOT_READY
from bot.services.dj_transfer_file import (
    FileDj,
    FileRefusal,
    Rejected,
    build_export,
    parse_file,
)
from bot.services.dj_validation import clean_text
from bot.ui import texts
from bot.ui.embeds import _safe_dj_name

if TYPE_CHECKING:
    from bot.context import BotContext

logger = logging.getLogger(__name__)

PREVIEW_TTL_SECONDS = 30 * 60
MAX_PREVIEWS = 2
USE_NEW = "use"
NOTHING_TO_CHANGE = "Nothing to change."
SAFETY_REASON = "before-dj-import"

BY_ID = "Discord ID"
BY_DISCORD_NAME = "Discord user name"
BY_NAME = "DJ name"
_MATCH_ORDER = (BY_ID, BY_DISCORD_NAME, BY_NAME)


@dataclass(frozen=True)
class FieldDiff:
    label: str
    old: str | None  # None = empty
    new: str | None
    differs: bool
    info: bool = False  # shown only: Use new does not change it


@dataclass(frozen=True)
class Collision:
    ref: str
    dj: FileDj
    existing: list[dict]  # rows of get_dj_match_rows; one row = overwrite possible
    matched_on: tuple[str, ...]
    diffs: list[FieldDiff]  # against existing[0]
    can_overwrite: bool
    fingerprint: str


@dataclass(frozen=True)
class Identical:
    dj: FileDj
    existing_name: str
    existing_identity: str  # "member, Discord ID n", "guest, Discord user name x", "guest"
    file_identity: str  # "Discord ID n", "Discord user name x" or "none"


@dataclass
class Preview:
    token: str
    new: list[FileDj]
    collisions: list[Collision]
    identical: list[Identical]
    rejected: list[Rejected]


@dataclass(frozen=True)
class ImportResult:
    ok: bool
    message: str
    added: list[str] = field(default_factory=list)
    overwritten: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)  # changed since the preview
    change: Change | None = None
    # (DJ name, "identical" | "kept old" | "nothing to change"), one per skipped DJ in
    # the order of ``skipped``; pairs, so two skipped DJs with the same name keep theirs
    skip_reasons: list[tuple[str, str]] = field(default_factory=list)
    # what the DJ service reported beyond a plain save: a guest linked to a member,
    # warnings ("<DJ name>: <warning>")
    notes: list[str] = field(default_factory=list)
    # the overwritten guests that the DJ service linked to a server member
    linked: list[str] = field(default_factory=list)


class PreviewStore:
    """Previews in memory: single use, gone after the TTL, the oldest evicted beyond
    MAX_PREVIEWS."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        ttl: float = PREVIEW_TTL_SECONDS,
        limit: int = MAX_PREVIEWS,
    ) -> None:
        self._clock = clock
        self._ttl = ttl
        self._limit = limit
        self._items: OrderedDict[str, tuple[float, Preview]] = OrderedDict()

    def _purge(self) -> None:
        now = self._clock()
        for token in [t for t, (at, _) in self._items.items() if now - at > self._ttl]:
            del self._items[token]

    def put(self, preview: Preview) -> None:
        self._purge()
        while len(self._items) >= self._limit:
            self._items.popitem(last=False)
        self._items[preview.token] = (self._clock(), preview)

    def peek(self, token: str) -> Preview | None:
        self._purge()
        item = self._items.get(token)
        return item[1] if item is not None else None

    def pop(self, token: str) -> Preview | None:
        self._purge()
        item = self._items.pop(token, None)
        return item[1] if item is not None else None


# --- matching ---


def _norm_name(name: str | None) -> str:
    return clean_text(name or "").lower()


def _matches(
    dj: FileDj, rows: Sequence[dict], member_id: int | None = None
) -> tuple[list[dict], tuple[str, ...]]:
    """The existing rows this file DJ collides with, and on what. ``member_id``: the
    server member a file guest's Discord user name belongs to (see _member_id)."""
    found: list[dict] = []
    reasons: set[str] = set()
    name = _norm_name(dj.name)
    for row in rows:
        why: list[str] = []
        if dj.discord_id is not None and int(row["discord_user_id"]) == dj.discord_id:
            why.append(BY_ID)
        stored = row.get("discord_name")
        if dj.discord_name is not None and (
            (stored and stored.lower() == dj.discord_name.lower())
            or (member_id is not None and int(row["discord_user_id"]) == member_id)
        ):
            why.append(BY_DISCORD_NAME)
        if _norm_name(row["dj_name"]) == name:
            why.append(BY_NAME)
        if why:
            found.append(row)
            reasons.update(why)
    return found, tuple(r for r in _MATCH_ORDER if r in reasons)


def _md5(data: bytes | None) -> str | None:
    return hashlib.md5(data).hexdigest() if data else None


def _shown(value: object) -> str | None:
    return None if value is None or value == "" else str(value)


def _identity(dj_id: int | None, discord_name: str | None) -> str:
    if dj_id is not None and dj_id > 0:
        return f"Discord ID {dj_id}"
    return f"guest @{discord_name}" if discord_name else "guest"


def _bot_identity(row: Mapping[str, Any]) -> str:
    """How an existing DJ is known, for the "Already identical" list."""
    dj_id = int(row["discord_user_id"])
    if dj_id > 0:
        return f"member, Discord ID {dj_id}"
    stored = row.get("discord_name")
    return f"guest, Discord user name {stored}" if stored else "guest"


def _file_identity(dj: FileDj) -> str:
    if dj.discord_id is not None:
        return f"Discord ID {dj.discord_id}"
    return f"Discord user name {dj.discord_name}" if dj.discord_name else "none"


def _both_guests(dj: FileDj, row: dict) -> bool:
    return int(row["discord_user_id"]) < 0 and dj.discord_id is None


def _diffs(dj: FileDj, row: dict) -> list[FieldDiff]:
    out: list[FieldDiff] = []
    for label, old, new in (
        ("DJ name", row["dj_name"], dj.name),
        ("VRChat name", row.get("vrchat_name"), dj.vrchat),
        ("Stream link", row.get("stream_url_primary"), dj.link),
        ("Backup link", row.get("stream_url_backup"), dj.alt_link),
    ):
        old_shown, new_shown = _shown(old), _shown(new)
        out.append(FieldDiff(label, old_shown, new_shown, old_shown != new_shown))
    old_hash = row.get("logo_hash")
    out.append(FieldDiff(
        "Logo", "logo" if old_hash else None, "logo" if dj.logo else None,
        old_hash != _md5(dj.logo),
    ))
    stored = row.get("discord_name")
    old_identity = _identity(int(row["discord_user_id"]), stored.lower() if stored else None)
    new_identity = _identity(dj.discord_id, dj.discord_name)
    out.append(FieldDiff(
        "Discord identity", old_identity, new_identity, old_identity != new_identity,
        info=not _both_guests(dj, row),
    ))
    return out


def _fingerprint(rows: Sequence[dict]) -> str:
    """What the preview saw of the matched DJs; a changed DJ gives another value."""
    data = [
        [
            int(r["discord_user_id"]), r["dj_name"], r.get("vrchat_name"),
            r.get("stream_url_primary"), r.get("stream_url_backup"), r.get("discord_name"),
            r.get("logo_hash"),
        ]
        for r in rows
    ]
    return hashlib.sha256(json.dumps(data).encode("utf-8")).hexdigest()


def _warnings(name: str, result: Any) -> list[str]:
    return [f"{name}: {w}" for w in getattr(result, "warnings", ())]


class DjTransferService:
    def __init__(self, ctx: "BotContext", dj_admin: Any, store: PreviewStore | None = None) -> None:
        self._ctx = ctx
        self._djs = dj_admin
        self.store = store if store is not None else PreviewStore()

    async def _member_id(self, dj: FileDj, rows: Sequence[dict]) -> int | None:
        """The member a file guest's Discord user name belongs to, when a member DJ could
        be that member (add_dj would add the guest as that member and refuse a member
        who is already a DJ). No lookup without a member DJ."""
        if dj.discord_id is not None or dj.discord_name is None:
            return None
        if not any(int(r["discord_user_id"]) > 0 for r in rows):
            return None
        return await self._djs.member_id(dj.discord_name)

    # --- export ---

    async def export(self, ids: Sequence[int] | None) -> bytes:
        """The export file of the chosen DJs (None = every DJ). ValueError without any."""
        db = self._ctx.db
        if db is None:
            raise ValueError(NOT_READY)
        rows = await get_all_dj_rows(db)
        if ids is not None:
            wanted = set(ids)
            rows = [r for r in rows if int(r["discord_user_id"]) in wanted]
        if not rows:
            raise ValueError("No DJ was chosen.")
        logos: dict[int, bytes | None] = {}
        for row in rows:
            if row.get("has_logo"):
                dj_id = int(row["discord_user_id"])
                logos[dj_id] = await get_logo_image(db, dj_id)
        return await asyncio.to_thread(build_export, rows, logos)

    # --- preview ---

    async def prepare(self, data: bytes) -> Preview:
        """Check an uploaded file and hold its preview. Raises FileRefusal; writes nothing."""
        db = self._ctx.db
        if db is None:
            raise FileRefusal(NOT_READY)
        parsed = await parse_file(data)
        rows = await get_dj_match_rows(db)
        new: list[FileDj] = []
        collisions: list[Collision] = []
        identical: list[Identical] = []
        for dj in parsed.djs:
            existing, matched_on = _matches(dj, rows, await self._member_id(dj, rows))
            if not existing:
                new.append(dj)
                continue
            diffs = _diffs(dj, existing[0])
            single = len(existing) == 1
            if single and not any(d.differs and not d.info for d in diffs):
                identical.append(Identical(
                    dj, existing[0]["dj_name"], _bot_identity(existing[0]), _file_identity(dj)
                ))
                continue
            collisions.append(Collision(
                ref=dj.ref, dj=dj, existing=existing, matched_on=matched_on, diffs=diffs,
                can_overwrite=single, fingerprint=_fingerprint(existing),
            ))
        preview = Preview(
            token=secrets.token_urlsafe(16), new=new, collisions=collisions,
            identical=identical, rejected=parsed.rejected,
        )
        self.store.put(preview)
        return preview

    # --- apply ---

    async def apply(
        self, token: str, choices: Mapping[str, str], *, admin_name: str
    ) -> ImportResult:
        """Apply a preview once. ``choices``: collision ref -> "use"; anything else keeps."""
        if self._ctx.db is None:
            return ImportResult(False, NOT_READY)
        if self._ctx.maintenance:
            return ImportResult(False, self._ctx.maintenance)
        claim = maintenance.try_claim("dj import")
        if claim is None:
            return ImportResult(False, texts.OPERATION_BUSY)
        with claim:
            preview = self.store.pop(token)
            if preview is None:
                return ImportResult(False, texts.DJ_IMPORT_EXPIRED)
            return await self._apply(preview, choices, admin_name)

    async def _apply(
        self, preview: Preview, choices: Mapping[str, str], admin_name: str
    ) -> ImportResult:
        db = self._ctx.db
        assert db is not None
        chosen = [
            c for c in preview.collisions if c.can_overwrite and choices.get(c.ref) == USE_NEW
        ]
        chosen_refs = {c.ref for c in chosen}
        skip_reasons = [
            (c.dj.name, "kept old") for c in preview.collisions if c.ref not in chosen_refs
        ]
        skip_reasons += [(i.dj.name, "identical") for i in preview.identical]
        skipped = [name for name, _ in skip_reasons]
        if not preview.new and not chosen:
            return ImportResult(
                True, texts.DJ_IMPORT_NOTHING, skipped=skipped, skip_reasons=skip_reasons
            )
        try:
            await write_safety_export(db, SAFETY_REASON)
        except Exception:
            logger.exception("The safety export before the DJ import failed")
            return ImportResult(False, texts.DJ_IMPORT_SAFETY_FAILED)
        try:
            current = await get_dj_match_rows(db)
        except Exception:
            logger.exception("Reading the DJs for the DJ import failed")
            return ImportResult(False, texts.DJ_IMPORT_FAILED)

        added: list[str] = []
        overwritten: list[str] = []
        failed: list[tuple[str, str]] = []
        changed: list[str] = []
        notes: list[str] = []
        linked: list[str] = []
        work: list[tuple[int, FileDj | Collision]] = [(int(d.ref), d) for d in preview.new]
        work += [(int(c.ref), c) for c in chosen]
        for _, item in sorted(work, key=lambda pair: pair[0]):
            dj = item.dj if isinstance(item, Collision) else item
            extra: list[str] = []
            try:
                if isinstance(item, Collision):
                    outcome, message, extra = await self._overwrite(item, admin_name)
                else:
                    outcome, message, extra = await self._add(item, current, admin_name)
            except Exception:
                logger.exception("Importing DJ entry %s failed", dj.ref)
                outcome, message = "failed", texts.DJ_IMPORT_DJ_FAILED
            notes += extra
            if outcome == "added":
                added.append(dj.name)
            elif outcome in ("overwritten", "linked"):
                overwritten.append(dj.name)
                if outcome == "linked":
                    linked.append(dj.name)
            elif outcome == "skipped":
                skipped.append(dj.name)
                skip_reasons.append((dj.name, "nothing to change"))
            elif outcome == "changed":
                changed.append(dj.name)
            else:
                failed.append((dj.name, message))

        counts = (len(added), len(overwritten), len(skipped), len(failed), len(changed))
        await self._log(admin_name, *counts)
        change = None
        if added or overwritten:
            change = Change(
                f"imported DJs from a file: {len(added)} added, {len(overwritten)} "
                f"overwritten, {len(skipped)} skipped",
                count=len(added) + len(overwritten),
            )
        return ImportResult(
            True, texts.dj_import_done(*counts), added=added, overwritten=overwritten,
            skipped=skipped, failed=failed, changed=changed, change=change,
            skip_reasons=skip_reasons, notes=notes, linked=linked,
        )

    async def _add(
        self, dj: FileDj, current: Sequence[dict], admin_name: str
    ) -> tuple[str, str, list[str]]:
        existing, _ = _matches(dj, current, await self._member_id(dj, current))
        if existing:
            return "changed", "", []
        result = await self._djs.add_dj(
            admin_name=admin_name,
            name=dj.name,
            link=dj.link,
            alt_link=dj.alt_link,
            vrchat=dj.vrchat,
            discord_id=dj.discord_id,
            logo=dj.logo,
            discord_name=dj.discord_name,
            notify=False,
        )
        if not result.ok:
            return "failed", result.message, []
        return "added", result.message, _warnings(dj.name, result)

    async def _overwrite(
        self, collision: Collision, admin_name: str
    ) -> tuple[str, str, list[str]]:
        db = self._ctx.db
        assert db is not None
        dj_id = int(collision.existing[0]["discord_user_id"])
        row = await get_dj_match_row(db, dj_id)
        if row is None or _fingerprint([row]) != collision.fingerprint:
            return "changed", "", []
        dj = collision.dj
        fields: dict[str, str | None] = {
            "name": dj.name,
            "link": dj.link,
            "alt_link": dj.alt_link or "",
            "vrchat": dj.vrchat or "",
        }
        if _both_guests(dj, row):
            fields["discord_name"] = dj.discord_name or ""
        logo = dj.logo if dj.logo and _md5(dj.logo) != row.get("logo_hash") else None
        clear_logo = dj.logo is None and bool(row.get("has_logo"))
        result = await self._djs.edit_dj(
            admin_name=admin_name, dj_id=dj_id, fields=fields, logo=logo,
            clear_logo=clear_logo, notify=False,
        )
        if result.ok:
            if getattr(result, "linked", False):
                return "linked", result.message, [result.message, *_warnings(dj.name, result)]
            return "overwritten", result.message, _warnings(dj.name, result)
        if result.message == NOTHING_TO_CHANGE:
            return "skipped", result.message, []
        return "failed", result.message, []

    async def _log(
        self, admin_name: str, added: int, overwritten: int, skipped: int, failed: int,
        changed: int,
    ) -> None:
        service = self._ctx.log_service
        if service is None:
            return
        try:
            await service.log_notice(
                texts.LOG_DJ_IMPORT_TITLE,
                texts.log_dj_import_text(
                    _safe_dj_name(admin_name), added, overwritten, skipped, failed, changed
                ),
            )
        except Exception:
            logger.warning("Could not log the DJ import", exc_info=True)
