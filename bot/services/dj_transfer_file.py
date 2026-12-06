"""The DJ export file: build it from DJ rows, and parse an uploaded one defensively.

The file is a ZIP (deflated) with two kinds of entries:

- ``djs.json`` (UTF-8, a leading BOM is accepted, at most ``MAX_DJ_JSON`` bytes):
  ``{"format": "ravebot-djs", "version": 1, "djs": [...]}``.
  Each DJ is ``{"name", "vrchat", "link", "alt_link", "discord_id", "discord_name", "logo"}``:
  ``discord_id`` is the member's Discord ID as a string (null for a guest),
  ``discord_name`` the stored Discord user name of a guest (null for a member) and
  ``logo`` the entry path of the DJ's logo (``"logos/<n>.png"``, n = position in the
  list from 1) or null.
- ``logos/<n>.png``: the logo images.

``parse_file`` never extracts anything to disk. It reads only ``djs.json`` and the logo
entries a DJ refers to, refuses a file above ``MAX_DJ_FILE`` bytes, more than
``MAX_DJS`` DJs, entries that unpack to more than ``MAX_UNPACKED`` bytes (checked on the
declared sizes and again while reading), or processed logos above ``MAX_TOTAL_LOGOS``
bytes together. Every DJ passes the same checks as a DJ added by hand; a DJ that fails
one, or appears twice in the file, is rejected with the reason and the others still
parse.
"""
import asyncio
import io
import json
import re
import struct
import zipfile
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from bot.services.dj_admin import logo_error_text, normalize_discord_name, parse_discord_id
from bot.services.dj_validation import (
    MAX_NAME_LENGTH,
    check_link,
    check_name,
    check_optional_link,
    check_vrchat,
    clean_text,
)
from bot.services.logo import MAX_LOGO_BYTES, LogoError, process_logo_async
from bot.ui import texts

FORMAT = "ravebot-djs"
VERSION = 1
MAX_DJ_FILE = 100 * 1024 * 1024
MAX_DJS = 500
MAX_UNPACKED = 256 * 1024 * 1024
# Most bytes all processed logos of one file may take together: they stay in memory with
# the preview (up to MAX_PREVIEWS of them), so a file is refused as a whole beyond this.
MAX_TOTAL_LOGOS = 200 * 1024 * 1024
# Most bytes djs.json may unpack to: 500 DJs fit well under 1 MiB, and json.loads of a
# much larger document would build a huge object graph before MAX_DJS is checked.
MAX_DJ_JSON = 4 * 1024 * 1024
# Most entries the ZIP directory may list (djs.json, one logo per DJ, some room for
# entries other tools add); checked before the directory is parsed.
MAX_ENTRIES = 2 * MAX_DJS + 64
_MAX_DIRECTORY_BYTES = MAX_ENTRIES * 512

JSON_ENTRY = "djs.json"
_LOGO_ENTRY = re.compile(r"logos/[0-9]{1,6}\.png")
_CHUNK = 64 * 1024
_EOCD = b"PK\x05\x06"
_EOCD_SIZE = 22
_ZIP64_LOCATOR = b"PK\x06\x07"
_ZIP_MAGIC = (b"PK\x03\x04", _EOCD)
_GZIP_MAGIC = b"\x1f\x8b"

BAD_ID_TEXT = "This is not a valid Discord user ID (17 to 20 digits)."
BOTH_IN_FILE_TEXT = "A DJ cannot have both a Discord user ID and a Discord user name."
BAD_LOGO_REF_TEXT = "The logo reference in the file is not valid."
MISSING_LOGO_TEXT = "The logo image is missing from the file."
NOT_A_DJ_TEXT = "This entry is not a DJ."
_DUPLICATE_TEXT = {
    "name": "The DJ name appears more than once in the file.",
    "id": "The Discord user ID appears more than once in the file.",
    "discord_name": "The Discord user name appears more than once in the file.",
}


@dataclass(frozen=True)
class FileDj:
    """A DJ from the file, validated and cleaned."""

    ref: str  # "1", "2", ... position in the file
    name: str
    vrchat: str | None
    link: str
    alt_link: str | None
    discord_id: int | None
    discord_name: str | None
    logo: bytes | None  # processed PNG bytes


@dataclass(frozen=True)
class Rejected:
    label: str  # the DJ name or "entry <ref>"
    reason: str


@dataclass(frozen=True)
class ParsedFile:
    djs: list[FileDj]
    rejected: list[Rejected]


class FileRefusal(Exception):
    """The whole file cannot be used; str(exc) is shown to the owner."""


class _Bad(Exception):
    """One DJ entry cannot be imported; the message is the reason."""


_TOO_BIG = object()  # a logo entry declared or read above MAX_LOGO_BYTES


# --- building ---


def build_export(rows: Sequence[dict], logos: Mapping[int, bytes | None]) -> bytes:
    """The export file for these DJ rows (the shape of get_all_dj_rows).

    ``logos`` maps a DJ's discord_user_id to the stored logo (PNG bytes) or None.
    """
    entries: list[dict[str, Any]] = []
    images: list[tuple[str, bytes]] = []
    for number, row in enumerate(rows, start=1):
        dj_id = int(row["discord_user_id"])
        member = dj_id > 0
        logo = logos.get(dj_id)
        logo_path = f"logos/{number}.png" if logo else None
        if logo_path is not None and logo is not None:
            images.append((logo_path, logo))
        entries.append({
            "name": row["dj_name"],
            "vrchat": row.get("vrchat_name"),
            "link": row["stream_url_primary"],
            "alt_link": row.get("stream_url_backup"),
            "discord_id": str(dj_id) if member else None,
            "discord_name": None if member else row.get("discord_name"),
            "logo": logo_path,
        })
    document = {"format": FORMAT, "version": VERSION, "djs": entries}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(JSON_ENTRY, json.dumps(document, ensure_ascii=False, indent=1).encode("utf-8"))
        for path, data in images:
            zf.writestr(path, data)
    return out.getvalue()


# --- reading the ZIP (synchronous, run in a worker thread) ---


def _check_directory(data: bytes) -> None:
    """Refuse a ZIP whose directory lists too many entries, before zipfile parses it."""
    start = max(0, len(data) - _EOCD_SIZE - 0xFFFF)
    end = len(data) - _EOCD_SIZE + len(_EOCD)
    position = data.rfind(_EOCD, start, max(start, end))
    if position < 0:
        raise FileRefusal(texts.DJ_FILE_UNREADABLE)
    total, directory_size = struct.unpack_from("<HI", data, position + 10)
    if position >= 20 and data[position - 20 : position - 16] == _ZIP64_LOCATOR:
        raise FileRefusal(texts.DJ_FILE_NOT_DJ_EXPORT)  # never written for a DJ export
    if total > MAX_ENTRIES or directory_size > _MAX_DIRECTORY_BYTES:
        raise FileRefusal(texts.DJ_FILE_NOT_DJ_EXPORT)


class _Reader:
    """Reads entries in chunks and refuses once all reads together pass MAX_UNPACKED."""

    def __init__(self, zf: zipfile.ZipFile) -> None:
        self._zf = zf
        self._left = MAX_UNPACKED

    def read(self, info: zipfile.ZipInfo, limit: int) -> bytes | None:
        """The entry, or None when it is larger than ``limit`` bytes."""
        if info.file_size > self._left:
            raise FileRefusal(texts.DJ_FILE_TOO_LARGE)
        if info.file_size > limit:
            return None
        chunks: list[bytes] = []
        total = 0
        with self._zf.open(info) as stream:
            while chunk := stream.read(_CHUNK):
                total += len(chunk)
                if total > self._left:
                    raise FileRefusal(texts.DJ_FILE_TOO_LARGE)
                if total > limit:
                    self._left -= total
                    return None
                chunks.append(chunk)
        self._left -= total
        return b"".join(chunks)


def _load(document: Any) -> list[Any]:
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        raise FileRefusal(texts.DJ_FILE_NOT_DJ_EXPORT)
    version = document.get("version")
    if isinstance(version, bool) or version != VERSION:
        shown = (
            str(version)
            if (isinstance(version, int) and not isinstance(version, bool) and abs(version) < 10**9)
            or (isinstance(version, str) and len(version) <= 20)
            else "unknown"
        )
        raise FileRefusal(texts.DJ_FILE_BAD_VERSION.format(version=shown))
    djs = document.get("djs")
    if not isinstance(djs, list):
        raise FileRefusal(texts.DJ_FILE_NOT_DJ_EXPORT)
    if len(djs) > MAX_DJS:
        raise FileRefusal(texts.DJ_FILE_TOO_MANY.format(max_djs=MAX_DJS))
    return djs


def _read(data: bytes) -> tuple[list[Any], dict[str, object]]:
    """The DJ list of djs.json and the logo entries it refers to (bytes or _TOO_BIG)."""
    if len(data) > MAX_DJ_FILE:
        raise FileRefusal(texts.DJ_FILE_TOO_LARGE)
    if data[:2] == _GZIP_MAGIC:
        raise FileRefusal(texts.DJ_FILE_IS_BACKUP)
    if data[:4] not in _ZIP_MAGIC:
        raise FileRefusal(texts.DJ_FILE_NOT_DJ_EXPORT)
    _check_directory(data)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            wanted: dict[str, list[zipfile.ZipInfo]] = defaultdict(list)
            for info in zf.infolist():
                if info.filename == JSON_ENTRY or _LOGO_ENTRY.fullmatch(info.filename):
                    wanted[info.filename].append(info)
            if any(len(infos) > 1 for infos in wanted.values()):
                raise FileRefusal(texts.DJ_FILE_NOT_DJ_EXPORT)
            if JSON_ENTRY not in wanted:
                raise FileRefusal(texts.DJ_FILE_NOT_DJ_EXPORT)
            reader = _Reader(zf)
            raw = reader.read(wanted[JSON_ENTRY][0], MAX_DJ_JSON)
            if raw is None:
                raise FileRefusal(texts.DJ_FILE_TOO_LARGE)
            try:
                document = json.loads(raw.decode("utf-8-sig"))
            except (ValueError, RecursionError):
                raise FileRefusal(texts.DJ_FILE_UNREADABLE) from None
            del raw
            djs = _load(document)
            logos: dict[str, object] = {}
            for entry in djs:
                path = entry.get("logo") if isinstance(entry, dict) else None
                if not isinstance(path, str) or path in logos or path not in wanted:
                    continue
                image = reader.read(wanted[path][0], MAX_LOGO_BYTES)
                logos[path] = _TOO_BIG if image is None else image
            return djs, logos
    except FileRefusal:
        raise
    except Exception:
        # A broken or hostile ZIP (bad CRC, truncated, encrypted, unknown compression).
        raise FileRefusal(texts.DJ_FILE_UNREADABLE) from None


# --- validating the DJs ---


def _text(entry: dict, key: str, label: str) -> str | None:
    value = entry.get(key)
    if value is None or isinstance(value, str):
        return value
    raise _Bad(f"The {label} in the file is not text.")


def _label(entry: Any, ref: str) -> str:
    name = entry.get("name") if isinstance(entry, dict) else None
    cleaned = clean_text(name) if isinstance(name, str) else ""
    if not cleaned:
        return f"entry {ref}"
    if len(cleaned) > MAX_NAME_LENGTH:
        return cleaned[:MAX_NAME_LENGTH] + "..."
    return cleaned


def _discord_id(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise _Bad(BAD_ID_TEXT)
    parsed = parse_discord_id(str(value))
    if parsed is None:
        raise _Bad(BAD_ID_TEXT)
    return parsed


def _check(entry: Any, ref: str) -> tuple[FileDj, str | None]:
    """The cleaned DJ (logo not yet read) and its logo entry path; raises _Bad."""
    if not isinstance(entry, dict):
        raise _Bad(NOT_A_DJ_TEXT)
    name, err = check_name(_text(entry, "name", "DJ name") or "")
    if err or name is None:
        raise _Bad(err or "The DJ name is required.")
    link = check_link(_text(entry, "link", "stream link") or "", "stream link")
    if link.error or link.value is None:
        raise _Bad(link.error or "The stream link is required.")
    alt = check_optional_link(_text(entry, "alt_link", "backup link"))
    if alt.error:
        raise _Bad(alt.error)
    vrchat, err = check_vrchat(_text(entry, "vrchat", "VRChat name"))
    if err:
        raise _Bad(err)
    discord_id = _discord_id(entry.get("discord_id"))
    try:
        discord_name = normalize_discord_name(_text(entry, "discord_name", "Discord user name"))
    except ValueError as exc:
        raise _Bad(str(exc)) from None
    if discord_id is not None and discord_name is not None:
        raise _Bad(BOTH_IN_FILE_TEXT)
    logo_path = entry.get("logo")
    if logo_path is not None and (
        not isinstance(logo_path, str) or not _LOGO_ENTRY.fullmatch(logo_path)
    ):
        raise _Bad(BAD_LOGO_REF_TEXT)
    dj = FileDj(
        ref=ref, name=name, vrchat=vrchat, link=link.value, alt_link=alt.value,
        discord_id=discord_id, discord_name=discord_name, logo=None,
    )
    return dj, logo_path


def _duplicates(checked: dict[int, tuple[FileDj, str | None]]) -> dict[int, str]:
    """Index -> reason for every DJ that shares a name, ID or user name with another."""
    seen: dict[tuple[str, object], list[int]] = defaultdict(list)
    for index, (dj, _path) in checked.items():
        seen[("name", dj.name.lower())].append(index)
        if dj.discord_id is not None:
            seen[("id", dj.discord_id)].append(index)
        if dj.discord_name is not None:
            seen[("discord_name", dj.discord_name)].append(index)
    reasons: dict[int, str] = {}
    for (kind, _value), indexes in seen.items():
        if len(indexes) > 1:
            for index in indexes:
                reasons.setdefault(index, _DUPLICATE_TEXT[kind])
    return reasons


async def _logo(path: str, logos: Mapping[str, object]) -> bytes:
    image = logos.get(path)
    if image is None:
        raise _Bad(MISSING_LOGO_TEXT)
    if image is _TOO_BIG or not isinstance(image, bytes):
        raise _Bad(logo_error_text(LogoError("too_big")))
    try:
        return await process_logo_async(image)
    except LogoError as exc:
        raise _Bad(logo_error_text(exc)) from None


async def parse_file(data: bytes) -> ParsedFile:
    """Read and validate an uploaded DJ export. Raises FileRefusal for the whole file."""
    entries, logos = await asyncio.to_thread(_read, data)
    rejected: dict[int, Rejected] = {}
    checked: dict[int, tuple[FileDj, str | None]] = {}
    for index, entry in enumerate(entries):
        ref = str(index + 1)
        try:
            checked[index] = _check(entry, ref)
        except _Bad as exc:
            rejected[index] = Rejected(_label(entry, ref), str(exc))
    for index, reason in _duplicates(checked).items():
        del checked[index]
        rejected[index] = Rejected(_label(entries[index], str(index + 1)), reason)
    djs: list[FileDj] = []
    logo_bytes = 0
    for index, (dj, path) in checked.items():
        if path is None:
            djs.append(dj)
            continue
        try:
            image = await _logo(path, logos)
        except _Bad as exc:
            rejected[index] = Rejected(_label(entries[index], dj.ref), str(exc))
            continue
        logo_bytes += len(image)
        if logo_bytes > MAX_TOTAL_LOGOS:
            raise FileRefusal(texts.DJ_FILE_LOGOS_TOO_LARGE)
        djs.append(FileDj(
            ref=dj.ref, name=dj.name, vrchat=dj.vrchat, link=dj.link, alt_link=dj.alt_link,
            discord_id=dj.discord_id, discord_name=dj.discord_name, logo=image,
        ))
    return ParsedFile(djs=djs, rejected=[rejected[i] for i in sorted(rejected)])
