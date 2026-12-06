"""Tests for bot.services.dj_transfer (matching, preview store, apply) with fakes."""
import hashlib
import io
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image

from bot import maintenance
from bot.services import dj_transfer as mod
from bot.services.dj_admin import DjResult
from bot.services.dj_transfer import DjTransferService, PreviewStore
from bot.services.dj_transfer_file import FileDj, FileRefusal, build_export
from bot.services.logo import process_logo
from bot.ui import texts
from tests.conftest import make_real_ctx

MEMBER = 123456789012345678
OTHER_MEMBER = 223456789012345678


def _png(color=(200, 30, 30)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(out, format="PNG")
    return process_logo(out.getvalue())


def _row(dj_id: int, name: str, **overrides) -> dict:
    """A row of get_dj_match_rows; ``logo`` (bytes) sets has_logo and logo_hash."""
    logo = overrides.pop("logo", None)
    row = {
        "discord_user_id": dj_id, "dj_name": name, "vrchat_name": None,
        "stream_url_primary": f"https://twitch.tv/{dj_id}", "stream_url_backup": None,
        "discord_name": None, "has_logo": logo is not None,
        "logo_hash": hashlib.md5(logo).hexdigest() if logo else None,
    }
    row.update(overrides)
    return row


def _file(*rows: dict, logos: dict[int, bytes] | None = None) -> bytes:
    """An export file whose DJs are these rows (the get_all_dj_rows shape)."""
    return build_export(list(rows), logos or {})


class _Db:
    """The DJ rows the fake repository functions read."""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    async def match_rows(self, pool) -> list[dict]:
        return [dict(r) for r in self.rows]

    async def match_row(self, pool, dj_id: int) -> dict | None:
        for row in self.rows:
            if row["discord_user_id"] == dj_id:
                return dict(row)
        return None


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _service(
    rows: list[dict], *, store: PreviewStore | None = None,
    members: dict[str, int] | None = None,
):
    """``members``: the server members by Discord user name (read at call time)."""
    members = members if members is not None else {}
    ctx = make_real_ctx(db=MagicMock())
    ctx.log_service = MagicMock(log_notice=AsyncMock())
    dj_admin = MagicMock()
    dj_admin.add_dj = AsyncMock(
        side_effect=lambda **kw: DjResult(True, "Added.", dj_name=kw["name"])
    )
    dj_admin.edit_dj = AsyncMock(
        return_value=DjResult(True, "Saved.", changes=(("name", "a", "b"),))
    )
    resolver = AsyncMock(side_effect=lambda name: members.get(name))
    dj_admin.member_resolver = MagicMock(return_value=resolver)
    dj_admin.resolver = resolver
    db = _Db(rows)
    service = DjTransferService(ctx, dj_admin, store)
    return service, ctx, dj_admin, db


@pytest.fixture
def patched():
    """Patch the repository and safety export; yields a function that installs a _Db."""
    started: list = []

    def install(db: _Db, safety: AsyncMock | None = None) -> AsyncMock:
        safety = safety or AsyncMock(return_value="/backups/x")
        for name, fn in (
            ("get_dj_match_rows", db.match_rows),
            ("get_dj_match_row", db.match_row),
            ("write_safety_export", safety),
        ):
            p = patch.object(mod, name, new=fn)
            p.start()
            started.append(p)
        return safety

    yield install
    for p in started:
        p.stop()


# --- matching ---


async def test_collision_on_name_ignores_case_and_spacing(patched) -> None:
    service, _, _, db = _service([_row(-1, "DJ  Testa")])
    patched(db)
    preview = await service.prepare(_file(_row(-5, "dj testa", vrchat_name="New VR")))
    assert not preview.new and len(preview.collisions) == 1
    collision = preview.collisions[0]
    assert collision.matched_on == ("DJ name",)
    assert collision.can_overwrite and collision.existing[0]["discord_user_id"] == -1


async def test_collision_on_discord_id(patched) -> None:
    service, _, _, db = _service([_row(MEMBER, "Old Name")])
    patched(db)
    preview = await service.prepare(_file(_row(MEMBER, "Renamed")))
    assert [c.matched_on for c in preview.collisions] == [("Discord ID",)]


async def test_collision_on_stored_discord_name(patched) -> None:
    service, _, _, db = _service([_row(-2, "Luna", discord_name="luna_dj")])
    patched(db)
    preview = await service.prepare(_file(_row(-9, "Other Name", discord_name="Luna_DJ")))
    assert [c.matched_on for c in preview.collisions] == [("Discord user name",)]


async def test_file_guest_with_the_name_of_a_member_dj_is_a_collision(patched) -> None:
    service, _, dj_admin, db = _service(
        [_row(MEMBER, "Luna")], members={"luna_dj": MEMBER}
    )
    patched(db)
    preview = await service.prepare(_file(_row(-9, "Luna Nova", discord_name="luna_dj")))
    assert preview.new == []
    collision = preview.collisions[0]
    assert collision.matched_on == ("Discord user name",)
    assert collision.can_overwrite and collision.existing[0]["discord_user_id"] == MEMBER
    dj_admin.resolver.assert_awaited_once_with("luna_dj")
    dj_admin.member_resolver.assert_called_once_with()


async def test_file_guest_with_the_name_of_a_member_who_is_no_dj_is_new(patched) -> None:
    service, _, _, db = _service(
        [_row(OTHER_MEMBER, "Mira")], members={"luna_dj": MEMBER}
    )
    patched(db)
    preview = await service.prepare(_file(_row(-9, "Luna", discord_name="luna_dj")))
    assert [d.name for d in preview.new] == ["Luna"] and preview.collisions == []


async def test_no_member_lookup_without_member_djs(patched) -> None:
    service, _, dj_admin, db = _service([_row(-1, "Mira")], members={"luna_dj": MEMBER})
    patched(db)
    preview = await service.prepare(_file(_row(-9, "Luna", discord_name="luna_dj")))
    assert [d.name for d in preview.new] == ["Luna"]
    dj_admin.resolver.assert_not_awaited()


async def test_file_dj_matching_two_existing_djs_cannot_be_overwritten(patched) -> None:
    rows = [_row(MEMBER, "Mira"), _row(-1, "DJ Testa")]
    service, _, _, db = _service(rows)
    patched(db)
    preview = await service.prepare(_file(_row(MEMBER, "DJ Testa")))
    collision = preview.collisions[0]
    assert collision.can_overwrite is False
    assert {r["discord_user_id"] for r in collision.existing} == {MEMBER, -1}
    assert set(collision.matched_on) == {"Discord ID", "DJ name"}
    assert not preview.identical


async def test_no_match_is_new(patched) -> None:
    service, _, _, db = _service([_row(-1, "Mira")])
    patched(db)
    preview = await service.prepare(_file(_row(-2, "Nova")))
    assert [d.name for d in preview.new] == ["Nova"]
    assert not preview.collisions and not preview.identical and preview.token


async def test_identical_single_match_is_listed_as_identical_not_as_collision(patched) -> None:
    logo = _png()
    existing = _row(MEMBER, "Mira", vrchat_name="Mira VR", logo=logo)
    service, _, _, db = _service([existing])
    patched(db)
    preview = await service.prepare(_file(existing, logos={MEMBER: logo}))
    assert not preview.collisions and not preview.new
    assert [(i.dj.name, i.existing_name) for i in preview.identical] == [("Mira", "Mira")]


async def test_diff_marks_only_differing_fields_and_shows_empty_as_none(patched) -> None:
    existing = _row(
        MEMBER, "Mira", vrchat_name="Mira VR", stream_url_backup="https://youtube.com/m",
        logo=_png(),
    )
    service, _, _, db = _service([existing])
    patched(db)
    new = {**existing, "vrchat_name": None, "stream_url_backup": ""}
    preview = await service.prepare(_file(new))
    diffs = {d.label: d for d in preview.collisions[0].diffs}
    assert [d.label for d in preview.collisions[0].diffs] == [
        "DJ name", "VRChat name", "Stream link", "Backup link", "Logo", "Discord identity",
    ]
    assert diffs["DJ name"].differs is False and diffs["DJ name"].new == "Mira"
    assert diffs["Stream link"].differs is False
    assert (diffs["VRChat name"].old, diffs["VRChat name"].new) == ("Mira VR", None)
    assert diffs["VRChat name"].differs is True
    assert (diffs["Backup link"].new, diffs["Backup link"].differs) == (None, True)
    assert (diffs["Logo"].old, diffs["Logo"].new, diffs["Logo"].differs) == ("logo", None, True)


async def test_logo_with_other_bytes_differs(patched) -> None:
    existing = _row(MEMBER, "Mira", logo=_png((1, 2, 3)))
    service, _, _, db = _service([existing])
    patched(db)
    preview = await service.prepare(_file(existing, logos={MEMBER: _png((9, 9, 9))}))
    diffs = {d.label: d for d in preview.collisions[0].diffs}
    assert (diffs["Logo"].old, diffs["Logo"].new, diffs["Logo"].differs) == (
        "logo", "logo", True,
    )


async def test_discord_identity_diff_is_informational(patched) -> None:
    # A guest in the bot and a member in the file with the same DJ name
    service, _, _, db = _service([_row(-1, "Mira", discord_name="mira_guest")])
    patched(db)
    preview = await service.prepare(_file(_row(MEMBER, "Mira", vrchat_name="VR")))
    identity = {d.label: d for d in preview.collisions[0].diffs}["Discord identity"]
    assert identity.differs is True and identity.info is True
    assert identity.old == "guest, Discord user name mira_guest"
    assert identity.new == f"member, Discord ID {MEMBER}"
    # Only the identity differs: nothing would change, so it is identical
    service2, _, _, db2 = _service([_row(-1, "Mira", discord_name="mira_guest")])
    patched(db2)
    preview2 = await service2.prepare(_file(_row(MEMBER, "Mira", stream_url_primary=(
        "https://twitch.tv/-1"))))
    assert not preview2.collisions and len(preview2.identical) == 1


async def test_guest_by_guest_identity_diff_is_not_informational(patched) -> None:
    service, _, _, db = _service([_row(-1, "Mira", discord_name="mira_old")])
    patched(db)
    preview = await service.prepare(
        _file(_row(-7, "Mira", stream_url_primary="https://twitch.tv/-1", discord_name=None))
    )
    identity = {d.label: d for d in preview.collisions[0].diffs}["Discord identity"]
    assert identity.differs is True and identity.info is False


async def test_rejected_entries_are_in_the_preview(patched) -> None:
    service, _, _, db = _service([])
    patched(db)
    preview = await service.prepare(_file(_row(-1, "Mira"), _row(-2, "mira")))
    assert len(preview.rejected) == 2 and not preview.new


async def test_prepare_refuses_a_file_that_is_not_an_export(patched) -> None:
    service, _, dj_admin, db = _service([])
    patched(db)
    with pytest.raises(FileRefusal):
        await service.prepare(b"just some text")
    dj_admin.add_dj.assert_not_called()


# --- export ---


async def test_export_all_and_chosen_ids() -> None:
    rows = [
        {**_row(MEMBER, "Mira"), "active_booking": True},
        {**_row(-1, "Nova"), "active_booking": False},
    ]
    service, _, _, _ = _service([])
    with (
        patch.object(mod, "get_all_dj_rows", new=AsyncMock(return_value=rows)),
        patch.object(mod, "get_logo_image", new=AsyncMock(return_value=None)),
    ):
        everything = await service.export(None)
        chosen = await service.export([-1])
        with pytest.raises(ValueError):
            await service.export([42])
    from bot.services.dj_transfer_file import parse_file

    assert [d.name for d in (await parse_file(everything)).djs] == ["Mira", "Nova"]
    assert [d.name for d in (await parse_file(chosen)).djs] == ["Nova"]


# --- store ---


def _preview(token: str) -> mod.Preview:
    return mod.Preview(token=token, new=[], collisions=[], identical=[], rejected=[])


def test_preview_is_single_use() -> None:
    store = PreviewStore()
    store.put(_preview("a"))
    assert store.peek("a") is not None
    assert store.pop("a") is not None
    assert store.pop("a") is None and store.peek("a") is None


def test_expired_preview_is_gone() -> None:
    clock = _Clock()
    store = PreviewStore(clock=clock)
    store.put(_preview("a"))
    clock.now += 30 * 60 - 1
    assert store.peek("a") is not None
    clock.now += 2
    assert store.peek("a") is None and store.pop("a") is None


def test_third_preview_evicts_the_oldest() -> None:
    store = PreviewStore()
    for token in ("a", "b", "c"):
        store.put(_preview(token))
    assert store.pop("a") is None
    assert store.pop("b") is not None and store.pop("c") is not None


# --- apply ---


async def _prepared(
    rows: list[dict], file_rows: list[dict], patched, logos=None, safety=None, members=None
):
    service, ctx, dj_admin, db = _service(rows, members=members)
    safety_mock = patched(db, safety)
    preview = await service.prepare(_file(*file_rows, logos=logos))
    return service, ctx, dj_admin, db, preview, safety_mock


async def test_default_is_keep_old_nothing_written(patched) -> None:
    service, _, dj_admin, _, preview, _ = await _prepared(
        [_row(MEMBER, "Mira")], [_row(MEMBER, "Mira Renamed"), _row(-4, "Nova")], patched
    )
    result = await service.apply(preview.token, {}, admin_name="The admin page")
    assert result.ok
    assert result.added == ["Nova"] and result.skipped == ["Mira Renamed"]
    assert result.overwritten == [] and result.failed == []
    dj_admin.edit_dj.assert_not_called()
    kwargs = dj_admin.add_dj.call_args.kwargs
    assert kwargs["name"] == "Nova" and kwargs["notify"] is False
    assert kwargs["admin_name"] == "The admin page"
    assert kwargs["discord_id"] is None and kwargs["discord_name"] is None


async def test_new_member_and_guest_are_added_like_the_add_path(patched) -> None:
    logo = _png()
    service, _, dj_admin, _, preview, _ = await _prepared(
        [],
        [
            _row(MEMBER, "Mira", vrchat_name="Mira VR", stream_url_backup="https://y.tv/m"),
            _row(-4, "Nova", discord_name="nova_dj"),
        ],
        patched,
        logos={MEMBER: logo},
    )
    result = await service.apply(preview.token, {}, admin_name="A")
    assert result.added == ["Mira", "Nova"]
    first, second = (c.kwargs for c in dj_admin.add_dj.call_args_list)
    assert first == {
        "admin_name": "A", "name": "Mira", "link": f"https://twitch.tv/{MEMBER}",
        "alt_link": "https://y.tv/m", "vrchat": "Mira VR", "discord_id": MEMBER,
        "logo": logo, "discord_name": None, "notify": False,
    }
    assert second["discord_id"] is None and second["discord_name"] == "nova_dj"
    assert second["logo"] is None


async def test_use_new_calls_edit_dj_with_all_profile_fields_and_clears_empty_ones(
    patched,
) -> None:
    rows = [
        _row(-1, "Mira", vrchat_name="VR", stream_url_backup="https://b.tv/x",
             discord_name="mira_old", logo=_png()),
        _row(MEMBER, "Nova", vrchat_name="Nova VR", logo=_png((1, 1, 1))),
    ]
    files = [
        _row(-8, "Mira", stream_url_primary="https://twitch.tv/new"),
        _row(MEMBER, "Nova 2", vrchat_name="Nova VR"),
    ]
    service, _, dj_admin, _, preview, _ = await _prepared(
        rows, files, patched, logos={MEMBER: _png((2, 2, 2))}
    )
    choices = {c.ref: "use" for c in preview.collisions}
    result = await service.apply(preview.token, choices, admin_name="A")
    assert result.overwritten == ["Mira", "Nova 2"]
    guest, member = (c.kwargs for c in dj_admin.edit_dj.call_args_list)
    assert guest["dj_id"] == -1 and guest["notify"] is False
    assert guest["fields"] == {
        "name": "Mira", "link": "https://twitch.tv/new", "alt_link": "", "vrchat": "",
        "discord_name": "",
    }
    assert guest["clear_logo"] is True and guest.get("logo") is None
    assert member["dj_id"] == MEMBER
    assert member["fields"] == {
        "name": "Nova 2", "link": f"https://twitch.tv/{MEMBER}", "alt_link": "",
        "vrchat": "Nova VR",
    }
    assert member["clear_logo"] is False and member["logo"] == _png((2, 2, 2))


async def test_use_new_with_the_same_logo_does_not_send_it(patched) -> None:
    logo = _png()
    service, _, dj_admin, _, preview, _ = await _prepared(
        [_row(MEMBER, "Nova", logo=logo)], [_row(MEMBER, "Nova 2")], patched,
        logos={MEMBER: logo},
    )
    await service.apply(preview.token, {preview.collisions[0].ref: "use"}, admin_name="A")
    kwargs = dj_admin.edit_dj.call_args.kwargs
    assert kwargs["logo"] is None and kwargs["clear_logo"] is False


async def test_use_new_on_locked_collision_is_kept(patched) -> None:
    service, _, dj_admin, _, preview, _ = await _prepared(
        [_row(MEMBER, "Mira"), _row(-1, "DJ Testa")], [_row(MEMBER, "DJ Testa")], patched
    )
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    dj_admin.edit_dj.assert_not_called()
    assert result.skipped == ["DJ Testa"] and result.change is None
    assert result.message == texts.DJ_IMPORT_NOTHING


async def test_changed_since_preview_is_not_applied(patched) -> None:
    service, _, dj_admin, db, preview, _ = await _prepared(
        [_row(MEMBER, "Mira")], [_row(MEMBER, "Mira 2")], patched
    )
    db.rows[0]["vrchat_name"] = "Edited meanwhile"
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    dj_admin.edit_dj.assert_not_called()
    assert result.changed == ["Mira 2"] and result.overwritten == []


async def test_overwrite_passes_the_preview_fingerprint_to_edit_dj(patched) -> None:
    service, _, dj_admin, _, preview, _ = await _prepared(
        [_row(MEMBER, "Mira")], [_row(MEMBER, "Mira 2")], patched
    )
    await service.apply(preview.token, {"1": "use"}, admin_name="A")
    kwargs = dj_admin.edit_dj.call_args.kwargs
    assert kwargs["expected_fingerprint"] == preview.collisions[0].fingerprint


async def test_edit_refused_as_changed_inside_the_lock_is_changed_since_the_preview(
    patched,
) -> None:
    service, _, dj_admin, _, preview, _ = await _prepared(
        [_row(MEMBER, "Mira")], [_row(MEMBER, "Mira 2")], patched
    )
    dj_admin.edit_dj.return_value = DjResult(False, mod.DJ_CHANGED_TEXT)
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert result.changed == ["Mira 2"]
    assert result.failed == [] and result.overwritten == []


async def test_dj_deleted_before_the_locked_write_is_changed_since_the_preview(
    patched,
) -> None:
    from bot.services.dj_admin import UNKNOWN_DJ

    service, _, dj_admin, _, preview, _ = await _prepared(
        [_row(MEMBER, "Mira")], [_row(MEMBER, "Mira 2")], patched
    )
    dj_admin.edit_dj.return_value = DjResult(False, UNKNOWN_DJ)
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert result.changed == ["Mira 2"] and result.failed == []


async def test_identity_diff_shows_the_stored_name_as_stored(patched) -> None:
    service, _, _, db = _service([_row(-1, "Mira", discord_name="Mira_Guest")])
    patched(db)
    preview = await service.prepare(_file(_row(MEMBER, "Mira", vrchat_name="VR")))
    identity = {d.label: d for d in preview.collisions[0].diffs}["Discord identity"]
    assert identity.old == "guest, Discord user name Mira_Guest"


async def test_new_dj_taken_meanwhile_is_reported(patched) -> None:
    service, _, dj_admin, db, preview, _ = await _prepared([], [_row(-3, "Nova")], patched)
    db.rows.append(_row(-1, "nova"))
    result = await service.apply(preview.token, {}, admin_name="A")
    dj_admin.add_dj.assert_not_called()
    assert result.changed == ["Nova"] and result.added == []


async def test_use_new_on_a_member_matched_by_user_name_keeps_the_identity(patched) -> None:
    service, _, dj_admin, _, preview, _ = await _prepared(
        [_row(MEMBER, "Luna")], [_row(-9, "Luna Nova", discord_name="luna_dj")], patched,
        members={"luna_dj": MEMBER},
    )
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert result.overwritten == ["Luna Nova"]
    dj_admin.add_dj.assert_not_called()
    kwargs = dj_admin.edit_dj.call_args.kwargs
    assert kwargs["dj_id"] == MEMBER and "discord_name" not in kwargs["fields"]


async def test_file_guest_whose_member_became_a_dj_meanwhile_is_reported(patched) -> None:
    members: dict[str, int] = {}
    service, _, dj_admin, db, preview, _ = await _prepared(
        [_row(OTHER_MEMBER, "Mira")], [_row(-9, "Luna", discord_name="luna_dj")], patched,
        members=members,
    )
    assert [d.name for d in preview.new] == ["Luna"]
    members["luna_dj"] = MEMBER
    db.rows.append(_row(MEMBER, "Luna Member"))
    result = await service.apply(preview.token, {}, admin_name="A")
    dj_admin.add_dj.assert_not_called()
    assert result.changed == ["Luna"] and result.added == []


async def test_one_failure_does_not_stop_the_others(patched) -> None:
    service, _, dj_admin, _, preview, _ = await _prepared(
        [], [_row(-3, "Nova"), _row(-4, "Mira"), _row(-5, "Luna")], patched
    )

    async def add(**kwargs):
        if kwargs["name"] == "Mira":
            return DjResult(False, "The stream link is broken.")
        if kwargs["name"] == "Luna":
            raise RuntimeError("database gone")
        return DjResult(True, "Added.")

    dj_admin.add_dj.side_effect = add
    result = await service.apply(preview.token, {}, admin_name="A")
    assert result.added == ["Nova"]
    assert result.failed[0] == ("Mira", "The stream link is broken.")
    assert result.failed[1][0] == "Luna" and result.failed[1][1]


async def test_rename_onto_a_third_djs_name_is_reported_as_failed(patched) -> None:
    service, _, dj_admin, _, preview, _ = await _prepared(
        [_row(MEMBER, "Mira"), _row(-1, "Luna")], [_row(MEMBER, "Luna 2")], patched
    )
    # The DJ service refuses a rename onto another DJ's name (real SQL: tests/pg)
    dj_admin.edit_dj.return_value = DjResult(False, 'There is already a DJ called "Luna 2".')
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert result.failed == [("Luna 2", 'There is already a DJ called "Luna 2".')]
    assert result.change is None


async def test_nothing_to_change_counts_as_skipped(patched) -> None:
    service, _, dj_admin, _, preview, _ = await _prepared(
        [_row(MEMBER, "Mira")], [_row(MEMBER, "Mira 2")], patched
    )
    dj_admin.edit_dj.return_value = DjResult(False, "Nothing to change.")
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert result.skipped == ["Mira 2"] and result.failed == []


async def test_safety_export_failure_stops_before_any_write(patched) -> None:
    safety = AsyncMock(side_effect=OSError("disk full"))
    service, _, dj_admin, _, preview, _ = await _prepared(
        [_row(MEMBER, "Mira")], [_row(MEMBER, "Mira 2"), _row(-3, "Nova")], patched,
        safety=safety,
    )
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert not result.ok and result.message == texts.DJ_IMPORT_SAFETY_FAILED
    dj_admin.add_dj.assert_not_called()
    dj_admin.edit_dj.assert_not_called()
    assert result.change is None
    assert maintenance.running() is None


async def test_busy_claim_is_refused(patched) -> None:
    service, _, dj_admin, _, preview, safety = await _prepared([], [_row(-3, "Nova")], patched)
    claim = maintenance.try_claim("rebuild")
    assert claim is not None
    with claim:
        result = await service.apply(preview.token, {}, admin_name="A")
    assert not result.ok and result.message == texts.OPERATION_BUSY
    dj_admin.add_dj.assert_not_called()
    safety.assert_not_called()


async def test_maintenance_is_refused(patched) -> None:
    service, ctx, dj_admin, _, preview, _ = await _prepared([], [_row(-3, "Nova")], patched)
    ctx.maintenance = "Down for a restore."
    result = await service.apply(preview.token, {}, admin_name="A")
    assert not result.ok and result.message == "Down for a restore."
    dj_admin.add_dj.assert_not_called()


async def test_expired_or_used_token_is_refused(patched) -> None:
    service, _, dj_admin, _, preview, _ = await _prepared([], [_row(-3, "Nova")], patched)
    first = await service.apply(preview.token, {}, admin_name="A")
    second = await service.apply(preview.token, {}, admin_name="A")
    assert first.ok and first.added == ["Nova"]
    assert not second.ok and second.message == texts.DJ_IMPORT_EXPIRED
    assert dj_admin.add_dj.await_count == 1
    assert maintenance.running() is None


async def test_summary_log_note_is_one_notice(patched) -> None:
    service, ctx, _, _, preview, _ = await _prepared(
        [_row(MEMBER, "Mira")], [_row(MEMBER, "Mira 2"), _row(-3, "Nova"), _row(-4, "Luna")],
        patched,
    )
    result = await service.apply(preview.token, {}, admin_name="A")
    assert result.ok
    ctx.log_service.log_notice.assert_awaited_once()
    title, what = ctx.log_service.log_notice.call_args.args
    assert title == texts.LOG_DJ_IMPORT_TITLE
    assert "2 added" in what and "0 overwritten" in what and "1 skipped" in what


async def test_result_change_counts_added_plus_overwritten(patched) -> None:
    service, _, _, _, preview, _ = await _prepared(
        [_row(MEMBER, "Mira"), _row(-1, "Luna")],
        [_row(MEMBER, "Mira 2"), _row(-1, "Luna", vrchat_name="x"), _row(-3, "Nova")],
        patched,
    )
    refs = {c.dj.name: c.ref for c in preview.collisions}
    result = await service.apply(preview.token, {refs["Mira 2"]: "use"}, admin_name="A")
    assert result.change is not None
    assert result.change.summary == "imported DJs from a file: 1 added, 1 overwritten, 1 skipped"
    assert result.change.count == 2
    assert result.message == texts.dj_import_done(1, 1, 1, 0, 0)


async def test_nothing_chosen_writes_no_safety_export(patched) -> None:
    service, ctx, dj_admin, _, preview, safety = await _prepared(
        [_row(MEMBER, "Mira")], [_row(MEMBER, "Mira 2")], patched
    )
    result = await service.apply(preview.token, {}, admin_name="A")
    assert result.ok and result.message == texts.DJ_IMPORT_NOTHING
    assert result.change is None and result.skipped == ["Mira 2"]
    safety.assert_not_called()
    ctx.log_service.log_notice.assert_not_called()


# --- page support: identity of identical DJs, skip reasons, link notes ---


async def test_identical_entry_names_both_identities(patched) -> None:
    service, _, _, db = _service([_row(-1, "Mira", discord_name="mira_guest")])
    patched(db)
    preview = await service.prepare(
        _file(_row(MEMBER, "Mira", stream_url_primary="https://twitch.tv/-1"))
    )
    entry = preview.identical[0]
    assert entry.existing_identity == "guest, Discord user name mira_guest"
    assert entry.file_identity == f"member, Discord ID {MEMBER}"


async def test_identical_entry_identities_of_a_member_and_a_bare_guest(patched) -> None:
    service, _, _, db = _service([_row(MEMBER, "Mira"), _row(-2, "Nova")])
    patched(db)
    preview = await service.prepare(_file(
        _row(MEMBER, "Mira"), _row(-9, "Nova", stream_url_primary="https://twitch.tv/-2")
    ))
    found = {i.dj.name: (i.existing_identity, i.file_identity) for i in preview.identical}
    member = f"member, Discord ID {MEMBER}"
    assert found["Mira"] == (member, member)
    assert found["Nova"] == ("guest", "guest")


@pytest.mark.parametrize(("dj_id", "name", "text"), [
    (MEMBER, None, f"member, Discord ID {MEMBER}"),
    (None, "luna_dj", "guest, Discord user name luna_dj"),
    (-3, "luna_dj", "guest, Discord user name luna_dj"),
    (-3, None, "guest"),
    (None, None, "guest"),
])
def test_identity_text_is_the_one_wording(dj_id, name, text) -> None:
    assert mod.identity_text(dj_id, name) == text


async def test_skip_reasons_name_identical_kept_old_and_nothing_to_change(patched) -> None:
    rows = [_row(MEMBER, "Mira"), _row(-2, "Nova"), _row(-3, "Luna")]
    files = [
        _row(MEMBER, "Mira"),  # identical
        _row(-2, "Nova", vrchat_name="New VR"),  # kept old by default
        _row(-3, "Luna", vrchat_name="Luna VR"),  # Use new, but the service saves nothing
        _row(-4, "Sol"),  # new
    ]
    service, _, dj_admin, _, preview, _ = await _prepared(rows, files, patched)
    dj_admin.edit_dj.return_value = DjResult(False, "Nothing to change.")
    luna = next(c.ref for c in preview.collisions if c.dj.name == "Luna")
    result = await service.apply(preview.token, {luna: "use"}, admin_name="A")
    assert sorted(result.skip_reasons) == sorted([
        ("Mira", "identical"), ("Nova", "kept old"), ("Luna", "nothing to change"),
    ])
    assert [name for name, _ in result.skip_reasons] == result.skipped


async def test_skip_reasons_of_two_skipped_djs_with_the_same_name_are_both_kept(patched) -> None:
    # An identical entry and a kept collision that share a name: each keeps its reason.
    service, _, dj_admin, db = _service([_row(MEMBER, "Mira")])
    patched(db)
    same = FileDj("1", "Mira", None, "https://twitch.tv/x", None, MEMBER, None, None)
    other = FileDj("2", "Mira", "VR", "https://twitch.tv/y", None, None, None, None)
    preview = mod.Preview(
        token="tok", new=[],
        collisions=[mod.Collision(
            ref="2", dj=other, existing=[_row(-2, "Mira")], matched_on=("DJ name",),
            diffs=[], can_overwrite=True, fingerprint="f",
        )],
        identical=[mod.Identical(same, "Mira", "member", "Discord ID")],
        rejected=[],
    )
    service.store.put(preview)
    result = await service.apply("tok", {}, admin_name="A")
    assert result.skipped == ["Mira", "Mira"]
    assert sorted(result.skip_reasons) == [("Mira", "identical"), ("Mira", "kept old")]
    dj_admin.edit_dj.assert_not_called()


async def test_a_linked_guest_overwrite_gives_a_note(patched) -> None:
    service, _, dj_admin, _, preview, _ = await _prepared(
        [_row(-1, "Mira", discord_name="mira_old")],
        [_row(-8, "Mira", discord_name="mira_new")],
        patched,
    )
    dj_admin.edit_dj.return_value = DjResult(
        True, "Saved Mira and linked the guest to @mira_new.", dj_name="Mira",
        changes=(("discord name", "mira_old", "mira_new"),), linked=True,
    )
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert result.overwritten == ["Mira"]
    assert result.notes == ["Saved Mira and linked the guest to @mira_new."]
    assert result.linked == ["Mira"]


async def test_the_link_note_follows_the_flag_not_the_message_text(patched) -> None:
    # A plain save whose message is not exactly "Saved <name>." is no link.
    service, _, dj_admin, _, preview, _ = await _prepared(
        [_row(MEMBER, "Mira")], [_row(MEMBER, "Mira 2")], patched
    )
    dj_admin.edit_dj.return_value = DjResult(
        True, "Saved Mira 2 (renamed).", dj_name="Mira 2", changes=(("name", "Mira", "Mira 2"),),
    )
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert result.overwritten == ["Mira 2"]
    assert result.notes == [] and result.linked == []


async def test_a_plain_overwrite_gives_no_note_but_warnings_are_kept(patched) -> None:
    service, _, dj_admin, _, preview, _ = await _prepared(
        [_row(MEMBER, "Mira")], [_row(MEMBER, "Mira 2")], patched
    )
    dj_admin.edit_dj.return_value = DjResult(
        True, "Saved Mira 2.", ("The link has no https.",), dj_name="Mira 2",
        changes=(("name", "Mira", "Mira 2"),),
    )
    result = await service.apply(preview.token, {"1": "use"}, admin_name="A")
    assert result.notes == ["Mira 2: The link has no https."]


# --- member lookups of a big file: cache first, few Discord queries ---


def _real_service(rows: list[dict]):
    from bot.services import dj_admin as admin_mod
    from bot.services.dj_admin import DjAdminService

    ctx = make_real_ctx(db=MagicMock())
    dj_admin = DjAdminService(ctx, MagicMock())
    return DjTransferService(ctx, dj_admin), _Db(rows), admin_mod


@pytest.mark.parametrize("chunked", [True, False])
async def test_a_500_guest_file_makes_no_discord_query_per_guest(patched, chunked) -> None:
    service, db, admin_mod = _real_service([_row(MEMBER, "Luna")])
    patched(db)
    member = MagicMock(id=MEMBER, bot=False, discriminator="0")
    member.name = "Luna_DJ"  # MagicMock(name=...) would only name the mock
    guild = MagicMock(
        members=[member], chunked=chunked, query_members=AsyncMock(return_value=[])
    )
    guests = [_row(-10 - i, f"Guest {i}", discord_name=f"guest_{i}") for i in range(499)]
    guests.append(_row(-9, "Luna New", discord_name="luna_dj"))
    with patch.object(admin_mod, "home_guild", new=MagicMock(return_value=guild)):
        preview = await service.prepare(_file(*guests))
    assert len(preview.new) == 499
    assert [c.existing[0]["discord_user_id"] for c in preview.collisions] == [MEMBER]
    assert guild.query_members.await_count == (0 if chunked else 50)
