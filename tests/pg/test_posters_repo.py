"""Real-SQL checks of bot/db/posters.py and the poster columns of announcement_posts."""
import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import asyncpg
import pytest

from bot.backup import restore
from bot.backup.export import export_database
from bot.db import announcements as db_ann
from bot.db import posters as db_posters
from bot.sync.botdata import BOTDATA_TABLES
from bot.ui import texts
from tests.pg import URL

G = 222222222222222222
CHANNEL = 333333333333333333
ADMIN = 111111111111111111
POSTED = datetime.datetime(2026, 11, 1, 12, 0, tzinfo=datetime.UTC)


async def _make(pool, event_id: str = "e1", digest: str = "d") -> db_posters.Poster:  # noqa: ANN001
    return await db_posters.create_poster(pool, event_id, digest, 900, b"bg", b"img")


def _background(attachment_id: int = 900, **changes) -> db_posters.Background:  # noqa: ANN003
    values = {
        "attachment_id": attachment_id, "guild_id": G, "channel_id": CHANNEL,
        "message_id": 5, "posted_at": POSTED, "state": "ok", "last_used_at": None,
    }
    return db_posters.Background(**{**values, **changes})


# --- posters ---------------------------------------------------------------------------------


async def test_versions_count_per_event(pool) -> None:  # noqa: ANN001
    first = await _make(pool, "e1", "a")
    second = await _make(pool, "e1", "b")
    other = await _make(pool, "e2")
    assert (first.version, second.version, other.version) == (1, 2, 1)
    assert (first.event_id, first.digest, first.background_id) == ("e1", "a", 900)
    assert first.review_channel_id is None and first.review_message_id is None
    assert first.review_closed is False and first.votes == {}
    assert first.created_at.tzinfo is not None
    assert await db_posters.latest_poster(pool, "e1") == second
    assert await db_posters.get_poster(pool, first.id) == first
    assert await db_posters.list_posters(pool, "e1") == [first, second]


async def test_missing_posters_are_none(pool) -> None:  # noqa: ANN001
    assert await db_posters.latest_poster(pool, "e1") is None
    assert await db_posters.get_poster(pool, 99) is None
    assert await db_posters.get_poster_by_message(pool, 99) is None
    assert await db_posters.get_image(pool, 99) is None
    assert await db_posters.get_background_copy(pool, 99) is None
    assert await db_posters.list_posters(pool, "e1") == []


async def test_a_version_is_unique_per_event(pool) -> None:  # noqa: ANN001
    await _make(pool)
    with pytest.raises(asyncpg.UniqueViolationError):
        await pool.execute(
            "INSERT INTO posters (event_id, version, digest, background_id) "
            "VALUES ('e1', 1, 'd', 900)"
        )


async def test_blobs_review_message_and_close(pool) -> None:  # noqa: ANN001
    poster = await _make(pool)
    assert await db_posters.get_image(pool, poster.id) == b"img"
    assert await db_posters.get_background_copy(pool, poster.id) == b"bg"
    await db_posters.set_review_message(pool, poster.id, CHANNEL, 777)
    found = await db_posters.get_poster_by_message(pool, 777)
    assert found is not None and found.id == poster.id
    assert (found.review_channel_id, found.review_message_id) == (CHANNEL, 777)
    await db_posters.close_review(pool, poster.id)
    assert (await db_posters.get_poster(pool, poster.id)).review_closed is True
    await db_posters.reopen_review(pool, poster.id)
    assert (await db_posters.get_poster(pool, poster.id)).review_closed is False


async def test_clear_review_message_keeps_a_newer_one(pool) -> None:  # noqa: ANN001
    poster = await _make(pool)
    await db_posters.set_review_message(pool, poster.id, CHANNEL, 778)
    await db_posters.clear_review_message(pool, poster.id, 777)  # an older message
    assert (await db_posters.get_poster(pool, poster.id)).review_message_id == 778
    await db_posters.clear_review_message(pool, poster.id, 778)
    found = await db_posters.get_poster(pool, poster.id)
    assert found.review_message_id is None and found.review_channel_id is None


async def test_clear_review_channel(pool) -> None:  # noqa: ANN001
    first = await _make(pool, "e1")
    other = await _make(pool, "e2")
    await db_posters.set_review_message(pool, first.id, CHANNEL, 1)
    await db_posters.set_review_message(pool, other.id, CHANNEL + 1, 2)
    await db_posters.clear_review_channel(pool, CHANNEL)
    found = await db_posters.get_poster(pool, first.id)
    assert (found.review_channel_id, found.review_message_id) == (None, None)
    kept = await db_posters.get_poster(pool, other.id)
    assert (kept.review_channel_id, kept.review_message_id) == (CHANNEL + 1, 2)


async def test_a_second_vote_overwrites_the_first(pool) -> None:  # noqa: ANN001
    poster = await _make(pool)
    other = await _make(pool, "e2")
    await db_posters.set_vote(pool, poster.id, ADMIN, "accept")
    await db_posters.set_vote(pool, poster.id, ADMIN + 1, "accept")
    await db_posters.set_vote(pool, poster.id, ADMIN, "block")
    expected = {ADMIN: "block", ADMIN + 1: "accept"}
    assert (await db_posters.get_poster(pool, poster.id)).votes == expected
    assert (await db_posters.latest_poster(pool, "e1")).votes == expected
    assert (await db_posters.get_poster(pool, other.id)).votes == {}
    assert await pool.fetchval("SELECT count(*) FROM poster_votes") == 2


async def test_unknown_votes_are_refused(pool) -> None:  # noqa: ANN001
    poster = await _make(pool)
    with pytest.raises(asyncpg.CheckViolationError):
        await db_posters.set_vote(pool, poster.id, ADMIN, "maybe")


async def test_deleting_a_poster_deletes_its_votes(pool) -> None:  # noqa: ANN001
    poster = await _make(pool)
    await db_posters.set_vote(pool, poster.id, ADMIN, "accept")
    await pool.execute("DELETE FROM posters WHERE id = $1", poster.id)
    assert await pool.fetchval("SELECT count(*) FROM poster_votes") == 0


async def test_purge_removes_the_images_and_keeps_the_rows(pool) -> None:  # noqa: ANN001
    old = await _make(pool, "e1")
    newer = await _make(pool, "e1")
    kept = await _make(pool, "e2")
    await db_posters.set_vote(pool, old.id, ADMIN, "accept")
    await db_posters.purge_images(pool, ["e1"])
    for poster in (old, newer):
        assert await db_posters.get_image(pool, poster.id) is None
        assert await db_posters.get_background_copy(pool, poster.id) is None
    assert await db_posters.get_image(pool, kept.id) == b"img"
    assert await db_posters.get_background_copy(pool, kept.id) == b"bg"
    rows = await db_posters.list_posters(pool, "e1")
    assert [p.version for p in rows] == [1, 2]
    assert rows[0].votes == {ADMIN: "accept"}
    await db_posters.purge_images(pool, [])
    assert await db_posters.get_image(pool, kept.id) == b"img"


# --- backgrounds -----------------------------------------------------------------------------


async def test_upsert_keeps_state_and_last_use(pool) -> None:  # noqa: ANN001
    await db_posters.upsert_background(pool, _background())
    await db_posters.set_background_state(pool, 900, "rejected")
    await db_posters.mark_background_used(pool, 900)
    (before,) = await db_posters.list_backgrounds(pool, G)
    assert before.state == "rejected" and before.last_used_at is not None
    await db_posters.upsert_background(pool, _background(message_id=6))
    (after,) = await db_posters.list_backgrounds(pool, G)
    assert after == _background(
        message_id=6, state="rejected", last_used_at=before.last_used_at
    )


async def test_backgrounds_are_listed_per_guild(pool) -> None:  # noqa: ANN001
    later = POSTED + datetime.timedelta(days=1)
    await db_posters.upsert_background(pool, _background(900))
    await db_posters.upsert_background(pool, _background(901, posted_at=later))
    await db_posters.upsert_background(pool, _background(902, guild_id=G + 1))
    assert await db_posters.list_backgrounds(pool, G) == [
        _background(901, posted_at=later), _background(900),
    ]


async def test_unknown_background_states_are_refused(pool) -> None:  # noqa: ANN001
    await db_posters.upsert_background(pool, _background())
    with pytest.raises(asyncpg.CheckViolationError):
        await db_posters.set_background_state(pool, 900, "gone")


# --- template and assets ---------------------------------------------------------------------


async def test_template_is_stored_per_guild(pool) -> None:  # noqa: ANN001
    assert await db_posters.get_template(pool, G) is None
    await db_posters.save_template(pool, G, '{"a": 1}')
    await db_posters.save_template(pool, G, '{"a": 2}')
    assert await db_posters.get_template(pool, G) == '{"a": 2}'
    assert await db_posters.get_template(pool, G + 1) is None


@pytest.mark.parametrize("kind", ["club_logo", "qr"])
async def test_a_logo_or_qr_code_replaces_the_old_one(pool, kind: str) -> None:  # noqa: ANN001
    first = await db_posters.put_asset(pool, G, kind, "a.png", b"a")
    second = await db_posters.put_asset(pool, G, kind, "b.png", b"b")
    await db_posters.put_asset(pool, G + 1, kind, "c.png", b"c")
    assert first == second
    assert await db_posters.load_assets(pool, G) == [
        db_posters.Asset(first, G, kind, "b.png", b"b")
    ]


async def test_fonts_accumulate_and_delete_is_limited_to_the_guild(pool) -> None:  # noqa: ANN001
    one = await db_posters.put_asset(pool, G, "font", "one.ttf", b"1")
    two = await db_posters.put_asset(pool, G, "font", "one.ttf", b"2")
    assert one != two
    assert [a.id for a in await db_posters.list_assets(pool, G)] == [one, two]
    await db_posters.delete_asset(pool, G + 1, one)
    assert len(await db_posters.list_assets(pool, G)) == 2
    await db_posters.delete_asset(pool, G, one)
    assert [a.id for a in await db_posters.list_assets(pool, G)] == [two]


async def test_listing_assets_leaves_out_the_data(pool) -> None:  # noqa: ANN001
    logo = await db_posters.put_asset(pool, G, "club_logo", "logo.png", b"logo")
    font = await db_posters.put_asset(pool, G, "font", "one.ttf", b"font")
    await db_posters.put_asset(pool, G + 1, "font", "other.ttf", b"other")
    listed = await db_posters.list_assets(pool, G)
    assert listed == [
        db_posters.AssetInfo(logo, G, "club_logo", "logo.png"),
        db_posters.AssetInfo(font, G, "font", "one.ttf"),
    ]
    assert not any(hasattr(a, "data") for a in listed)
    assert await db_posters.load_assets(pool, G) == [
        db_posters.Asset(logo, G, "club_logo", "logo.png", b"logo"),
        db_posters.Asset(font, G, "font", "one.ttf", b"font"),
    ]
    assert await db_posters.load_assets(pool, G + 2) == []


async def test_image_asset_is_only_a_logo_or_qr_of_the_guild(pool) -> None:  # noqa: ANN001
    logo = await db_posters.put_asset(pool, G, "club_logo", "logo.png", b"logo")
    qr = await db_posters.put_asset(pool, G, "qr", "qr.png", b"qr")
    font = await db_posters.put_asset(pool, G, "font", "one.ttf", b"font")
    assert await db_posters.get_image_asset(pool, G, logo) == b"logo"
    assert await db_posters.get_image_asset(pool, G, qr) == b"qr"
    assert await db_posters.get_image_asset(pool, G, font) is None
    assert await db_posters.get_image_asset(pool, G + 1, logo) is None
    assert await db_posters.get_image_asset(pool, G, 999_999) is None


async def test_image_assets_are_added_and_readable(pool) -> None:  # noqa: ANN001
    one = await db_posters.put_asset(pool, G, "image", "a.png", b"one")
    two = await db_posters.put_asset(pool, G, "image", "b.png", b"two")
    font = await db_posters.put_asset(pool, G, "font", "one.ttf", b"font")
    assert one != two
    assert await db_posters.get_image_asset(pool, G, one) == b"one"
    assert await db_posters.get_image_asset(pool, G, two) == b"two"
    assert await db_posters.get_image_asset(pool, G, font) is None


async def test_unknown_asset_kinds_are_refused(pool) -> None:  # noqa: ANN001
    with pytest.raises(asyncpg.CheckViolationError):
        await db_posters.put_asset(pool, G, "video", "a", b"a")


# --- presets ---------------------------------------------------------------------------------


async def test_presets_are_created_and_listed_by_name(pool) -> None:  # noqa: ANN001
    b = await db_posters.create_preset(pool, G, "beta", "{}")
    a = await db_posters.create_preset(pool, G, "Alpha", '{"a": 1}')
    await db_posters.create_preset(pool, G + 1, "Other", "{}")
    assert isinstance(a, int) and a != b
    assert await db_posters.list_presets(pool, G) == [
        db_posters.PosterPreset(a, G, "Alpha", '{"a": 1}'),
        db_posters.PosterPreset(b, G, "beta", "{}"),
    ]


async def test_preset_names_are_unique_per_guild_ignoring_case(pool) -> None:  # noqa: ANN001
    await db_posters.create_preset(pool, G, "Mine", "{}")
    with pytest.raises(asyncpg.UniqueViolationError):
        await db_posters.create_preset(pool, G, "MINE", "{}")
    await db_posters.create_preset(pool, G + 1, "Mine", "{}")


async def test_presets_change_only_in_their_guild(pool) -> None:  # noqa: ANN001
    mine = await db_posters.create_preset(pool, G, "Mine", "{}")
    assert await db_posters.update_preset(pool, G + 1, mine, "{1}") is False
    assert await db_posters.delete_preset(pool, G + 1, mine) is False
    assert await db_posters.update_preset(pool, G, mine, "{1}") is True
    assert (await db_posters.list_presets(pool, G))[0].template == "{1}"
    assert await db_posters.delete_preset(pool, G, mine) is True
    assert await db_posters.delete_preset(pool, G, mine) is False
    assert await db_posters.list_presets(pool, G) == []


async def test_template_preset_round_trips(pool) -> None:  # noqa: ANN001
    assert await db_posters.get_template_preset(pool, G) == ("", "")
    await db_posters.save_template(pool, G, "{}")
    assert await db_posters.get_template_preset(pool, G) == ("", "")
    await db_posters.save_template(pool, G, "{}", "custom:4", "Mine")
    assert await db_posters.get_template_preset(pool, G) == ("custom:4", "Mine")
    await db_posters.save_template(pool, G, "{}")
    assert await db_posters.get_template_preset(pool, G) == ("", "")


# --- announcement posts ----------------------------------------------------------------------


async def test_announcement_posts_remember_the_poster(pool) -> None:  # noqa: ANN001
    plain = await db_ann.claim_post(pool, "e1", "start", None, CHANNEL)
    wanted = await db_ann.claim_post(pool, "e2", "start", None, CHANNEL, with_poster=True)
    assert (plain.with_poster, plain.poster_id) == (False, None)
    assert (wanted.with_poster, wanted.poster_id) == (True, None)
    await db_ann.set_poster(pool, wanted.id, 7)
    stored = await db_ann.get_post(pool, "e2", "start", None)
    assert (stored.with_poster, stored.poster_id) == (True, 7)
    await db_ann.set_poster(pool, wanted.id, None)
    assert (await db_ann.list_posts(pool, "e2"))[0].poster_id is None


# --- backup and mirror -----------------------------------------------------------------------


def test_poster_tables_are_not_mirrored() -> None:
    assert not [t for t in BOTDATA_TABLES if t.startswith("poster")]


async def test_posters_survive_a_backup_round_trip(  # noqa: ANN001
    pool, tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    poster = await _make(pool)
    await db_posters.set_vote(pool, poster.id, ADMIN, "accept")
    await db_posters.upsert_background(pool, _background())
    await db_posters.save_template(pool, G, "{}", "custom:7", "Mine")
    await db_posters.put_asset(pool, G, "qr", "qr.png", b"\x00\xff")
    image_id = await db_posters.put_asset(pool, G, "image", "hero", b"\x89img")
    preset_id = await db_posters.create_preset(pool, G, "Night", '{"a": 2}')
    stored = await db_posters.get_poster(pool, poster.id)
    backup = await export_database(pool)
    await pool.execute("TRUNCATE posters, poster_backgrounds, poster_templates, "
                       "poster_presets, poster_assets RESTART IDENTITY CASCADE")
    ctx = SimpleNamespace(
        db=pool, maintenance=None, sync_problem=None, notion_client=None, sync_cycle=None,
        admins=SimpleNamespace(load=AsyncMock()),
        config=SimpleNamespace(postgres_url=URL),
    )
    result = await restore.import_database(ctx, backup)
    assert result.ok and result.message == texts.IMPORT_DONE
    assert await db_posters.get_poster(pool, poster.id) == stored
    assert await db_posters.get_image(pool, poster.id) == b"img"
    assert await db_posters.list_backgrounds(pool, G) == [_background()]
    assert await db_posters.get_template(pool, G) == "{}"
    assert (await db_posters.load_assets(pool, G))[0].data == b"\x00\xff"
    assert (await _make(pool)).id == poster.id + 1  # the serial continues
    assert await db_posters.get_template_preset(pool, G) == ("custom:7", "Mine")
    presets = await db_posters.list_presets(pool, G)
    assert [(p.id, p.name, p.template) for p in presets] == [(preset_id, "Night", '{"a": 2}')]
    images = [a for a in await db_posters.load_assets(pool, G) if a.kind == "image"]
    assert [(a.id, a.name, a.data) for a in images] == [(image_id, "hero", b"\x89img")]
    assert await db_posters.create_preset(pool, G, "Later", "{}") > preset_id  # sequence restored


async def test_poster_blobs_and_votes_survive_an_import_into_empty_tables(  # noqa: ANN001
    pool, tmp_path, monkeypatch
) -> None:
    import os

    from tests.pg.conftest import TABLES

    monkeypatch.setenv("BACKUP_DIR", str(tmp_path))
    image, background = os.urandom(700_000), os.urandom(650_000)  # about the size of a JPEG
    first = await db_posters.create_poster(pool, "e1", "d1", 900, background, image)
    second = await db_posters.create_poster(pool, "e1", "d2", 900, b"bg2", b"img2")
    await db_posters.set_vote(pool, first.id, ADMIN, "accept")
    await db_posters.set_vote(pool, first.id, ADMIN + 1, "block")
    await db_posters.upsert_background(pool, _background())
    await db_posters.save_template(pool, G, '{"a": 1}')
    await db_posters.put_asset(pool, G, "font", "f.ttf", b"\x00\x01font")
    stored = [await db_posters.get_poster(pool, p.id) for p in (first, second)]
    backup = await export_database(pool)
    await pool.execute(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE")
    assert await pool.fetchval("SELECT count(*) FROM posters") == 0
    ctx = SimpleNamespace(
        db=pool, maintenance=None, sync_problem=None, notion_client=None, sync_cycle=None,
        admins=SimpleNamespace(load=AsyncMock()),
        config=SimpleNamespace(postgres_url=URL),
    )
    result = await restore.import_database(ctx, backup)
    assert result.ok and result.message == texts.IMPORT_DONE
    assert [await db_posters.get_poster(pool, p.id) for p in (first, second)] == stored
    assert stored[0].votes == {ADMIN: "accept", ADMIN + 1: "block"}
    assert await db_posters.get_image(pool, first.id) == image
    assert await db_posters.get_background_copy(pool, first.id) == background
    assert await db_posters.get_image(pool, second.id) == b"img2"
    assert [a.name for a in await db_posters.load_assets(pool, G)] == ["f.ttf"]
