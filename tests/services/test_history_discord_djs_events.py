"""Service results that carry what the Discord history entries need (task 4)."""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.services import dj_admin as mod
from tests.fake_events import fake_events
from tests.notion.factories import make_slot
from tests.services.test_dj_admin import ROW, _Patched, _png, _service
from tests.services.test_event_cancel import (
    ALPHA,
    BETA,
    EVENT_ID,
    Env,
    _event,
    _row,
)

pytestmark = pytest.mark.asyncio


async def test_add_result_carries_the_clean_name() -> None:
    service, _ = _service()
    with _Patched():
        result = await service.add_dj(admin_name="A", name=" Moon  beat ", link="twitch.tv/m")
    assert result.ok and result.dj_name == "Moon beat"


async def test_refused_add_has_no_name() -> None:
    service, _ = _service()
    with _Patched(dj_name_exists=AsyncMock(return_value=True)):
        result = await service.add_dj(admin_name="A", name="Moon", link="twitch.tv/m")
    assert not result.ok and result.dj_name is None and result.changes == ()


async def test_edit_result_lists_only_real_changes_with_old_and_new() -> None:
    service, _ = _service()
    row = {**ROW, "stream_url_backup": "https://b.example/x"}
    update = AsyncMock(return_value=True)
    with _Patched(get_dj_row=AsyncMock(return_value=row), update_dj_fields=update):
        result = await service.edit_dj(
            admin_name="A", dj_id=-1,
            fields={
                "name": "Moonbeat",  # same as before: not a change
                "link": "twitch.tv/new",
                "alt_link": "",
                "vrchat": "Mo",
            },
        )
    assert result.ok and result.dj_name == "Moonbeat"
    assert result.changes == (
        ("link", "https://twitch.tv/moon", "https://twitch.tv/new"),
        ("backup link", "https://b.example/x", None),
        ("VRChat name", None, "Mo"),
    )


async def test_edit_with_a_logo_reports_a_logo_change_without_values() -> None:
    service, _ = _service()
    with _Patched(
        get_dj_row=AsyncMock(return_value=ROW), update_dj_fields=AsyncMock(return_value=True)
    ):
        result = await service.edit_dj(admin_name="A", dj_id=-1, fields={}, logo=_png())
    assert result.ok and result.changes == (("logo", None, None),)


async def test_edit_that_changes_nothing_has_no_changes() -> None:
    service, _ = _service()
    with _Patched(
        get_dj_row=AsyncMock(return_value=ROW), update_dj_fields=AsyncMock(return_value=True)
    ):
        result = await service.edit_dj(
            admin_name="A", dj_id=-1, fields={"name": "Moonbeat", "link": "twitch.tv/moon"}
        )
    assert result.ok and result.changes == ()


async def test_delete_result_carries_name_and_cancelled_count() -> None:
    booking = MagicMock(cancel_slot_override=AsyncMock(return_value=(True, "")))
    service, _ = _service(admin_booking_service=booking)
    fake_events.list_events = AsyncMock(return_value=[MagicMock(page_id="p1", event_id="R")])
    locks = AsyncMock(return_value=[{"event_id": "p1", "slot_index": 0},
                                    {"event_id": "p1", "slot_index": 2}])
    with patch.object(mod, "get_dj_slot_locks", new=locks), patch.object(
        mod.db_mirror, "get", new=AsyncMock(return_value=None)
    ), patch.object(mod, "delete_dj", new=AsyncMock()), patch.object(
        mod, "get_dj_row", new=AsyncMock(return_value=ROW)
    ), patch.object(mod, "changed"):
        result = await service.delete_dj(admin_name="A", dj_id=-1)
    assert result.ok and result.dj_name == "Moonbeat" and result.count == 2


async def test_cancel_event_result_carries_name_and_emptied_slots(monkeypatch) -> None:
    event = _event(_row(1, ALPHA, "DJ Alpha"), make_slot(2), _row(3, BETA, "DJ Beta"),
                   make_slot(4))
    env = Env(monkeypatch, event, {0: ALPHA, 1: None, 2: BETA, 3: None})
    result = await env.svc.cancel_event("Max", EVENT_ID)
    assert result.ok and result.event_id == EVENT_ID and result.count == 2


async def test_cancel_event_without_bookings_counts_zero(monkeypatch) -> None:
    env = Env(monkeypatch, locks={0: None, 1: None, 2: None, 3: None})
    result = await env.svc.cancel_event("Max", EVENT_ID)
    assert result.ok and result.count == 0
