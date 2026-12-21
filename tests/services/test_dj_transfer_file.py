"""Tests for bot.services.dj_transfer_file (the DJ export file: build and defensive parse)."""
import gzip
import io
import json
import struct
import zipfile

import pytest
from PIL import Image

from bot.services import dj_transfer_file as mod
from bot.services.dj_transfer_file import (
    FileRefusal,
    build_export,
    parse_file,
)
from bot.services.logo import process_logo
from bot.ui import texts

MEMBER_ID = 123456789012345678


def _png(color=(200, 30, 30), size=(8, 8)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format="PNG")
    return process_logo(out.getvalue())


def _member(**overrides) -> dict:
    row = {
        "discord_user_id": MEMBER_ID, "dj_name": "DJ Testa", "vrchat_name": "Testa VR",
        "stream_url_primary": "https://twitch.tv/testa",
        "stream_url_backup": "https://youtube.com/testa", "active_booking": True,
        "has_logo": True, "discord_name": "testa.member",
    }
    row.update(overrides)
    return row


def _guest(**overrides) -> dict:
    row = {
        "discord_user_id": -3, "dj_name": "Mira", "vrchat_name": None,
        "stream_url_primary": "https://twitch.tv/mira", "stream_url_backup": None,
        "active_booking": False, "has_logo": False, "discord_name": "mira_guest",
    }
    row.update(overrides)
    return row


def _dj(**overrides) -> dict:
    entry = {
        "name": "Nova", "vrchat": None, "link": "https://twitch.tv/nova",
        "alt_link": None, "discord_id": None, "discord_name": None, "logo": None,
    }
    entry.update(overrides)
    return entry


def _zip(document, files: dict[str, bytes] | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        raw = document if isinstance(document, bytes) else json.dumps(document)
        zf.writestr("djs.json", raw)
        for name, data in (files or {}).items():
            zf.writestr(name, data)
    return out.getvalue()


def _doc(djs) -> dict:
    return {"format": "ravebot-djs", "version": 1, "djs": djs}


async def _refused(data: bytes) -> str:
    with pytest.raises(FileRefusal) as exc_info:
        await parse_file(data)
    return str(exc_info.value)


# --- build and round trip ---


async def test_round_trip_keeps_every_field():
    logo = _png()
    rows = [_member(), _guest(), _guest(discord_user_id=-4, dj_name="Plain", discord_name=None)]
    data = build_export(rows, {MEMBER_ID: logo, -3: None})
    parsed = await parse_file(data)
    assert parsed.rejected == []
    member, guest, plain = parsed.djs
    assert member.ref == "1" and guest.ref == "2" and plain.ref == "3"
    assert member.name == "DJ Testa"
    assert member.vrchat == "Testa VR"
    assert member.link == "https://twitch.tv/testa"
    assert member.alt_link == "https://youtube.com/testa"
    assert member.discord_id == MEMBER_ID
    assert member.discord_name is None
    assert member.logo == logo
    assert guest.name == "Mira" and guest.vrchat is None and guest.alt_link is None
    assert guest.discord_id is None
    assert guest.discord_name == "mira_guest"
    assert guest.logo is None
    assert plain.discord_id is None and plain.discord_name is None and plain.logo is None


def test_export_file_layout():
    data = build_export([_member(), _guest()], {MEMBER_ID: _png()})
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert sorted(zf.namelist()) == ["djs.json", "logos/1.png"]
        assert all(info.compress_type == zipfile.ZIP_DEFLATED for info in zf.infolist())
        document = json.loads(zf.read("djs.json").decode("utf-8"))
    assert document["format"] == "ravebot-djs"
    assert document["version"] == 1
    member, guest = document["djs"]
    assert member["logo"] == "logos/1.png" and guest["logo"] is None
    assert member["discord_id"] == str(MEMBER_ID)
    text = json.dumps(document)
    assert "-3" not in text  # no internal guest id
    assert "active_booking" not in text and "booking" not in text
    assert set(member) == {
        "name", "vrchat", "link", "alt_link", "discord_id", "discord_name", "logo"
    }


# --- whole-file refusals ---


async def test_not_a_zip_is_refused():
    assert await _refused(b"just some text, not a file") == texts.DJ_FILE_NOT_DJ_EXPORT


async def test_gzip_backup_is_refused_with_a_pointer():
    data = gzip.compress(b'{"format": "ravebot-backup"}')
    assert data[:2] == b"\x1f\x8b"
    assert await _refused(data) == texts.DJ_FILE_IS_BACKUP


async def test_zip_without_djs_json_is_refused():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("other.json", "{}")
    assert await _refused(out.getvalue()) == texts.DJ_FILE_NOT_DJ_EXPORT


async def test_broken_zip_is_refused():
    data = _zip(_doc([_dj()]))
    assert await _refused(data[: len(data) // 2]) in (
        texts.DJ_FILE_UNREADABLE, texts.DJ_FILE_NOT_DJ_EXPORT
    )


async def test_djs_json_not_json_is_refused():
    assert await _refused(_zip(b"{not json")) == texts.DJ_FILE_UNREADABLE


async def test_wrong_format_is_refused():
    doc = _doc([_dj()])
    doc["format"] = "ravebot-backup"
    assert await _refused(_zip(doc)) == texts.DJ_FILE_NOT_DJ_EXPORT


async def test_document_not_an_object_is_refused():
    assert await _refused(_zip([_dj()])) == texts.DJ_FILE_NOT_DJ_EXPORT


async def test_version_2_is_refused():
    doc = _doc([_dj()])
    doc["version"] = 2
    assert await _refused(_zip(doc)) == texts.DJ_FILE_BAD_VERSION.format(version=2)


async def test_version_true_is_refused():
    doc = _doc([_dj()])
    doc["version"] = True
    assert await _refused(_zip(doc)) == texts.DJ_FILE_BAD_VERSION.format(version="unknown")


async def test_version_huge_list_is_not_shown():
    doc = _doc([_dj()])
    doc["version"] = list(range(10_000))
    assert await _refused(_zip(doc)) == texts.DJ_FILE_BAD_VERSION.format(version="unknown")


async def test_version_long_text_is_not_shown():
    doc = _doc([_dj()])
    doc["version"] = "v" * 500
    assert await _refused(_zip(doc)) == texts.DJ_FILE_BAD_VERSION.format(version="unknown")


async def test_djs_json_larger_than_its_limit_is_refused(monkeypatch):
    monkeypatch.setattr(mod, "MAX_DJ_JSON", 1000)
    djs = [{} for _ in range(2000)]  # tiny packed, large unpacked
    assert await _refused(_zip(_doc(djs))) == texts.DJ_FILE_TOO_LARGE


async def test_djs_json_under_its_limit_still_parses(monkeypatch):
    monkeypatch.setattr(mod, "MAX_DJ_JSON", 1000)
    parsed = await parse_file(_zip(_doc([_dj()])))
    assert [dj.name for dj in parsed.djs] == ["Nova"]


def test_djs_json_limit_fits_max_djs():
    assert mod.MAX_DJ_JSON == 4 * 1024 * 1024


async def test_djs_json_with_bom_is_accepted():
    raw = b"\xef\xbb\xbf" + json.dumps(_doc([_dj()])).encode("utf-8")
    parsed = await parse_file(_zip(raw))
    assert [dj.name for dj in parsed.djs] == ["Nova"]


async def test_control_and_direction_characters_are_removed_from_a_dj():
    dj = _dj(name="No\x00va\u202e", vrchat="V\ud800R", link="https://twitch.tv/\x00nova")
    parsed = await parse_file(_zip(_doc([dj])))
    assert [(d.name, d.vrchat, d.link) for d in parsed.djs] == [
        ("Nova", "VR", "https://twitch.tv/nova")
    ]


async def test_djs_not_a_list_is_refused():
    doc = _doc({"name": "Nova"})
    assert await _refused(_zip(doc)) == texts.DJ_FILE_NOT_DJ_EXPORT


async def test_more_than_max_djs_is_refused():
    djs = [_dj(name=f"DJ {n}") for n in range(mod.MAX_DJS + 1)]
    message = await _refused(_zip(_doc(djs)))
    assert message == texts.DJ_FILE_TOO_MANY.format(max_djs=mod.MAX_DJS)
    assert str(mod.MAX_DJS) in message


async def test_declared_large_entry_is_refused(monkeypatch):
    monkeypatch.setattr(mod, "MAX_UNPACKED", 2000)
    doc = _doc([_dj()])
    data = _zip(json.dumps(doc) + " " * 10_000)
    assert await _refused(data) == texts.DJ_FILE_TOO_LARGE


def _lie_about_size(data: bytes, name: bytes, size: int) -> bytes:
    """Rewrite the uncompressed size of one entry in the local and central headers."""
    buf = bytearray(data)
    local = buf.find(b"PK\x03\x04")
    while local != -1:
        name_len = struct.unpack_from("<H", buf, local + 26)[0]
        if bytes(buf[local + 30 : local + 30 + name_len]) == name:
            struct.pack_into("<I", buf, local + 22, size)
        local = buf.find(b"PK\x03\x04", local + 4)
    central = buf.find(b"PK\x01\x02")
    while central != -1:
        name_len = struct.unpack_from("<H", buf, central + 28)[0]
        if bytes(buf[central + 46 : central + 46 + name_len]) == name:
            struct.pack_into("<I", buf, central + 24, size)
        central = buf.find(b"PK\x01\x02", central + 4)
    return bytes(buf)


async def test_declared_small_entry_that_unpacks_huge_is_refused(monkeypatch):
    monkeypatch.setattr(mod, "MAX_UNPACKED", 2000)
    doc = _doc([_dj()])
    data = _lie_about_size(_zip(json.dumps(doc) + " " * 50_000), b"djs.json", 100)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.getinfo("djs.json").file_size == 100
    assert await _refused(data) in (texts.DJ_FILE_TOO_LARGE, texts.DJ_FILE_UNREADABLE)


async def test_declared_small_logo_that_unpacks_huge_is_refused(monkeypatch):
    monkeypatch.setattr(mod, "MAX_UNPACKED", 5000)
    doc = _doc([_dj(logo="logos/1.png")])
    data = _lie_about_size(_zip(doc, {"logos/1.png": b"\0" * 200_000}), b"logos/1.png", 100)
    assert await _refused(data) in (texts.DJ_FILE_TOO_LARGE, texts.DJ_FILE_UNREADABLE)


async def test_entries_together_beyond_max_unpacked_are_refused(monkeypatch):
    monkeypatch.setattr(mod, "MAX_UNPACKED", 3000)
    djs = [_dj(name=f"DJ {n}", logo=f"logos/{n}.png") for n in range(1, 4)]
    files = {f"logos/{n}.png": b"\0" * 1200 for n in range(1, 4)}
    assert await _refused(_zip(_doc(djs), files)) == texts.DJ_FILE_TOO_LARGE


async def test_file_larger_than_max_dj_file_is_refused(monkeypatch):
    data = _zip(_doc([_dj()]))
    monkeypatch.setattr(mod, "MAX_DJ_FILE", len(data) - 1)
    assert await _refused(data) == texts.DJ_FILE_TOO_LARGE


async def test_too_many_zip_entries_is_refused():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("djs.json", json.dumps(_doc([_dj()])))
        for n in range(mod.MAX_ENTRIES + 1):
            zf.writestr(f"junk/{n}", b"")
    assert await _refused(out.getvalue()) == texts.DJ_FILE_NOT_DJ_EXPORT


async def test_duplicate_zip_entries_are_refused():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("djs.json", json.dumps(_doc([_dj()])))
        with pytest.warns(UserWarning):
            zf.writestr("djs.json", json.dumps(_doc([_dj(name="Other")])))
    assert await _refused(out.getvalue()) == texts.DJ_FILE_NOT_DJ_EXPORT


# --- per-DJ rejections ---


async def _one_rejected(entry: dict, files: dict[str, bytes] | None = None):
    parsed = await parse_file(_zip(_doc([_dj(name="Keeper"), entry]), files))
    assert [dj.name for dj in parsed.djs] == ["Keeper"]
    assert len(parsed.rejected) == 1
    rejected = parsed.rejected[0]
    assert rejected.reason.endswith(".") and rejected.reason[0].isupper()
    return rejected


async def test_empty_name_is_rejected():
    rejected = await _one_rejected(_dj(name="   "))
    assert rejected.label == "entry 2"
    assert rejected.reason == "The DJ name is required."


async def test_missing_name_is_rejected():
    entry = _dj()
    del entry["name"]
    rejected = await _one_rejected(entry)
    assert rejected.label == "entry 2"
    assert rejected.reason == "The DJ name is required."


async def test_name_over_80_is_rejected():
    rejected = await _one_rejected(_dj(name="N" * 81))
    assert "too long" in rejected.reason


async def test_name_not_text_is_rejected():
    rejected = await _one_rejected(_dj(name=42))
    assert rejected.label == "entry 2"
    assert "DJ name" in rejected.reason


async def test_entry_not_an_object_is_rejected():
    parsed = await parse_file(_zip(_doc([_dj(name="Keeper"), "Nova"])))
    assert [dj.name for dj in parsed.djs] == ["Keeper"]
    assert parsed.rejected[0].label == "entry 2"


async def test_empty_stream_link_is_rejected():
    rejected = await _one_rejected(_dj(name="Nova", link=""))
    assert rejected.label == "Nova"
    assert rejected.reason == "The stream link is required."


async def test_over_long_link_is_rejected():
    rejected = await _one_rejected(_dj(link="https://twitch.tv/" + "x" * 600))
    assert rejected.reason == "The stream link is too long."


async def test_over_long_backup_link_is_rejected():
    rejected = await _one_rejected(_dj(alt_link="https://twitch.tv/" + "x" * 600))
    assert rejected.reason == "The backup link is too long."


async def test_over_long_vrchat_is_rejected():
    rejected = await _one_rejected(_dj(vrchat="V" * 81))
    assert "VRChat name is too long" in rejected.reason


async def test_invalid_discord_name_is_rejected():
    rejected = await _one_rejected(_dj(discord_name="Not A Name!"))
    assert "not a valid Discord user name" in rejected.reason


async def test_discord_id_with_wrong_digits_is_rejected():
    rejected = await _one_rejected(_dj(discord_id="12345"))
    assert "17 to 20 digits" in rejected.reason


async def test_discord_id_not_text_is_rejected():
    rejected = await _one_rejected(_dj(discord_id=[1, 2]))
    assert "17 to 20 digits" in rejected.reason


async def test_discord_id_as_number_is_accepted():
    parsed = await parse_file(_zip(_doc([_dj(discord_id=MEMBER_ID)])))
    assert parsed.djs[0].discord_id == MEMBER_ID


async def test_both_discord_id_and_name_is_rejected():
    rejected = await _one_rejected(_dj(discord_id=str(MEMBER_ID), discord_name="nova_dj"))
    assert "both" in rejected.reason


async def test_logo_not_an_image_is_rejected():
    rejected = await _one_rejected(
        _dj(name="Nova", logo="logos/2.png"), {"logos/2.png": b"this is no image"}
    )
    assert rejected.label == "Nova"
    assert rejected.reason == "The logo is not a usable image. Use a PNG or JPEG under 5 MB."


async def test_logo_with_huge_pixels_is_rejected():
    out = io.BytesIO()
    Image.new("1", (5000, 10)).save(out, format="PNG")
    rejected = await _one_rejected(_dj(logo="logos/2.png"), {"logos/2.png": out.getvalue()})
    assert "not a usable image" in rejected.reason


async def test_logo_missing_in_zip_is_rejected():
    rejected = await _one_rejected(_dj(name="Nova", logo="logos/2.png"))
    assert rejected.label == "Nova"
    assert "missing" in rejected.reason


async def test_logo_with_bad_path_is_rejected():
    rejected = await _one_rejected(_dj(logo="../evil.png"), {"../evil.png": _png()})
    assert "logo" in rejected.reason


async def test_cleaned_values_are_kept():
    entry = _dj(
        name="  Nova   Star ", vrchat="  Nova  VR ", link=" twitch.tv/nova ",
        alt_link="", discord_name="@Nova.DJ",
    )
    parsed = await parse_file(_zip(_doc([entry])))
    dj = parsed.djs[0]
    assert dj.name == "Nova Star"
    assert dj.vrchat == "Nova VR"
    assert dj.link == "https://twitch.tv/nova"
    assert dj.alt_link is None
    assert dj.discord_name == "nova.dj"


async def test_long_name_label_is_shortened():
    rejected = await _one_rejected(_dj(name="N" * 5000))
    assert len(rejected.label) <= 90


# --- duplicates inside the file ---


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({"name": "DJ Testa"}, {"name": "  dj   TESTA "}),
        (
            {"name": "Nova", "discord_id": str(MEMBER_ID)},
            {"name": "Mira", "discord_id": str(MEMBER_ID)},
        ),
        (
            {"name": "Nova", "discord_name": "same_name"},
            {"name": "Mira", "discord_name": "@Same_Name"},
        ),
    ],
)
async def test_duplicates_in_the_file_reject_both(first, second):
    parsed = await parse_file(_zip(_doc([_dj(name="Keeper"), _dj(**first), _dj(**second)])))
    assert [dj.name for dj in parsed.djs] == ["Keeper"]
    assert len(parsed.rejected) == 2
    for rejected in parsed.rejected:
        assert "more than once" in rejected.reason


# --- only the expected entries are read ---


async def test_only_expected_entries_are_read():
    files = {"../evil.txt": b"evil", "logos/x.png": b"not read", "logos/9.png": b"unused"}
    parsed = await parse_file(_zip(_doc([_dj()]), files))
    assert [dj.name for dj in parsed.djs] == ["Nova"]
    assert parsed.rejected == []


# --- the total size of the processed logos ---


def _logo_file(count: int) -> tuple[bytes, list[bytes]]:
    logos = [_png((10 * i, 20, 30)) for i in range(1, count + 1)]
    djs = [_dj(name=f"Nova {i}", logo=f"logos/{i}.png") for i in range(1, count + 1)]
    files = {f"logos/{i}.png": logo for i, logo in enumerate(logos, start=1)}
    return _zip(_doc(djs), files), logos


def test_total_logo_limit_is_200_mib():
    assert mod.MAX_TOTAL_LOGOS == 200 * 1024 * 1024


async def test_processed_logos_above_the_total_limit_refuse_the_file(monkeypatch):
    data, logos = _logo_file(3)
    monkeypatch.setattr(mod, "MAX_TOTAL_LOGOS", sum(len(x) for x in logos) - 1)
    assert await _refused(data) == texts.DJ_FILE_LOGOS_TOO_LARGE


async def test_processed_logos_at_the_total_limit_still_parse(monkeypatch):
    data, logos = _logo_file(3)
    monkeypatch.setattr(mod, "MAX_TOTAL_LOGOS", sum(len(x) for x in logos))
    parsed = await parse_file(data)
    assert [dj.logo for dj in parsed.djs] == logos


def test_logos_too_large_text():
    assert texts.DJ_FILE_LOGOS_TOO_LARGE == "The logos in this file are too large together."
