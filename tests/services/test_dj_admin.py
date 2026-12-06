"""Tests for bot.services.dj_admin (repositories and Notion patched)."""
import io
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image

from bot.services import dj_admin as mod
from bot.services.dj_admin import DjAdminService, check_link, is_guest, parse_discord_id
from tests.conftest import make_real_ctx
from tests.fake_events import fake_events

ROW = {
    "discord_user_id": -1, "dj_name": "Moonbeat", "vrchat_name": None,
    "stream_url_primary": "https://twitch.tv/moon", "stream_url_backup": None,
    "active_booking": False, "has_logo": False,
}


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), (255, 0, 0)).save(out, format="PNG")
    return out.getvalue()


def _service(**ctx_attrs):
    ctx = make_real_ctx(db=MagicMock())
    ctx.notion_client = MagicMock()
    ctx.log_service = MagicMock(log_dj_list_change=AsyncMock())
    for key, value in ctx_attrs.items():
        setattr(ctx, key, value)
    return DjAdminService(ctx, MagicMock(get_user=MagicMock(return_value=None))), ctx


def _patch(**fns):
    defaults = {
        "dj_name_exists": AsyncMock(return_value=False),
        "get_dj_row": AsyncMock(return_value=None),
        "next_guest_id": AsyncMock(return_value=-1),
        "insert_dj": AsyncMock(),
        "sync_dj": AsyncMock(return_value=True),
    }
    defaults.update(fns)
    return [patch.object(mod, name, new=fn) for name, fn in defaults.items()]


class _Patched:
    def __init__(self, **fns) -> None:
        self.patches = _patch(**fns)
        self.fns = {p.attribute: p.new for p in self.patches}

    def __enter__(self):
        for p in self.patches:
            p.start()
        return self.fns

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()


def test_helpers() -> None:
    assert is_guest(-3) and not is_guest(123)
    assert parse_discord_id(" 123456789012345678 ") == 123456789012345678
    assert parse_discord_id("12") is None and parse_discord_id("abc") is None
    assert check_link("twitch.tv/x", "link").value == "https://twitch.tv/x"
    assert check_link("rtmp://my.server/live", "link").value == "rtmp://my.server/live"
    assert check_link("not a link", "stream link").error is None
    assert check_link("", "link").value is None


async def test_add_guest_gets_negative_id_and_is_inactive() -> None:
    service, ctx = _service()
    with _Patched() as fns:
        result = await service.add_dj(
            admin_name="Admin", name=" Moon  beat ", link="twitch.tv/moon", logo=_png()
        )
    assert result.ok and "guest DJ Moon beat" in result.message
    kwargs = fns["insert_dj"].call_args.kwargs
    assert kwargs["discord_user_id"] == -1
    assert kwargs["active_booking"] is False
    assert kwargs["stream_url_primary"] == "https://twitch.tv/moon"
    assert kwargs["logo_image"].startswith(b"\x89PNG")
    fns["sync_dj"].assert_awaited_once_with(ctx, -1)
    ctx.log_service.log_dj_list_change.assert_awaited_once_with("Admin", "added", "Moon beat")


async def test_add_discord_dj_is_active_and_keeps_the_id() -> None:
    service, _ = _service()
    with _Patched() as fns:
        result = await service.add_dj(
            admin_name="A", name="Nova", link="https://youtube.com/n",
            discord_id=123456789012345678,
        )
    assert result.ok and "guest" not in result.message
    kwargs = fns["insert_dj"].call_args.kwargs
    assert kwargs["discord_user_id"] == 123456789012345678 and kwargs["active_booking"] is True
    fns["next_guest_id"].assert_not_awaited()


@pytest.mark.parametrize(
    "kwargs,needle",
    [
        ({"name": "  ", "link": "https://a.b"}, "name is required"),
        ({"name": "x" * 81, "link": "https://a.b"}, "too long"),
        ({"name": "A", "link": "  "}, "stream link is required"),
        ({"name": "A", "link": "https://a.b", "alt_link": "x" * 501}, "backup link"),
        ({"name": "A", "link": "https://a.b", "vrchat": "v" * 81}, "VRChat name is too long"),
        ({"name": "A", "link": "https://a.b", "logo": b"not an image"}, "logo"),
    ],
)
async def test_add_validation_errors(kwargs, needle) -> None:
    service, _ = _service()
    with _Patched() as fns:
        result = await service.add_dj(admin_name="A", **kwargs)
    assert not result.ok and needle in result.message
    fns["insert_dj"].assert_not_awaited()


async def test_add_rejects_taken_name_and_existing_discord_user() -> None:
    service, _ = _service()
    with _Patched(dj_name_exists=AsyncMock(return_value=True)) as fns:
        result = await service.add_dj(admin_name="A", name="Nova", link="https://a.b")
    assert not result.ok and 'already a DJ called "Nova"' in result.message
    fns["insert_dj"].assert_not_awaited()
    with _Patched(get_dj_row=AsyncMock(return_value=ROW)) as fns:
        result = await service.add_dj(
            admin_name="A", name="Nova", link="https://a.b", discord_id=123456789012345678
        )
    assert not result.ok and "already a DJ" in result.message


async def test_add_and_edit_work_without_notion() -> None:
    service, ctx = _service(notion_client=None)
    with _Patched(sync_dj=AsyncMock(return_value=True)) as fns:
        added = await service.add_dj(admin_name="A", name="Nova", link="https://a.b")
    assert added.ok and added.message == "Added the guest DJ Nova."
    fns["insert_dj"].assert_awaited_once()
    update = AsyncMock(return_value=True)
    with _Patched(get_dj_row=AsyncMock(return_value=ROW), update_dj_fields=update):
        edited = await service.edit_dj(admin_name="A", dj_id=-1, fields={"vrchat": "Mo"})
    assert edited.ok and edited.message == "Saved Moonbeat."


async def test_edit_changes_fields_and_syncs() -> None:
    service, ctx = _service()
    ctx.management_lineup_service = MagicMock()
    update = AsyncMock(return_value=True)
    with _Patched(get_dj_row=AsyncMock(return_value=ROW), update_dj_fields=update) as fns:
        result = await service.edit_dj(
            admin_name="A", dj_id=-1,
            fields={"name": "Moon", "link": "twitch.tv/m", "alt_link": "", "vrchat": " Mo "},
            logo=_png(),
        )
    assert result.ok
    args = update.call_args
    assert args.args[1] == -1
    kw = args.kwargs
    assert kw["dj_name"] == "Moon" and kw["stream_url_primary"] == "https://twitch.tv/m"
    assert kw["stream_url_backup"] is None and kw["vrchat_name"] == "Mo"
    assert kw["logo_image"].startswith(b"\x89PNG")
    fns["sync_dj"].assert_awaited_once()
    ctx.log_service.log_dj_list_change.assert_awaited_once()
    ctx.management_lineup_service.notify_changed.assert_called_once_with()


async def test_edit_errors() -> None:
    service, _ = _service()
    with _Patched(get_dj_row=AsyncMock(return_value=None), update_dj_fields=AsyncMock()):
        result = await service.edit_dj(admin_name="A", dj_id=5, fields={"name": "x"})
        assert result.message == mod.UNKNOWN_DJ
    with _Patched(get_dj_row=AsyncMock(return_value=ROW), update_dj_fields=AsyncMock()):
        result = await service.edit_dj(admin_name="A", dj_id=-1, fields={})
        assert result.message == "Nothing to change."
        assert not (await service.edit_dj(admin_name="A", dj_id=-1, fields={"link": ""})).ok
    with _Patched(
        get_dj_row=AsyncMock(return_value=ROW),
        dj_name_exists=AsyncMock(return_value=True),
        update_dj_fields=AsyncMock(),
    ) as fns:
        result = await service.edit_dj(admin_name="A", dj_id=-1, fields={"name": "Taken"})
    assert not result.ok and "already a DJ" in result.message
    fns["update_dj_fields"].assert_not_awaited()


def _event(page_id="p1", name="Rave"):
    from tests.notion.factories import make_event

    return make_event(event_id=name, page_id=page_id)


async def test_delete_cancels_future_bookings_deletes_and_queues_the_notion_trash() -> None:
    booking = MagicMock(cancel_slot_override=AsyncMock(return_value=(True, "")))
    service, ctx = _service(admin_booking_service=booking)
    fake_events.list_events = AsyncMock(return_value=[_event("p1", "Rave One")])
    locks = AsyncMock(return_value=[
        {"event_id": "p1", "slot_index": 1}, {"event_id": "old", "slot_index": 0},
    ])
    order: list[str] = []
    delete = AsyncMock(side_effect=lambda *a: order.append("delete"))
    known = AsyncMock(return_value=MagicMock(notion_page_id="np"))
    with patch.object(mod, "get_dj_slot_locks", new=locks), patch.object(
        mod.db_mirror, "get", new=known
    ), patch.object(mod, "delete_dj", new=delete), patch.object(
        mod, "get_dj_row", new=AsyncMock(return_value=ROW)
    ), patch.object(mod, "changed", side_effect=lambda *a, **k: order.append("changed")) as ch:
        result = await service.delete_dj(admin_name="A", dj_id=-1)
    assert result.ok and "1 upcoming booking cancelled" in result.message
    booking.cancel_slot_override.assert_awaited_once_with(
        admin_name="A", dj_id=-1, dj_name="Moonbeat", event_name="Rave One", slot_num=2
    )
    delete.assert_awaited_once_with(ctx.db, -1)
    known.assert_awaited_once_with(ctx.db, "dj", "-1")
    ch.assert_called_once_with(ctx, "dj", "-1", op="delete", notion_page_id="np")
    assert order == ["delete", "changed"]
    assert ctx.notion_client.method_calls == []


async def test_delete_works_without_notion_and_without_a_mirror_row() -> None:
    booking = MagicMock(cancel_slot_override=AsyncMock(return_value=(True, "")))
    service, ctx = _service(admin_booking_service=booking, notion_client=None)
    fake_events.list_events = AsyncMock(return_value=[])
    with patch.object(mod, "get_dj_slot_locks", new=AsyncMock(return_value=[])), \
         patch.object(mod.db_mirror, "get", new=AsyncMock(return_value=None)), \
         patch.object(mod, "delete_dj", new=AsyncMock(return_value=True)), \
         patch.object(mod, "get_dj_row", new=AsyncMock(return_value=ROW)), \
         patch.object(mod, "changed") as ch:
        result = await service.delete_dj(admin_name="A", dj_id=-1)
    assert result.ok and result.message == "Deleted Moonbeat."
    ch.assert_called_once_with(ctx, "dj", "-1", op="delete", notion_page_id=None)


async def test_delete_stops_when_a_cancel_fails() -> None:
    booking = MagicMock(cancel_slot_override=AsyncMock(return_value=(False, "Notion down")))
    service, ctx = _service(admin_booking_service=booking)
    fake_events.list_events = AsyncMock(return_value=[_event("p1", "Rave One")])
    delete = AsyncMock()
    with patch.object(
        mod, "get_dj_slot_locks", new=AsyncMock(return_value=[{"event_id": "p1", "slot_index": 0}])
    ), patch.object(mod, "delete_dj", new=delete), patch.object(
        mod, "get_dj_row", new=AsyncMock(return_value=ROW)
    ):
        result = await service.delete_dj(admin_name="A", dj_id=-1)
    assert not result.ok and "not deleted" in result.message
    delete.assert_not_awaited()


async def test_delete_unknown_dj_and_not_ready() -> None:
    service, ctx = _service(admin_booking_service=MagicMock())
    with patch.object(mod, "get_dj_row", new=AsyncMock(return_value=None)):
        assert (await service.delete_dj(admin_name="A", dj_id=9)).message == mod.UNKNOWN_DJ
    ctx.db = None
    assert (await service.delete_dj(admin_name="A", dj_id=9)).message == mod.NOT_READY


async def test_find_by_name_ignores_case_and_spacing() -> None:
    service, _ = _service()
    with patch.object(mod, "get_all_dj_rows", new=AsyncMock(return_value=[ROW])):
        assert await service.find_by_name("  moonBEAT ") == ROW
        assert await service.find_by_name("nobody") is None


async def test_delete_waits_for_a_dj_who_is_booking() -> None:
    booking = MagicMock(cancel_slot_override=AsyncMock())
    service, ctx = _service(admin_booking_service=booking)
    row = {**ROW, "discord_user_id": 123456789012345678}
    await ctx.get_user_lock(123456789012345678).acquire()
    with patch.object(mod, "get_dj_row", new=AsyncMock(return_value=row)), \
         patch.object(mod, "delete_dj", new=AsyncMock()) as delete:
        result = await service.delete_dj(admin_name="A", dj_id=123456789012345678)
    assert not result.ok and "right now" in result.message
    delete.assert_not_awaited()


async def test_delete_db_error_is_reported() -> None:
    booking = MagicMock(cancel_slot_override=AsyncMock())
    service, ctx = _service(admin_booking_service=booking)
    fake_events.list_events = AsyncMock(return_value=[])
    with patch.object(mod, "get_dj_row", new=AsyncMock(return_value=ROW)), \
         patch.object(mod, "get_dj_slot_locks", new=AsyncMock(return_value=[])), \
         patch.object(mod.db_mirror, "get", new=AsyncMock(return_value=None)), \
         patch.object(mod, "delete_dj", new=AsyncMock(side_effect=OSError("db"))), \
         patch.object(mod, "changed") as ch:
        result = await service.delete_dj(admin_name="A", dj_id=-1)
    assert not result.ok
    assert result.message == "The database could not be updated. The DJ was not deleted."
    ch.assert_not_called()
    assert ctx.notion_client.method_calls == []


async def test_admin_delete_lock_release_sends_no_menu() -> None:
    from unittest.mock import MagicMock

    from bot.context import FlowLock

    lock = FlowLock()
    lock.on_release = MagicMock()
    await lock.acquire()
    lock.release_if(lock.token, notify=False)
    lock.on_release.assert_not_called()


async def test_add_with_odd_link_saves_as_typed_and_returns_warnings() -> None:
    service, _ = _service()
    with _Patched() as fns:
        result = await service.add_dj(
            admin_name="A", name="Nova", link="my stream", alt_link="mixcloud.com/x"
        )
    assert result.ok and len(result.warnings) == 2
    assert fns["insert_dj"].call_args.kwargs["stream_url_primary"] == "https://my stream"


async def test_add_with_known_host_has_no_warnings() -> None:
    service, _ = _service()
    with _Patched():
        result = await service.add_dj(admin_name="A", name="Nova", link="twitch.tv/n")
    assert result.ok and not any("could not be checked" in w for w in result.warnings)


# --- Discord user name (normalize, add, edit) --------------------------------------------

UID = 123456789012345678


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("@Luna_DJ", "luna_dj"), ("  luna ", "luna"), ("", None), (None, None), ("  ", None),
     ("a.b_c9", "a.b_c9"), ("x" * 32, "x" * 32)],
)
def test_normalize_discord_name(raw, expected) -> None:
    assert mod.normalize_discord_name(raw) == expected


@pytest.mark.parametrize("raw", ["a", "x" * 33, "lu na", "Łuna", "@@luna", "lu\nna", "lu-na"])
def test_normalize_discord_name_rejects(raw) -> None:
    with pytest.raises(ValueError):
        mod.normalize_discord_name(raw)


def _lookup(member=None, exc=None):
    return patch.object(
        mod, "find_member_by_username", new=AsyncMock(return_value=member, side_effect=exc)
    )


def _home(guild=object()):
    return patch.object(mod, "home_guild", new=MagicMock(return_value=guild))


async def test_add_with_a_name_of_a_member_stores_their_id() -> None:
    service, _ = _service()
    member = MagicMock(id=UID)
    with _Patched() as fns, _home(), _lookup(member) as lookup:
        result = await service.add_dj(
            admin_name="A", name="Luna", link="https://a.b", discord_name="@Luna_DJ"
        )
    assert result.ok and "guest" not in result.message
    lookup.assert_awaited_once()
    assert lookup.await_args.args[1] == "luna_dj"
    kwargs = fns["insert_dj"].call_args.kwargs
    assert kwargs["discord_user_id"] == UID and kwargs["active_booking"] is True
    assert kwargs.get("discord_name") is None
    fns["next_guest_id"].assert_not_awaited()


async def test_add_with_a_name_of_a_member_who_is_already_a_dj_is_refused() -> None:
    service, _ = _service()
    with _Patched(get_dj_row=AsyncMock(return_value=ROW)) as fns, _home(), _lookup(
        MagicMock(id=UID)
    ):
        result = await service.add_dj(
            admin_name="A", name="Luna", link="https://a.b", discord_name="luna_dj"
        )
    assert not result.ok and "already a DJ" in result.message
    fns["insert_dj"].assert_not_awaited()


@pytest.mark.parametrize("lookup", [_lookup(None), _lookup(exc=RuntimeError("down"))])
async def test_add_with_an_unknown_name_is_a_guest_with_the_name(lookup) -> None:
    service, _ = _service()
    with _Patched() as fns, _home(), lookup:
        result = await service.add_dj(
            admin_name="A", name="Luna", link="https://a.b", discord_name="Luna_DJ"
        )
    assert result.ok and "guest DJ Luna" in result.message
    kwargs = fns["insert_dj"].call_args.kwargs
    assert kwargs["discord_user_id"] == -1 and kwargs["active_booking"] is False
    assert kwargs["discord_name"] == "luna_dj"


async def test_add_with_a_name_and_no_server_is_a_guest() -> None:
    service, _ = _service()
    with _Patched() as fns, _home(None), _lookup(MagicMock(id=UID)) as lookup:
        result = await service.add_dj(
            admin_name="A", name="Luna", link="https://a.b", discord_name="luna_dj"
        )
    assert result.ok and mod.LOOKUP_FAILED_TEXT in result.warnings
    lookup.assert_not_awaited()
    assert fns["insert_dj"].call_args.kwargs["discord_name"] == "luna_dj"


async def test_add_with_id_and_name_is_refused() -> None:
    service, _ = _service()
    with _Patched() as fns, _home(), _lookup(None):
        result = await service.add_dj(
            admin_name="A", name="Luna", link="https://a.b",
            discord_id=UID, discord_name="luna_dj",
        )
    assert not result.ok
    assert result.message == "Enter either a Discord user ID or a Discord user name, not both."
    fns["insert_dj"].assert_not_awaited()


async def test_add_with_a_bad_name_is_refused() -> None:
    service, _ = _service()
    with _Patched() as fns, _home(), _lookup(None):
        result = await service.add_dj(
            admin_name="A", name="Luna", link="https://a.b", discord_name="lu na"
        )
    assert not result.ok and "not a valid Discord user name" in result.message
    fns["insert_dj"].assert_not_awaited()


def _unique(constraint: str):
    import asyncpg

    exc = asyncpg.UniqueViolationError("duplicate")
    exc.constraint_name = constraint
    return exc


async def test_add_with_a_name_another_guest_has_is_refused() -> None:
    service, _ = _service()
    insert = AsyncMock(side_effect=_unique("ux_djs_discord_name"))
    with _Patched(insert_dj=insert), _home(), _lookup(None):
        result = await service.add_dj(
            admin_name="A", name="Luna", link="https://a.b", discord_name="luna_dj"
        )
    assert result == mod.DjResult(False, 'Another DJ already has the Discord user name "luna_dj".')


async def test_edit_guest_name_change_and_clear() -> None:
    service, _ = _service()
    update = AsyncMock(return_value=True)
    with _Patched(get_dj_row=AsyncMock(return_value=ROW), update_dj_fields=update), _home(), \
            _lookup(None):
        result = await service.edit_dj(
            admin_name="A", dj_id=-1, fields={"discord_name": "@Luna_DJ"}
        )
        assert result.ok and update.call_args.kwargs == {"discord_name": "luna_dj"}
        result = await service.edit_dj(admin_name="A", dj_id=-1, fields={"discord_name": " "})
        assert result.ok and update.call_args.kwargs == {"discord_name": None}


async def test_edit_guest_name_lookup_failure_still_saves() -> None:
    service, _ = _service()
    update = AsyncMock(return_value=True)
    with _Patched(get_dj_row=AsyncMock(return_value=ROW), update_dj_fields=update), _home(), \
            _lookup(exc=RuntimeError("down")):
        result = await service.edit_dj(
            admin_name="A", dj_id=-1, fields={"discord_name": "luna_dj"}
        )
    assert result.ok and update.call_args.kwargs == {"discord_name": "luna_dj"}


async def test_edit_name_of_a_discord_dj_is_refused() -> None:
    service, _ = _service()
    update = AsyncMock(return_value=True)
    row = {**ROW, "discord_user_id": UID}
    with _Patched(get_dj_row=AsyncMock(return_value=row), update_dj_fields=update), _home(), \
            _lookup(None):
        result = await service.edit_dj(
            admin_name="A", dj_id=UID, fields={"discord_name": "luna_dj"}
        )
    assert not result.ok and "only for a guest DJ" in result.message
    update.assert_not_awaited()


async def test_edit_bad_or_taken_name_is_refused() -> None:
    service, _ = _service()
    update = AsyncMock(side_effect=_unique("ux_djs_discord_name"))
    with _Patched(get_dj_row=AsyncMock(return_value=ROW), update_dj_fields=update), _home(), \
            _lookup(None):
        bad = await service.edit_dj(admin_name="A", dj_id=-1, fields={"discord_name": "a"})
        taken = await service.edit_dj(
            admin_name="A", dj_id=-1, fields={"discord_name": "luna_dj"}
        )
    assert not bad.ok and "not a valid Discord user name" in bad.message
    assert taken == mod.DjResult(False, 'Another DJ already has the Discord user name "luna_dj".')


# --- guest linking (Task 6) -------------------------------------------------------------

GUEST = {"discord_user_id": -4, "dj_name": "Luna", "discord_name": "luna_dj"}


def _person(uid=UID, name="Luna_DJ", **extra):
    from types import SimpleNamespace

    return SimpleNamespace(id=uid, name=name, bot=False, discriminator="0", **extra)


def _link_service():
    service, ctx = _service()
    ctx.log_service = MagicMock(
        log_dj_list_change=AsyncMock(), log_notice=AsyncMock(), log_attention=AsyncMock()
    )
    return service, ctx


def _linking(guest=GUEST, converted=True, existing=None, slots=()):
    return _Patched(
        find_guest_by_discord_name=AsyncMock(return_value=guest),
        convert_guest=AsyncMock(return_value=converted),
        get_dj_row=AsyncMock(return_value=existing),
        get_dj_slot_locks=AsyncMock(return_value=list(slots)),
        changed=MagicMock(),
        notify_management=MagicMock(),
    )


async def test_link_guest_converts_and_syncs_both_ids() -> None:
    service, ctx = _link_service()
    slots = [{"event_id": "e1", "slot_index": 0}, {"event_id": "e2", "slot_index": 2}]
    with _linking(slots=slots) as fns:
        assert await service.link_guest(_person()) is True
    fns["find_guest_by_discord_name"].assert_awaited_once_with(ctx.db, "luna_dj")
    fns["convert_guest"].assert_awaited_once_with(ctx.db, -4, UID)
    assert [c.args for c in fns["sync_dj"].await_args_list] == [(ctx, -4), (ctx, UID)]
    slot_calls = [c.args for c in fns["changed"].call_args_list]
    assert slot_calls == [(ctx, "slot", "e1:0"), (ctx, "slot", "e2:2")]
    fns["notify_management"].assert_called_once_with(ctx)
    ctx.log_service.log_notice.assert_awaited_once()
    title, text = ctx.log_service.log_notice.await_args.args
    assert text == "The bot linked guest Luna to @luna\\_dj."


async def test_link_guest_without_a_matching_guest_does_nothing() -> None:
    service, ctx = _link_service()
    with _linking(guest=None) as fns:
        assert await service.link_guest(_person(name="someone")) is False
    fns["convert_guest"].assert_not_awaited()
    fns["sync_dj"].assert_not_awaited()
    ctx.log_service.log_notice.assert_not_awaited()


async def test_link_guest_ignores_bots_legacy_accounts_and_maintenance() -> None:
    service, ctx = _link_service()
    with _linking() as fns:
        assert await service.link_guest(_bot()) is False
        assert await service.link_guest(_legacy()) is False
        ctx.maintenance = "restoring"
        assert await service.link_guest(_person()) is False
    fns["find_guest_by_discord_name"].assert_not_awaited()
    fns["convert_guest"].assert_not_awaited()


def _bot():
    from types import SimpleNamespace

    return SimpleNamespace(id=UID, name="luna_dj", bot=True, discriminator="0")


def _legacy():
    from types import SimpleNamespace

    return SimpleNamespace(id=UID, name="luna_dj", bot=False, discriminator="1234")


async def test_link_guest_when_the_member_is_already_a_dj_notes_once() -> None:
    service, ctx = _link_service()
    existing = {**ROW, "discord_user_id": UID, "dj_name": "Nova"}
    with _linking(converted=False, existing=existing) as fns:
        assert await service.link_guest(_person()) is False
        assert await service.link_guest(_person()) is False
    fns["sync_dj"].assert_not_awaited()
    ctx.log_service.log_attention.assert_awaited_once()
    title, text = ctx.log_service.log_attention.await_args.args[:2]
    assert text == "Guest Luna matches @luna\\_dj, who is already a DJ. Not linked."


def _rows_by_id(rows):
    async def get_row(_db, dj_id):
        return rows.get(dj_id)

    return AsyncMock(side_effect=get_row)


async def test_link_guest_lost_race_does_not_note() -> None:
    # A concurrent path linked the guest first: the real id holds the converted row and
    # the guest row is gone. That is not "already a DJ".
    service, ctx = _link_service()
    converted_row = {**ROW, "discord_user_id": UID, "dj_name": "Luna"}
    with _linking(converted=False) as fns, patch.object(
        mod, "get_dj_row", new=_rows_by_id({UID: converted_row})
    ):
        assert await service.link_guest(_person()) is False
    fns["sync_dj"].assert_not_awaited()
    ctx.log_service.log_attention.assert_not_awaited()


async def test_link_guest_when_another_dj_owns_the_id_notes_once() -> None:
    service, ctx = _link_service()
    rows = {-4: {**ROW, "discord_user_id": -4, "dj_name": "Luna"},
            UID: {**ROW, "discord_user_id": UID, "dj_name": "Nova"}}
    with _linking(converted=False) as fns, patch.object(
        mod, "get_dj_row", new=_rows_by_id(rows)
    ):
        assert await service.link_guest(_person()) is False
        assert await service.link_guest(_person()) is False
    fns["sync_dj"].assert_not_awaited()
    ctx.log_service.log_attention.assert_awaited_once()
    assert ctx.log_service.log_attention.await_args.args[1] == (
        "Guest Luna matches @luna\\_dj, who is already a DJ. Not linked."
    )


async def test_edit_link_failure_keeps_the_save_and_warns() -> None:
    service, ctx = _service()
    ctx.log_service = MagicMock(log_dj_list_change=AsyncMock(), log_notice=AsyncMock())
    update = AsyncMock(return_value=True)
    convert = AsyncMock(side_effect=RuntimeError("connection lost"))
    with _Patched(
        get_dj_row=_rows_by_id({-1: ROW}), update_dj_fields=update, convert_guest=convert,
        notify_management=MagicMock(),
    ) as fns, _home(), _lookup(_person()):
        result = await service.edit_dj(
            admin_name="A", dj_id=-1, fields={"discord_name": "luna_dj"}
        )
    assert result.ok and result.message == "Saved Moonbeat." and result.linked is False
    assert result.warnings == (
        "Saved. Linking to the Discord account failed and will be retried.",
    )
    update.assert_awaited_once()
    fns["sync_dj"].assert_awaited_once_with(ctx, -1)
    ctx.log_service.log_notice.assert_not_awaited()


async def test_link_all_guests_converts_members_already_on_the_server() -> None:
    service, ctx = _link_service()
    other = {"discord_user_id": -5, "dj_name": "Sol", "discord_name": "sol"}
    guild = MagicMock(chunked=False)
    lookup = AsyncMock(side_effect=[_person(), None])
    with _linking() as fns, patch.object(
        mod, "list_named_guests", new=AsyncMock(return_value=[GUEST, other])
    ), patch.object(mod, "find_member_by_username", new=lookup):
        assert await service.link_all_guests(guild) == 1
    assert [c.args for c in lookup.await_args_list] == [(guild, "luna_dj"), (guild, "sol")]
    fns["convert_guest"].assert_awaited_once_with(ctx.db, -4, UID)


async def test_link_all_guests_uses_only_the_cache_on_a_chunked_server() -> None:
    service, _ = _link_service()
    lookup = AsyncMock(return_value=None)
    with _linking(), patch.object(
        mod, "list_named_guests", new=AsyncMock(return_value=[GUEST])
    ), patch.object(mod, "find_member_by_username", new=lookup):
        assert await service.link_all_guests(MagicMock(chunked=True)) == 0
    assert lookup.await_args.kwargs == {"query": False}


async def test_link_all_guests_stops_on_a_lookup_error_and_skips_maintenance() -> None:
    service, ctx = _link_service()
    lookup = AsyncMock(side_effect=RuntimeError("down"))
    listing = AsyncMock(return_value=[GUEST, GUEST])
    with _linking() as fns, patch.object(mod, "list_named_guests", new=listing), \
            patch.object(mod, "find_member_by_username", new=lookup):
        assert await service.link_all_guests(MagicMock(chunked=False)) == 0
        assert lookup.await_count == 1
        ctx.maintenance = "restoring"
        assert await service.link_all_guests(MagicMock(chunked=False)) == 0
    assert listing.await_count == 1
    fns["convert_guest"].assert_not_awaited()


# --- rulings from the Task 5 review ------------------------------------------------------


async def test_add_with_a_failed_lookup_warns() -> None:
    service, _ = _service()
    with _Patched(), _home(), _lookup(exc=RuntimeError("down")):
        result = await service.add_dj(
            admin_name="A", name="Luna", link="https://a.b", discord_name="luna_dj"
        )
    assert result.ok
    assert "The Discord user name could not be checked; saved as a guest." in result.warnings


async def test_add_with_an_unknown_name_has_no_warning() -> None:
    service, _ = _service()
    with _Patched(), _home(), _lookup(None):
        result = await service.add_dj(
            admin_name="A", name="Luna", link="https://a.b", discord_name="luna_dj"
        )
    assert result.ok and not any("could not be checked" in w for w in result.warnings)


async def test_edit_unchanged_name_without_a_member_saves_as_a_guest() -> None:
    service, _ = _service()
    row = {**ROW, "discord_name": "luna_dj"}
    update = AsyncMock(return_value=True)
    convert = AsyncMock()
    with _Patched(
        get_dj_row=AsyncMock(return_value=row), update_dj_fields=update, convert_guest=convert
    ), _home(), _lookup(None):
        result = await service.edit_dj(
            admin_name="A", dj_id=-1, fields={"name": "Luna", "discord_name": "@Luna_DJ"}
        )
    assert result.ok and result.message == "Saved Moonbeat." and result.warnings == ()
    convert.assert_not_awaited()


async def test_edit_guest_name_of_a_member_links_the_guest() -> None:
    service, ctx = _service()
    ctx.log_service = MagicMock(log_dj_list_change=AsyncMock(), log_notice=AsyncMock())
    rows = {-1: {**ROW, "discord_name": None}, UID: None}
    update = AsyncMock(return_value=True)
    convert = AsyncMock(return_value=True)

    async def get_row(_db, dj_id):
        return rows.get(dj_id)

    with _Patched(
        get_dj_row=AsyncMock(side_effect=get_row), update_dj_fields=update,
        convert_guest=convert, get_dj_slot_locks=AsyncMock(return_value=[]),
        notify_management=MagicMock(),
    ) as fns, _home(), _lookup(_person()):
        result = await service.edit_dj(
            admin_name="A", dj_id=-1, fields={"vrchat": "luna", "discord_name": "luna_dj"}
        )
    assert result.ok and "linked" in result.message and "@luna_dj" in result.message
    assert result.linked is True
    assert update.call_args.kwargs == {"vrchat_name": "luna", "discord_name": "luna_dj"}
    convert.assert_awaited_once_with(ctx.db, -1, UID)
    assert {c.args[1] for c in fns["sync_dj"].await_args_list} == {-1, UID}
    ctx.log_service.log_notice.assert_awaited_once()


async def test_edit_guest_name_of_a_member_who_is_a_dj_is_refused() -> None:
    service, _ = _service()
    rows = {-1: ROW, UID: {**ROW, "discord_user_id": UID, "dj_name": "Nova"}}
    update = AsyncMock(return_value=True)
    convert = AsyncMock(return_value=True)

    async def get_row(_db, dj_id):
        return rows.get(dj_id)

    with _Patched(
        get_dj_row=AsyncMock(side_effect=get_row), update_dj_fields=update,
        convert_guest=convert,
    ), _home(), _lookup(_person()):
        result = await service.edit_dj(
            admin_name="A", dj_id=-1, fields={"discord_name": "luna_dj"}
        )
    assert result == mod.DjResult(
        False, "@luna_dj is already the DJ Nova. The guest was not linked."
    )
    update.assert_not_awaited()
    convert.assert_not_awaited()


GUEST_ROW = {**ROW, "discord_user_id": -4, "dj_name": "Luna", "discord_name": "luna_dj"}


async def test_edit_unchanged_name_of_a_guest_now_on_the_server_links_on_save() -> None:
    service, ctx = _link_service()
    update = AsyncMock(return_value=True)
    with _linking() as fns, _home(), _lookup(_person()) as lookup, patch.object(
        mod, "get_dj_row", new=_rows_by_id({-4: GUEST_ROW, UID: None})
    ), patch.object(mod, "update_dj_fields", new=update):
        result = await service.edit_dj(
            admin_name="A", dj_id=-4,
            fields={"link": "https://twitch.tv/luna", "discord_name": "luna_dj"},
        )
    assert result.ok and result.message == "Saved Luna and linked the guest to @luna_dj."
    assert result.linked is True
    lookup.assert_awaited_once()
    update.assert_awaited_once()
    fns["convert_guest"].assert_awaited_once_with(ctx.db, -4, UID)
    ctx.log_service.log_notice.assert_awaited_once()


async def test_edit_unchanged_name_of_a_guest_whose_member_is_a_dj_saves_unlinked() -> None:
    service, ctx = _link_service()
    update = AsyncMock(return_value=True)
    rows = {-4: GUEST_ROW, UID: {**ROW, "discord_user_id": UID, "dj_name": "Nova"}}
    with _linking(converted=False) as fns, _home(), _lookup(_person()), patch.object(
        mod, "get_dj_row", new=_rows_by_id(rows)
    ), patch.object(mod, "update_dj_fields", new=update):
        result = await service.edit_dj(
            admin_name="A", dj_id=-4,
            fields={"link": "https://twitch.tv/luna", "discord_name": "luna_dj"},
        )
    assert result.ok and result.message == "Saved Luna." and result.linked is False
    assert mod.ALREADY_DJ_NOT_LINKED_TEXT.format(name="luna_dj") in result.warnings
    update.assert_awaited_once()
    fns["convert_guest"].assert_awaited_once_with(ctx.db, -4, UID)
    fns["sync_dj"].assert_awaited_once_with(ctx, -4)
    ctx.log_service.log_attention.assert_awaited_once()  # the note of the event poll


async def test_add_dj_notify_false_skips_the_log_note() -> None:
    service, ctx = _service()
    with _Patched() as fns:
        result = await service.add_dj(
            admin_name="Admin", name="DJ Testa", link="twitch.tv/testa", notify=False
        )
    assert result.ok
    fns["insert_dj"].assert_awaited_once()
    ctx.log_service.log_dj_list_change.assert_not_awaited()


async def test_edit_dj_notify_false_skips_the_log_note() -> None:
    service, ctx = _service()
    ctx.management_lineup_service = MagicMock()
    update = AsyncMock(return_value=True)
    with _Patched(get_dj_row=AsyncMock(return_value=ROW), update_dj_fields=update):
        result = await service.edit_dj(
            admin_name="A", dj_id=-1, fields={"vrchat": "Mira"}, notify=False
        )
    assert result.ok
    update.assert_awaited_once()
    ctx.log_service.log_dj_list_change.assert_not_awaited()


async def test_edit_dj_clear_logo_removes_the_logo() -> None:
    service, ctx = _service()
    ctx.management_lineup_service = MagicMock()
    update = AsyncMock(return_value=True)
    row = {**ROW, "has_logo": True}
    with _Patched(get_dj_row=AsyncMock(return_value=row), update_dj_fields=update) as fns:
        result = await service.edit_dj(admin_name="A", dj_id=-1, fields={}, clear_logo=True)
    assert result.ok
    assert update.call_args.kwargs == {"logo_image": None}
    assert ("logo", None, None) in result.changes
    fns["sync_dj"].assert_awaited_once()


async def test_edit_dj_clear_logo_without_logo_is_nothing_to_change() -> None:
    service, _ = _service()
    update = AsyncMock(return_value=True)
    with _Patched(get_dj_row=AsyncMock(return_value=ROW), update_dj_fields=update):
        result = await service.edit_dj(admin_name="A", dj_id=-1, fields={}, clear_logo=True)
    assert not result.ok and result.message == "Nothing to change."
    update.assert_not_awaited()


async def test_edit_dj_logo_and_clear_logo_together_is_refused() -> None:
    service, _ = _service()
    update = AsyncMock(return_value=True)
    row = {**ROW, "has_logo": True}
    with _Patched(get_dj_row=AsyncMock(return_value=row), update_dj_fields=update):
        result = await service.edit_dj(
            admin_name="A", dj_id=-1, fields={"vrchat": "Mira"}, logo=_png(), clear_logo=True
        )
    assert not result.ok and "logo" in result.message.lower()
    update.assert_not_awaited()


# --- member_id: a Discord user name resolved like add_dj does ---


async def test_member_id_is_the_id_of_the_member_with_the_name() -> None:
    service, _ = _service()
    with _home(), _lookup(MagicMock(id=UID)) as lookup:
        assert await service.member_id("luna_dj") == UID
    assert lookup.await_args.args[1] == "luna_dj"


@pytest.mark.parametrize("lookup", [_lookup(None), _lookup(exc=RuntimeError("down"))])
async def test_member_id_is_none_without_a_member_or_on_a_failed_lookup(lookup) -> None:
    service, _ = _service()
    with _home(), lookup:
        assert await service.member_id("luna_dj") is None


async def test_member_id_is_none_without_a_home_server() -> None:
    service, _ = _service()
    with _home(None):
        assert await service.member_id("luna_dj") is None


# --- edit with an expected fingerprint (the DJ import's overwrite) ---


def _checked(current: dict):
    """A fake update_dj_fields_if: runs the check on ``current`` like the real one does
    inside its transaction."""
    async def update(db, dj_id, check, **fields):  # noqa: ANN001, ANN202
        if not check(current):
            raise mod.DjChanged
        return True
    return AsyncMock(side_effect=update)


MATCH_ROW = {
    "discord_user_id": -1, "dj_name": "Moonbeat", "vrchat_name": None,
    "stream_url_primary": "https://twitch.tv/moon", "stream_url_backup": None,
    "discord_name": None, "has_logo": False, "logo_hash": None,
}


async def test_edit_with_the_expected_fingerprint_writes_inside_the_check() -> None:
    service, _ = _service()
    checked = _checked(MATCH_ROW)
    plain = AsyncMock(return_value=True)
    with _Patched(
        get_dj_row=AsyncMock(return_value=ROW), update_dj_fields=plain,
        update_dj_fields_if=checked,
    ):
        result = await service.edit_dj(
            admin_name="A", dj_id=-1, fields={"name": "Moon"},
            expected_fingerprint=mod.dj_fingerprint([MATCH_ROW]),
        )
    assert result.ok, result
    checked.assert_awaited_once()
    assert checked.await_args.kwargs == {"dj_name": "Moon"}
    plain.assert_not_awaited()


async def test_edit_of_a_dj_changed_since_the_fingerprint_is_refused() -> None:
    service, ctx = _service()
    checked = _checked({**MATCH_ROW, "vrchat_name": "Edited meanwhile"})
    sync = AsyncMock(return_value=True)
    with _Patched(
        get_dj_row=AsyncMock(return_value=ROW), update_dj_fields_if=checked, sync_dj=sync,
    ):
        result = await service.edit_dj(
            admin_name="A", dj_id=-1, fields={"name": "Moon"},
            expected_fingerprint=mod.dj_fingerprint([MATCH_ROW]),
        )
    assert not result.ok and result.message == mod.DJ_CHANGED_TEXT
    sync.assert_not_awaited()
    ctx.log_service.log_dj_list_change.assert_not_awaited()


async def test_edit_without_a_fingerprint_uses_the_plain_update() -> None:
    service, _ = _service()
    checked = AsyncMock()
    plain = AsyncMock(return_value=True)
    with _Patched(
        get_dj_row=AsyncMock(return_value=ROW), update_dj_fields=plain,
        update_dj_fields_if=checked,
    ):
        result = await service.edit_dj(admin_name="A", dj_id=-1, fields={"name": "Moon"})
    assert result.ok
    plain.assert_awaited_once()
    checked.assert_not_awaited()


# --- member_resolver: many names, few Discord queries ---


def _guild(members, *, chunked: bool):
    return MagicMock(
        members=members, chunked=chunked, query_members=AsyncMock(return_value=[])
    )


def _cached_person(name: str, uid: int, *, bot: bool = False):
    member = MagicMock(id=uid, bot=bot, discriminator="0")
    member.name = name  # MagicMock(name=...) would only name the mock
    return member


async def test_resolver_uses_the_member_cache_case_insensitively_without_queries() -> None:
    service, _ = _service()
    bot_account = _cached_person("helper", 7, bot=True)
    guild = _guild([_cached_person("Luna_DJ", UID), bot_account], chunked=True)
    with _home(guild):
        resolve = service.member_resolver()
        assert await resolve("luna_dj") == UID
        assert await resolve("helper") is None
        assert await resolve("nobody") is None
    guild.query_members.assert_not_awaited()


async def test_resolver_on_an_uncached_server_caps_the_queries() -> None:
    service, _ = _service()
    guild = _guild([_cached_person("luna_dj", UID)], chunked=False)
    with _home(guild):
        resolve = service.member_resolver()
        found = [await resolve(f"guest_{i}") for i in range(500)]
        assert await resolve("luna_dj") == UID  # the cache still answers
    assert found == [None] * 500
    assert guild.query_members.await_count == mod.MAX_MEMBER_QUERIES == 50


async def test_resolver_queries_an_uncached_server_and_survives_errors() -> None:
    service, _ = _service()
    guild = _guild([], chunked=False)
    guild.query_members = AsyncMock(
        side_effect=[[_cached_person("Nova_DJ", UID)], RuntimeError("down")]
    )
    with _home(guild):
        resolve = service.member_resolver()
        assert await resolve("nova_dj") == UID
        assert await resolve("sol") is None


async def test_resolver_without_a_home_server_finds_nobody() -> None:
    service, _ = _service()
    with _home(None):
        assert await service.member_resolver()("luna_dj") is None
