"""/invite dj in the admin cog: history and the event list."""
import datetime
from unittest.mock import AsyncMock, MagicMock

from bot.cogs import admin
from bot.services.outreach import InviteResult
from tests.cogs.test_admin import make_mock_member
from tests.cogs.test_history_discord_djs_events import ADMIN, _dj_cog, _inter, _recorder
from tests.fake_events import fake_events
from tests.notion.factories import make_event, make_slot


def _cog(result: InviteResult):
    cog, ctx = _dj_cog()
    ctx.outreach_service = MagicMock()
    ctx.outreach_service.invite_dj = AsyncMock(return_value=result)
    return cog, ctx, _recorder(ctx)


async def test_an_invite_is_recorded_and_answered_privately() -> None:
    cog, ctx, rec = _cog(InviteResult("Sent.", "invited Nova to X"))
    inter = _inter()
    member = make_mock_member(user_id=42, display_name="Nova")
    await cog.invite_dj.callback(cog, inter, "X", member)
    rec.assert_awaited_once_with(ADMIN, "invite dj", "invited Nova to X")
    inter.followup.send.assert_awaited_once_with("Sent.", ephemeral=True)
    ctx.outreach_service.invite_dj.assert_awaited_once_with(
        "X", member, inter.author.display_name, ctx
    )


async def test_a_refused_invite_records_nothing() -> None:
    cog, _, rec = _cog(InviteResult("No."))
    await cog.invite_dj.callback(cog, _inter(), "X", make_mock_member(user_id=42))
    rec.assert_not_awaited()


async def test_only_events_with_open_slots_are_offered(monkeypatch) -> None:
    cog, _, _ = _cog(InviteResult(""))
    monkeypatch.setattr(admin, "_today", lambda: datetime.date(2026, 6, 1))
    full = make_event(
        event_id="2026-06-06 Full", page_id="a", date=datetime.date(2026, 6, 6), slot_count=1,
        slots=[make_slot(number=1, dj_page_id="p")],
    )
    free = make_event(
        event_id="2026-06-13 Free", page_id="b", date=datetime.date(2026, 6, 13), slot_count=2
    )
    fake_events.list_events = AsyncMock(return_value=[full, free])
    inter = _inter()
    assert await cog.invite_event_autocomplete(inter, "") == ["2026-06-13 Free"]
