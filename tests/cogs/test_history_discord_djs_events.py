"""History entries for the Discord DJ, booking and event actions (task 4).

A successful run records once through ``ctx.record_history`` with the right action key,
actor, summary and values; a refusal or a run that changes nothing records nothing.
"""
import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.services.dj_admin import DjResult
from bot.services.event_cancel import CancelResult
from bot.services.history import Actor
from tests.cogs.test_admin import (
    _cancel_event_cog,
    _click,
    _dj_cog,
    _lineup_cog,
    _lineup_event,
    make_mock_ctx,
    make_mock_inter,
    make_mock_member,
)
from tests.notion.factories import make_event

pytestmark = pytest.mark.asyncio

ADMIN = Actor("admin", 1, "Admin Display")


def _inter(user_id: int = 1):
    inter = make_mock_inter(user_id=user_id)
    inter.author.display_name = "Admin Display"
    return inter


def _admin_click():
    click = _click()
    click.author.display_name = "Admin Display"
    return click


def _recorder(ctx) -> AsyncMock:
    ctx.record_history = AsyncMock()
    return ctx.record_history


# --- dj add / edit / remove ----------------------------------------------------------


async def test_dj_add_records_once() -> None:
    cog, ctx = _dj_cog()
    rec = _recorder(ctx)
    ctx.dj_admin_service.add_dj = AsyncMock(return_value=DjResult(True, "Added.", dj_name="Moon"))
    await cog.dj_add.callback(cog, _inter(), "Moon", "twitch.tv/m", None, None, None, None)
    rec.assert_awaited_once_with(ADMIN, "dj add", "added DJ Moon")


async def test_dj_add_refused_records_nothing() -> None:
    cog, ctx = _dj_cog()
    rec = _recorder(ctx)
    ctx.dj_admin_service.add_dj = AsyncMock(return_value=DjResult(False, "No."))
    await cog.dj_add.callback(cog, _inter(), "Moon", "twitch.tv/m", None, None, None, None)
    rec.assert_not_awaited()


async def test_dj_edit_one_field_records_old_and_new() -> None:
    cog, ctx = _dj_cog()
    rec = _recorder(ctx)
    ctx.dj_admin_service.edit_dj = AsyncMock(return_value=DjResult(
        True, "Saved.", dj_name="Moonbeat", changes=(("link", "https://a.b", "https://c.d"),)
    ))
    await cog.dj_edit.callback(cog, _inter(), "moonbeat", None, "c.d", None, None, None)
    rec.assert_awaited_once_with(
        ADMIN, "dj edit", "changed link of DJ Moonbeat", old="https://a.b", new="https://c.d"
    )


async def test_dj_edit_several_fields_is_one_entry_without_values() -> None:
    cog, ctx = _dj_cog()
    rec = _recorder(ctx)
    ctx.dj_admin_service.edit_dj = AsyncMock(return_value=DjResult(
        True, "Saved.", dj_name="Moon",
        changes=(("name", "Moonbeat", "Moon"), ("VRChat name", None, "Mo")),
    ))
    await cog.dj_edit.callback(cog, _inter(), "moonbeat", "Moon", None, None, "Mo", None)
    rec.assert_awaited_once_with(ADMIN, "dj edit", "changed name, VRChat name of DJ Moon")


async def test_dj_edit_no_change_or_refusal_records_nothing() -> None:
    cog, ctx = _dj_cog()
    rec = _recorder(ctx)
    ctx.dj_admin_service.edit_dj = AsyncMock(
        return_value=DjResult(True, "Saved.", dj_name="Moonbeat")
    )
    await cog.dj_edit.callback(cog, _inter(), "moonbeat", None, None, None, None, None)
    ctx.dj_admin_service.edit_dj = AsyncMock(return_value=DjResult(False, "Nothing to change."))
    await cog.dj_edit.callback(cog, _inter(), "moonbeat", None, None, None, None, None)
    rec.assert_not_awaited()


async def _confirm_delete(result: DjResult, ctx):
    from bot.cogs.admin import _ConfirmDelete

    ctx.dj_admin_service.delete_dj = AsyncMock(return_value=result)
    view = _ConfirmDelete(ctx, ctx.dj_admin_service, -1, 1)
    await view.confirm.callback(_admin_click())


async def test_dj_remove_records_name_and_booking_count() -> None:
    _, ctx = _dj_cog()
    rec = _recorder(ctx)
    await _confirm_delete(DjResult(True, "Deleted.", dj_name="Moonbeat", count=2), ctx)
    rec.assert_awaited_once_with(ADMIN, "dj remove", "removed DJ Moonbeat", count=2)


async def test_dj_remove_without_bookings_omits_the_count() -> None:
    _, ctx = _dj_cog()
    rec = _recorder(ctx)
    await _confirm_delete(DjResult(True, "Deleted.", dj_name="Moonbeat"), ctx)
    rec.assert_awaited_once_with(ADMIN, "dj remove", "removed DJ Moonbeat")


async def test_dj_remove_refused_or_raising_records_nothing() -> None:
    _, ctx = _dj_cog()
    rec = _recorder(ctx)
    await _confirm_delete(DjResult(False, "Could not."), ctx)
    from bot.cogs.admin import _ConfirmDelete

    ctx.dj_admin_service.delete_dj = AsyncMock(side_effect=RuntimeError("x"))
    click = _click()
    await _ConfirmDelete(ctx, ctx.dj_admin_service, -1, 1).confirm.callback(click)
    rec.assert_not_awaited()


# --- book / cancel dj slot -----------------------------------------------------------


def _booking_cog(ok: bool = True):
    cog, ctx = _dj_cog()
    ctx.admin_booking_service = MagicMock()
    ctx.admin_booking_service.book_slot_override = AsyncMock(
        return_value=(ok, "" if ok else "No.")
    )
    ctx.admin_booking_service.cancel_slot_override = AsyncMock(
        return_value=(ok, "" if ok else "No.")
    )
    return cog, ctx, _recorder(ctx)


async def test_book_dj_slot_records_once() -> None:
    cog, _, rec = _booking_cog()
    member = make_mock_member(user_id=42, display_name="DJ Scope")
    await cog.book_dj_slot.callback(cog, _inter(), "2026-12-12 Rave Night", 2, member, None)
    rec.assert_awaited_once_with(
        ADMIN, "book dj slot", "booked DJ Scope into slot 2 of 2026-12-12 Rave Night"
    )


async def test_book_dj_slot_guest_uses_the_dj_name() -> None:
    cog, _, rec = _booking_cog()
    await cog.book_dj_slot.callback(cog, _inter(), "2026-12-12 Rave Night", 1, None, "Moonbeat")
    assert rec.await_args.args[2] == "booked Moonbeat into slot 1 of 2026-12-12 Rave Night"


async def test_book_dj_slot_refused_records_nothing() -> None:
    cog, _, rec = _booking_cog(ok=False)
    member = make_mock_member()
    await cog.book_dj_slot.callback(cog, _inter(), "E", 2, member, None)
    await cog.book_dj_slot.callback(cog, _inter(), "E", 2, None, None)  # invalid choice
    rec.assert_not_awaited()


async def test_cancel_dj_slot_records_once() -> None:
    cog, _, rec = _booking_cog()
    member = make_mock_member(user_id=42, display_name="DJ Scope")
    await cog.cancel_dj_slot.callback(cog, _inter(), "2026-12-12 Rave Night", 3, member, None)
    rec.assert_awaited_once_with(
        ADMIN, "cancel dj slot", "cancelled DJ Scope from slot 3 of 2026-12-12 Rave Night"
    )


async def test_cancel_dj_slot_refused_records_nothing() -> None:
    cog, _, rec = _booking_cog(ok=False)
    await cog.cancel_dj_slot.callback(cog, _inter(), "E", 3, make_mock_member(), None)
    rec.assert_not_awaited()


# --- automatic dj booking ------------------------------------------------------------


def _auto_cog(current: bool | None, ok: bool = True, monkeypatch=None):
    from bot.cogs import admin as admin_mod
    from bot.cogs.admin import AdminCog

    ctx = make_mock_ctx(frozenset({1}))
    ctx.admin_booking_service = MagicMock()
    ctx.admin_booking_service.set_dj_active_status = AsyncMock(
        return_value=(ok, "" if ok else "Not registered.")
    )
    row = None if current is None else {"active_booking": current}
    monkeypatch.setattr(admin_mod, "get_dj_by_discord_id", AsyncMock(return_value=row))
    return AdminCog(ctx), ctx, _recorder(ctx)


async def test_automatic_booking_on_records_old_and_new(monkeypatch) -> None:
    cog, _, rec = _auto_cog(False, monkeypatch=monkeypatch)
    dj = make_mock_member(user_id=42, display_name="DJ Scope")
    await cog.automatic_dj_booking.callback(cog, _inter(), dj, True)
    rec.assert_awaited_once_with(
        ADMIN, "automatic dj booking", "switched automatic booking on for DJ Scope",
        old="off", new="on",
    )


async def test_automatic_booking_off_records_old_and_new(monkeypatch) -> None:
    cog, _, rec = _auto_cog(True, monkeypatch=monkeypatch)
    dj = make_mock_member(user_id=42, display_name="DJ Scope")
    await cog.automatic_dj_booking.callback(cog, _inter(), dj, False)
    rec.assert_awaited_once_with(
        ADMIN, "automatic dj booking", "switched automatic booking off for DJ Scope",
        old="on", new="off",
    )


async def test_automatic_booking_unchanged_or_refused_records_nothing(monkeypatch) -> None:
    cog, _, rec = _auto_cog(True, monkeypatch=monkeypatch)
    dj = make_mock_member()
    await cog.automatic_dj_booking.callback(cog, _inter(), dj, True)
    cog, _, rec2 = _auto_cog(None, ok=False, monkeypatch=monkeypatch)
    await cog.automatic_dj_booking.callback(cog, _inter(), dj, True)
    rec.assert_not_awaited()
    rec2.assert_not_awaited()


# --- create event / edit event -------------------------------------------------------


async def test_create_event_records_name_and_date(monkeypatch) -> None:
    from bot.cogs.admin import AdminCog
    from tests.cogs.test_admin import _add_event_patches

    ctx = make_mock_ctx(frozenset({1}))
    rec = _recorder(ctx)
    day = datetime.date.today() + datetime.timedelta(days=3)
    _, insert = _add_event_patches(monkeypatch)
    insert.return_value = make_event(
        page_id="p", event_id=f"{day.isoformat()} Rave Night", date=day
    )
    cog = AdminCog(ctx)
    await cog.create_event.callback(
        cog, _inter(), day.isoformat(), None, None, None, None, None, None, name=None,
    )
    rec.assert_awaited_once_with(
        ADMIN, "create event", f"created event Rave Night on {day.isoformat()}"
    )


async def test_create_event_refused_records_nothing(monkeypatch) -> None:
    from bot.cogs.admin import AdminCog
    from bot.db.events import DuplicateEventError
    from tests.cogs.test_admin import _add_event_patches

    ctx = make_mock_ctx(frozenset({1}))
    rec = _recorder(ctx)
    _, insert = _add_event_patches(monkeypatch)
    insert.side_effect = DuplicateEventError("dup")
    cog = AdminCog(ctx)
    day = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
    await cog.create_event.callback(
        cog, _inter(), day, None, None, None, None, None, None, name=None
    )
    await cog.create_event.callback(
        cog, _inter(), "2000-01-01", None, None, None, None, None, None, name=None
    )
    rec.assert_not_awaited()


def _edit_cog(monkeypatch, before: dict, after: dict, error=None):
    from bot.cogs.admin import AdminCog

    day = datetime.date.today() + datetime.timedelta(days=5)
    eid = f"{day.isoformat()} Rave Night"
    old = make_event(page_id="uid-1", event_id=eid, date=day, **before)
    new = make_event(page_id="uid-1", event_id=eid, date=day, **after)
    ctx = make_mock_ctx(frozenset({1}))
    ctx.schedule_service = MagicMock()
    ctx.schedule_service.set_event_values = AsyncMock(return_value=new, side_effect=error)
    monkeypatch.setattr("bot.cogs.admin.db_events.list_events", AsyncMock(return_value=[old]))
    return AdminCog(ctx), ctx, _recorder(ctx), eid


async def test_edit_event_one_field_records_old_and_new(monkeypatch) -> None:
    cog, _, rec, eid = _edit_cog(monkeypatch, {"genre": "House"}, {"genre": "Techno"})
    await cog.edit_event.callback(
        cog, _inter(), eid, "Techno", None, None, None, name=None
    )
    rec.assert_awaited_once_with(
        ADMIN, "edit event", f"changed genre of {eid}", old="House", new="Techno"
    )


async def test_edit_event_several_fields_has_no_values(monkeypatch) -> None:
    cog, _, rec, eid = _edit_cog(
        monkeypatch, {"genre": "House"}, {"genre": "Techno", "location": "Club A"}
    )
    await cog.edit_event.callback(
        cog, _inter(), eid, "Techno", "Club A", None, None, name=None
    )
    rec.assert_awaited_once_with(ADMIN, "edit event", f"changed genre, location of {eid}")


async def test_edit_event_note_uses_the_field_name_note(monkeypatch) -> None:
    cog, _, rec, eid = _edit_cog(monkeypatch, {"notes": None}, {"notes": "Bring ID"})
    await cog.edit_event.callback(
        cog, _inter(), eid, None, None, "Bring ID", None, name=None
    )
    assert rec.await_args.args[2] == f"changed note of {eid}"
    assert rec.await_args.kwargs == {"new": "Bring ID"}


async def test_edit_event_no_change_or_error_records_nothing(monkeypatch) -> None:
    cog, _, rec, eid = _edit_cog(monkeypatch, {"genre": "House"}, {"genre": "House"})
    await cog.edit_event.callback(
        cog, _inter(), eid, "House", None, None, None, name=None
    )
    cog, _, rec2, eid = _edit_cog(
        monkeypatch, {}, {}, error=ValueError("too long")
    )
    await cog.edit_event.callback(
        cog, _inter(), eid, "x", None, None, None, name=None
    )
    await cog.edit_event.callback(
        cog, _inter(), eid, None, None, None, None, name=None
    )  # needs an option
    rec.assert_not_awaited()
    rec2.assert_not_awaited()


# --- cancel event --------------------------------------------------------------------


async def test_cancel_event_records_name_and_count() -> None:
    from bot.cogs.admin import _ConfirmCancelEvent

    _, ctx, _ = _cancel_event_cog()
    rec = _recorder(ctx)
    ctx.event_cancel_service.cancel_event = AsyncMock(
        return_value=CancelResult(True, "Canceled.", event_id="2026-11-28 Rave Night", count=3)
    )
    view = _ConfirmCancelEvent(
        ctx, ctx.event_cancel_service, "2026-11-28 rave night", 1, MagicMock()
    )
    await view.confirm.callback(_admin_click())
    rec.assert_awaited_once_with(
        ADMIN, "cancel event", "cancelled event 2026-11-28 Rave Night", count=3
    )


async def test_cancel_event_without_bookings_omits_the_count_and_refusal_records_nothing() -> None:
    from bot.cogs.admin import _ConfirmCancelEvent

    _, ctx, _ = _cancel_event_cog()
    rec = _recorder(ctx)
    view = _ConfirmCancelEvent(ctx, ctx.event_cancel_service, "E", 1, MagicMock())
    ctx.event_cancel_service.cancel_event = AsyncMock(
        return_value=CancelResult(True, "Canceled.", event_id="E")
    )
    await view.confirm.callback(_click())
    assert rec.await_args.kwargs == {}
    rec.reset_mock()
    ctx.event_cancel_service.cancel_event = AsyncMock(return_value=CancelResult(False, "No."))
    await _ConfirmCancelEvent(ctx, ctx.event_cancel_service, "E", 1, MagicMock()).confirm.callback(
        _click()
    )
    ctx.event_cancel_service.cancel_event = AsyncMock(side_effect=RuntimeError("x"))
    await _ConfirmCancelEvent(ctx, ctx.event_cancel_service, "E", 1, MagicMock()).confirm.callback(
        _click()
    )
    rec.assert_not_awaited()


# --- post lineup update --------------------------------------------------------------


async def test_post_lineup_update_records_once(monkeypatch) -> None:
    first = _lineup_event("E1", 3)
    cog, ctx = _lineup_cog(monkeypatch, [first])
    rec = _recorder(ctx)
    await cog.post_lineup_update.callback(cog, _inter(), None)
    rec.assert_awaited_once_with(ADMIN, "post lineup update", "posted the lineup update for E1")


async def test_post_lineup_update_failed_or_unavailable_records_nothing(monkeypatch) -> None:
    cog, ctx = _lineup_cog(monkeypatch, [_lineup_event("E1", 3)], post_ok=False)
    rec = _recorder(ctx)
    await cog.post_lineup_update.callback(cog, _inter(), None)
    await cog.post_lineup_update.callback(cog, _inter(), "nope")
    rec.assert_not_awaited()


# --- a failing recorder never changes the result --------------------------------------


async def test_a_failing_recorder_does_not_change_the_reply() -> None:
    cog, ctx = _dj_cog()
    ctx.record_history = AsyncMock(side_effect=RuntimeError("db down"))
    ctx.dj_admin_service.add_dj = AsyncMock(return_value=DjResult(True, "Added.", dj_name="M"))
    inter = _inter()
    await cog.dj_add.callback(cog, inter, "M", "twitch.tv/m", None, None, None, None)
    assert inter.followup.send.call_args.args[0] == "Added."
