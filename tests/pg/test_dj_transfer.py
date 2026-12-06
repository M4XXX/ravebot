"""Real-SQL checks of the DJ transfer service with the real DjAdminService."""
import datetime
import io
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image

from bot.db import djs
from bot.db.bookings import acquire_slot_lock
from bot.db.events import EventDraft, insert_event
from bot.services import dj_admin as admin_mod
from bot.services import dj_transfer as mod
from bot.services.dj_admin import DjAdminService
from bot.services.dj_transfer import DjTransferService
from bot.services.logo import process_logo
from bot.timezone import local_today
from tests.conftest import make_real_ctx

MIRA = 333333333333333333


def _png(color=(10, 200, 10)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(out, format="PNG")
    return process_logo(out.getvalue())


async def _dj(pool, user_id: int, name: str, **extra) -> None:
    values = {
        "vrchat_name": None, "logo_url": None, "stream_url_primary": "https://twitch.tv/x",
        "stream_url_backup": None, "active_booking": user_id > 0,
    }
    values.update(extra)
    await djs.insert_dj(pool, discord_user_id=user_id, dj_name=name, **values)


def _service(pool) -> DjTransferService:
    ctx = make_real_ctx(db=pool)
    ctx.notion_client = None
    ctx.log_service = MagicMock(log_dj_list_change=AsyncMock(), log_notice=AsyncMock())
    ctx.management_lineup_service = MagicMock()
    # No home server: a guest's Discord user name is kept (the lookup counts as failed)
    dj_admin = DjAdminService(ctx, MagicMock(get_guild=MagicMock(return_value=None)))
    return DjTransferService(ctx, dj_admin)


@pytest.fixture(autouse=True)
def _no_side_effects():
    with (
        patch.object(admin_mod, "sync_dj", new=AsyncMock(return_value=True)),
        patch.object(admin_mod, "home_guild", new=MagicMock(return_value=None)),
        patch.object(mod, "write_safety_export", new=AsyncMock(return_value="/b/x")),
    ):
        yield


async def test_overwrite_keeps_id_and_future_bookings(pool) -> None:
    await _dj(pool, MIRA, "Mira", logo_image=_png())
    await insert_event(
        pool,
        EventDraft(
            event_id="E1", date=local_today() + datetime.timedelta(days=3),
            start=datetime.time(20, 0), slot_minutes=60, slot_count=4,
        ),
        uid="e1",
    )
    assert await acquire_slot_lock(pool, "e1", 2, MIRA)
    before = [dict(r) for r in await pool.fetch("SELECT * FROM slot_locks ORDER BY slot_index")]
    service = _service(pool)
    data = await service.export(None)
    await pool.execute(
        "UPDATE djs SET dj_name = 'Mira Old', logo_image = $2 WHERE discord_user_id = $1",
        MIRA, _png((1, 2, 3)),
    )
    preview = await service.prepare(data)
    assert len(preview.collisions) == 1
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert result.overwritten == ["Mira"], result
    row = await pool.fetchrow(
        "SELECT dj_name, logo_image FROM djs WHERE discord_user_id = $1", MIRA
    )
    assert row["dj_name"] == "Mira" and row["logo_image"] == _png()
    after = [dict(r) for r in await pool.fetch("SELECT * FROM slot_locks ORDER BY slot_index")]
    assert after == before


async def test_empty_values_override(pool) -> None:
    await _dj(pool, MIRA, "Mira")
    service = _service(pool)
    data = await service.export(None)
    await pool.execute(
        "UPDATE djs SET stream_url_backup = 'https://youtube.com/m', vrchat_name = 'Mira VR',"
        " logo_image = $2 WHERE discord_user_id = $1",
        MIRA, _png(),
    )
    preview = await service.prepare(data)
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert result.overwritten == ["Mira"], result
    row = await pool.fetchrow(
        "SELECT stream_url_backup, vrchat_name, logo_image FROM djs WHERE discord_user_id = $1",
        MIRA,
    )
    assert row["stream_url_backup"] is None and row["vrchat_name"] is None
    assert row["logo_image"] is None


async def test_round_trip_all_identical(pool) -> None:
    await _dj(pool, MIRA, "Mira", vrchat_name="Mira VR", logo_image=_png())
    await _dj(pool, -1, "Nova", stream_url_backup="https://youtube.com/n", discord_name="nova_dj")
    await _dj(pool, -2, "Luna")
    service = _service(pool)
    data = await service.export(None)
    preview = await service.prepare(data)
    assert not preview.new and not preview.collisions and not preview.rejected
    assert sorted(i.dj.name for i in preview.identical) == ["Luna", "Mira", "Nova"]
    result = await service.apply(preview.token, {}, admin_name="A")
    assert result.added == [] and result.overwritten == [] and result.change is None
    assert await pool.fetchval("SELECT count(*) FROM djs") == 3


async def test_round_trip_into_empty_database_adds_all_with_logos(pool) -> None:
    await _dj(pool, MIRA, "Mira", logo_image=_png())
    await _dj(pool, -1, "Nova", discord_name="nova_dj", logo_image=_png((5, 5, 5)))
    await _dj(pool, -2, "Luna")
    service = _service(pool)
    data = await service.export(None)
    original = {
        r["dj_name"]: dict(r)
        for r in await pool.fetch("SELECT dj_name, logo_image, discord_name FROM djs")
    }
    await pool.execute("DELETE FROM djs")
    preview = await service.prepare(data)
    assert sorted(d.name for d in preview.new) == ["Luna", "Mira", "Nova"]
    result = await service.apply(preview.token, {}, admin_name="A")
    assert sorted(result.added) == ["Luna", "Mira", "Nova"], result
    assert result.change is not None and result.change.count == 3
    rows = {
        r["dj_name"]: dict(r)
        for r in await pool.fetch(
            "SELECT discord_user_id, dj_name, logo_image, discord_name FROM djs"
        )
    }
    assert rows["Mira"]["discord_user_id"] == MIRA
    assert rows["Nova"]["discord_user_id"] < 0 and rows["Nova"]["discord_name"] == "nova_dj"
    for name in ("Mira", "Nova", "Luna"):
        assert rows[name]["logo_image"] == original[name]["logo_image"]


async def test_guest_by_guest_overwrite_changes_stored_discord_name(pool) -> None:
    await _dj(pool, -1, "Nova", discord_name="nova_new")
    service = _service(pool)
    data = await service.export(None)
    await pool.execute("UPDATE djs SET discord_name = 'nova_old' WHERE discord_user_id = -1")
    preview = await service.prepare(data)
    assert len(preview.collisions) == 1
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert result.overwritten == ["Nova"], result
    assert await pool.fetchval(
        "SELECT discord_name FROM djs WHERE discord_user_id = -1"
    ) == "nova_new"


async def test_match_rows_have_the_logo_hash(pool) -> None:
    import hashlib

    logo = _png()
    await _dj(pool, MIRA, "Mira", logo_image=logo)
    await _dj(pool, -1, "Nova")
    rows = {r["dj_name"]: r for r in await djs.get_dj_match_rows(pool)}
    assert rows["Mira"]["logo_hash"] == hashlib.md5(logo).hexdigest()
    assert rows["Mira"]["has_logo"] is True
    assert rows["Nova"]["logo_hash"] is None and rows["Nova"]["has_logo"] is False
    one = await djs.get_dj_match_row(pool, MIRA)
    assert one == rows["Mira"]
    assert await djs.get_dj_match_row(pool, 42) is None


async def test_rename_onto_a_name_taken_after_the_preview_fails_and_others_go_on(pool) -> None:
    await _dj(pool, MIRA, "Mira")
    luna = await djs.next_guest_id(pool)
    await _dj(pool, luna, "Luna")
    service = _service(pool)
    data = await service.export(None)
    await pool.execute("UPDATE djs SET dj_name = 'Mira Old' WHERE discord_user_id = $1", MIRA)
    await pool.execute("UPDATE djs SET dj_name = 'Luna Old' WHERE discord_user_id = $1", luna)
    preview = await service.prepare(data)
    # Mira collides by Discord ID; Luna (a guest without a Discord user name) is new
    assert [c.dj.name for c in preview.collisions] == ["Mira"]
    assert [d.name for d in preview.new] == ["Luna"]
    await _dj(pool, await djs.next_guest_id(pool), "Mira")  # a third DJ takes the name
    choices = {preview.collisions[0].ref: "use"}
    result = await service.apply(preview.token, choices, admin_name="A")
    assert result.overwritten == []
    assert [name for name, _ in result.failed] == ["Mira"]
    assert "already a DJ called" in result.failed[0][1]
    assert result.added == ["Luna"]
    assert await pool.fetchval(
        "SELECT dj_name FROM djs WHERE discord_user_id = $1", MIRA
    ) == "Mira Old"


async def test_file_guest_with_the_name_of_a_member_dj_overwrites_that_member(pool) -> None:
    from bot.services.dj_transfer_file import build_export

    await _dj(pool, MIRA, "Mira")
    data = build_export(
        [{
            "discord_user_id": -7, "dj_name": "Mira New", "vrchat_name": "Mira VR",
            "stream_url_primary": "https://twitch.tv/mira", "stream_url_backup": None,
            "discord_name": "mira_dj",
        }],
        {},
    )
    service = _service(pool)
    with (
        patch.object(admin_mod, "home_guild", new=MagicMock(return_value=object())),
        patch.object(
            admin_mod, "find_member_by_username",
            new=AsyncMock(return_value=MagicMock(id=MIRA)),
        ),
    ):
        preview = await service.prepare(data)
        assert preview.new == []
        assert [c.matched_on for c in preview.collisions] == [("Discord user name",)]
        result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert result.overwritten == ["Mira New"] and result.failed == [], result
    rows = await pool.fetch("SELECT discord_user_id, dj_name, vrchat_name, discord_name FROM djs")
    assert [dict(r) for r in rows] == [{
        "discord_user_id": MIRA, "dj_name": "Mira New", "vrchat_name": "Mira VR",
        "discord_name": None,
    }]


async def test_update_if_checks_the_locked_row_and_writes_only_when_it_passes(pool) -> None:
    await _dj(pool, MIRA, "Mira")
    seen: list[dict] = []

    def check(row: dict) -> bool:
        seen.append(row)
        return row["vrchat_name"] is None

    assert await djs.update_dj_fields_if(pool, MIRA, check, vrchat_name="Mira VR") is True
    assert seen[0]["dj_name"] == "Mira" and "logo_hash" in seen[0]
    with pytest.raises(djs.DjChanged):
        await djs.update_dj_fields_if(pool, MIRA, check, dj_name="Other")
    assert await pool.fetchval(
        "SELECT dj_name FROM djs WHERE discord_user_id = $1", MIRA
    ) == "Mira"
    assert await djs.update_dj_fields_if(pool, 42, check, dj_name="Ghost") is False


async def test_an_edit_between_the_check_and_the_write_is_not_overwritten(pool) -> None:
    await _dj(pool, MIRA, "Mira")
    service = _service(pool)
    data = await service.export(None)
    await pool.execute("UPDATE djs SET dj_name = 'Mira Old' WHERE discord_user_id = $1", MIRA)
    preview = await service.prepare(data)
    assert len(preview.collisions) == 1
    real = djs.get_dj_match_row

    async def check_then_manual_edit(db, dj_id):  # noqa: ANN001, ANN202
        row = await real(db, dj_id)  # what _overwrite compares: still the previewed DJ
        await pool.execute(
            "UPDATE djs SET vrchat_name = 'Edited by hand' WHERE discord_user_id = $1", dj_id
        )
        return row

    with patch.object(mod, "get_dj_match_row", new=check_then_manual_edit):
        result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert result.changed == ["Mira"] and result.overwritten == [], result
    assert result.failed == []
    row = await pool.fetchrow(
        "SELECT dj_name, vrchat_name FROM djs WHERE discord_user_id = $1", MIRA
    )
    assert (row["dj_name"], row["vrchat_name"]) == ("Mira Old", "Edited by hand")
