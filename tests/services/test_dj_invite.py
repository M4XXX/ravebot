"""/invite dj: an organizer sends one DJ the slot invite for one event."""
import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import disnake
import pytest

from bot.policy import BookingRules
from bot.services import outreach
from bot.services.outreach import OutreachService
from bot.ui import texts
from bot.ui.views import OutreachView
from tests.fake_events import fake_events
from tests.notion.factories import make_event, make_slot

DJ = 4242
TODAY = datetime.date(2026, 6, 1)


def _event(**kwargs):
    values = {
        "event_id": "2026-06-13 Rave Night", "page_id": "evt-1",
        "date": datetime.date(2026, 6, 13), "slot_count": 2, "slots": [],
    }
    return make_event(**{**values, **kwargs})


@pytest.fixture
def env(monkeypatch):
    contacts: dict[tuple[str, int], str] = {}

    async def claim(db, event_id, user_id):
        if (event_id, user_id) in contacts:
            return False
        contacts[(event_id, user_id)] = "sent"
        return True

    async def set_status(db, event_id, user_id, status):
        contacts[(event_id, user_id)] = status

    fakes = SimpleNamespace(
        upsert=AsyncMock(),
        last_contact=AsyncMock(),
        queue=AsyncMock(),
        dj=AsyncMock(return_value={"discord_user_id": DJ, "dj_name": "Nova"}),
        rules=AsyncMock(return_value=BookingRules()),
    )
    monkeypatch.setattr(outreach, "local_today", lambda: TODAY)
    monkeypatch.setattr(outreach, "claim_outreach_contact", claim)
    monkeypatch.setattr(outreach, "upsert_sequence", fakes.upsert)
    monkeypatch.setattr(outreach, "update_last_contact_at", fakes.last_contact)
    monkeypatch.setattr(outreach, "update_dj_last_contacted_at", fakes.queue)
    monkeypatch.setattr(outreach, "update_outreach_contact_status", set_status)
    monkeypatch.setattr(outreach, "get_dj_by_discord_id", fakes.dj)
    monkeypatch.setattr("bot.policy.current_rules", fakes.rules)
    fake_events.list_events = AsyncMock(return_value=[_event()])
    member = MagicMock()
    member.id = DJ
    member.display_name = "Nova"
    member.send = AsyncMock()
    ctx = MagicMock()
    service = OutreachService(bot=MagicMock(), db=MagicMock(), log_service=MagicMock())

    async def invite(event="2026-06-13 rave night"):
        return await service.invite_dj(event, member, "Boss", ctx)

    return SimpleNamespace(
        service=service, member=member, contacts=contacts, invite=invite, **vars(fakes)
    )


async def test_the_invite_is_sent_and_counts_as_asked_only(env) -> None:
    result = await env.invite()
    sent = env.member.send.await_args.kwargs
    assert isinstance(sent["view"], OutreachView) and sent["view"].invited_by == "Boss"
    assert sent["content"] == texts.invite_opener("Rave Night")
    assert env.contacts == {("evt-1", DJ): "sent"}
    env.upsert.assert_awaited_once()
    # The automatic queue and the next automatic invite stay as they were
    env.last_contact.assert_not_awaited()
    env.queue.assert_not_awaited()
    assert result.reply == texts.invite_sent("Nova", "2026-06-13 Rave Night")
    assert result.summary == "invited Nova to 2026-06-13 Rave Night"


async def test_a_dj_is_asked_only_once_per_event(env) -> None:
    env.contacts[("evt-1", DJ)] = "declined"
    result = await env.invite()
    assert result.reply == texts.invite_already_asked("Nova", "2026-06-13 Rave Night")
    assert result.summary is None
    env.member.send.assert_not_awaited()


@pytest.mark.parametrize(("error", "status"), [
    (disnake.Forbidden(MagicMock(status=403), "closed"), "unreachable"),
    (RuntimeError("boom"), "unreachable"),
])
async def test_an_undelivered_invite_still_counts_as_asked(env, error, status) -> None:
    env.member.send.side_effect = error
    result = await env.invite()
    assert env.contacts == {("evt-1", DJ): status}
    assert result.reply == texts.invite_not_delivered("Nova")
    assert result.summary == "invited Nova to 2026-06-13 Rave Night (DM not delivered)"


async def _refused(env, reply: str) -> None:
    result = await env.invite()
    assert (result.reply, result.summary) == (reply, None)
    assert not env.contacts
    env.member.send.assert_not_awaited()


async def test_someone_who_is_no_dj_is_refused(env) -> None:
    env.dj.return_value = None
    await _refused(env, texts.invite_not_a_dj("Nova"))


@pytest.mark.parametrize("events", [
    [],
    [_event(status="Canceled")],
    [_event(date=datetime.date(2026, 5, 1))],
])
async def test_a_missing_or_finished_event_is_refused(env, events) -> None:
    fake_events.list_events = AsyncMock(return_value=events)
    await _refused(env, texts.INVITE_NO_EVENT)


async def test_a_full_event_is_refused(env) -> None:
    slots = [make_slot(number=n, dj_page_id=f"p{n}", discord_id=n) for n in (1, 2)]
    fake_events.list_events = AsyncMock(return_value=[_event(slots=slots)])
    await _refused(env, texts.invite_event_full("2026-06-13 Rave Night"))


async def test_a_dj_who_already_plays_there_is_refused(env) -> None:
    slots = [make_slot(number=1, dj_page_id="p", discord_id=DJ)]
    fake_events.list_events = AsyncMock(return_value=[_event(slots=slots)])
    await _refused(env, texts.invite_already_playing("Nova", "2026-06-13 Rave Night"))


async def test_a_dj_at_the_slot_limit_is_refused(env, monkeypatch) -> None:
    monkeypatch.setattr("bot.policy.at_slot_limit", lambda *args: True)
    await _refused(env, texts.invite_at_limit("Nova"))


# --- the answer goes to the log channel ----------------------------------------------


def _view(invited_by: str | None):
    ctx = MagicMock()
    ctx.db = None
    ctx.log_service.log_notice = AsyncMock()
    ctx.log_service.post_error = AsyncMock()
    ctx.get_user_lock.return_value.locked.return_value = False
    ctx.get_user_lock.return_value.acquire = AsyncMock()
    return ctx, OutreachView(
        ctx=ctx, event=_event(), discord_user_id=DJ, invited_by=invited_by, dj_name="Nova"
    )


def _click():
    inter = MagicMock()
    inter.author.id = DJ
    inter.response.send_message = AsyncMock()
    inter.response.defer = AsyncMock()
    inter.followup.send = AsyncMock()
    return inter


def _logged(ctx, answer: str) -> None:
    ctx.log_service.log_notice.assert_awaited_once_with(
        texts.LOG_INVITE_TITLE,
        texts.log_invite_answer("Nova", "2026-06-13 Rave Night", "Boss", answer),
    )


async def test_declining_a_manual_invite_is_logged(monkeypatch) -> None:
    ctx, view = _view("Boss")
    await view.decline.callback(_click())
    _logged(ctx, "declined")


async def test_accepting_a_manual_invite_is_logged() -> None:
    ctx, view = _view("Boss")
    await view.accept.callback(_click())
    _logged(ctx, "accepted")


async def test_an_unanswered_manual_invite_is_logged_without_an_error() -> None:
    ctx, view = _view("Boss")
    await view.on_timeout()
    _logged(ctx, "no answer")
    ctx.log_service.post_error.assert_not_awaited()


async def test_automatic_invites_log_no_answer_notice() -> None:
    ctx, view = _view(None)
    await view.decline.callback(_click())
    ctx.log_service.log_notice.assert_not_awaited()
