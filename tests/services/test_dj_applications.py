"""Tests for bot/services/dj_applications.py: apply, review decisions, clearing, the Apply
message and the sweep."""
import asyncio
import dataclasses
import datetime
import itertools
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import disnake
import pytest

from bot.db import config as db_config
from bot.db import dj_applications as db_apps
from bot.db.dj_applications import Application
from bot.services import activation, roles
from bot.services.dj_applications import DjApplicationService
from bot.services.dj_apply_settings import CLEAR_RIGHT, REVIEW_RIGHT
from bot.ui import texts
from tests.conftest import make_real_ctx

GUILD = 4242
MGMT = 500
APPLY = 700
OTHER_APPLY = 701
ADMIN = 1
ADMIN2 = 2
STRANGER = 99
APPLICANT = 50

_ids = itertools.count(1000)


def _not_found() -> disnake.NotFound:
    return disnake.NotFound(MagicMock(status=404, reason="gone"), "Unknown Message")


def _forbidden() -> disnake.Forbidden:
    return disnake.Forbidden(MagicMock(status=403, reason="x"), "Missing Permissions")


# --- fakes -----------------------------------------------------------------------------


class FakeMessage:
    def __init__(self, channel: "FakeChannel", kwargs: dict) -> None:
        self.id = next(_ids)
        self.channel = channel
        self.kwargs = kwargs
        self.edits: list[dict] = []

    async def edit(self, **kwargs) -> None:
        if self.id in self.channel.deleted:
            raise _not_found()
        self.edits.append(kwargs)

    async def delete(self) -> None:
        if self.id in self.channel.deleted:
            raise _not_found()
        self.channel.deleted.add(self.id)

    @property
    def last(self) -> dict:
        return self.edits[-1] if self.edits else self.kwargs


class _Gone:
    async def edit(self, **kwargs) -> None:
        raise _not_found()

    async def delete(self) -> None:
        raise _not_found()


class FakeChannel:
    def __init__(self, channel_id: int) -> None:
        self.id = channel_id
        self.messages: dict[int, FakeMessage] = {}
        self.sent: list[FakeMessage] = []
        self.deleted: set[int] = set()
        self.send_error: Exception | None = None

    async def fetch_message(self, message_id: int) -> FakeMessage:
        if message_id in self.deleted or message_id not in self.messages:
            raise _not_found()
        return self.messages[message_id]

    async def send(self, **kwargs) -> FakeMessage:
        if self.send_error is not None:
            raise self.send_error
        msg = FakeMessage(self, kwargs)
        self.messages[msg.id] = msg
        self.sent.append(msg)
        return msg

    def get_partial_message(self, message_id: int):
        if message_id in self.deleted:
            return _Gone()
        return self.messages.get(message_id) or _Gone()

    @property
    def alive(self) -> list[FakeMessage]:
        return [m for m in self.sent if m.id not in self.deleted]


class FakeMember:
    def __init__(self, user_id: int, guild: "FakeGuild", name: str = "Applicant") -> None:
        self.id = user_id
        self.guild = guild
        self.display_name = name
        self.roles: list = []
        self.add_error: Exception | None = None
        self.add_calls: list[str] = []
        self.on_add = None  # runs while Discord gives the role

    async def add_roles(self, role, reason: str | None = None) -> None:
        self.add_calls.append(reason or "")
        await asyncio.sleep(0)  # Discord round trip: a parallel decision may run now
        if self.on_add is not None:
            self.on_add()
        if self.add_error is not None:
            raise self.add_error
        self.roles.append(role)


class FakeGuild:
    def __init__(self) -> None:
        self.id = GUILD
        self.members: dict[int, FakeMember] = {}
        self.chunked = True

    def get_member(self, user_id: int):
        return self.members.get(user_id)

    async def fetch_member(self, user_id: int):
        if user_id not in self.members:
            raise _not_found()
        return self.members[user_id]


class FakeRepo:
    """In-memory dj_applications with the partial unique index (one open or declined row)."""

    def __init__(self) -> None:
        self.rows: dict[int, dict] = {}
        self._next = itertools.count(1)
        self.slow_check = False

    def _app(self, row: dict) -> Application:
        return Application(**row)

    def _active(self, guild_id: int, user_id: int) -> dict | None:
        return next(
            (
                r
                for r in self.rows.values()
                if r["guild_id"] == guild_id
                and r["user_id"] == user_id
                and r["status"] in ("open", "declined")
            ),
            None,
        )

    def add(
        self, user_id: int, status: str = "open", message: tuple | None = None,
        answers: dict | None = None,
    ) -> int:
        app_id = next(self._next)
        self.rows[app_id] = dict(
            id=app_id, guild_id=GUILD, user_id=user_id, status=status,
            review_channel_id=message[0] if message else None,
            review_message_id=message[1] if message else None,
            decided_by=None, created_at=datetime.datetime(2026, 12, 5),
            answers=answers or {},
        )
        return app_id

    def status(self, app_id: int) -> str:
        return self.rows[app_id]["status"]

    def of(self, user_id: int) -> list[dict]:
        return [r for r in self.rows.values() if r["user_id"] == user_id]

    def patch(self, monkeypatch) -> None:
        repo = self

        async def open_application(pool, guild_id, user_id, answers=None):
            existing = repo._active(guild_id, user_id)
            if existing is not None:
                return repo._app(existing), False
            app_id = repo.add(user_id, answers=answers)
            return repo._app(repo.rows[app_id]), True

        async def get(pool, application_id):
            row = repo.rows.get(application_id)
            return None if row is None else repo._app(row)

        async def by_message(pool, message_id):
            rows = [r for r in repo.rows.values() if r["review_message_id"] == message_id]
            return repo._app(rows[-1]) if rows else None

        async def active_for(pool, guild_id, user_id):
            row = repo._active(guild_id, user_id)
            if repo.slow_check:
                await asyncio.sleep(0)  # lets a parallel press pass the same check
            return None if row is None else repo._app(row)

        async def set_review_message(pool, application_id, channel_id, message_id):
            repo.rows[application_id]["review_channel_id"] = channel_id
            repo.rows[application_id]["review_message_id"] = message_id

        async def decide(pool, application_id, status, admin_id):
            row = repo.rows[application_id]
            if row["status"] != "open":
                return False
            row["status"] = status
            row["decided_by"] = admin_id
            return True

        async def close(pool, application_id, from_status):
            row = repo.rows[application_id]
            if row["status"] != from_status:
                return False
            row["status"] = "closed"
            return True

        async def list_open(pool, guild_id):
            return [repo._app(r) for r in repo.rows.values() if r["status"] == "open"]

        async def list_declined(pool, guild_id):
            return [repo._app(r) for r in repo.rows.values() if r["status"] == "declined"]

        for name, fn in {
            "open_application": open_application, "get": get, "by_message": by_message,
            "active_for": active_for, "set_review_message": set_review_message,
            "decide": decide, "close": close, "list_open": list_open,
            "list_declined": list_declined,
        }.items():
            monkeypatch.setattr(db_apps, name, fn)


class Env:
    def __init__(self, monkeypatch) -> None:
        self.repo = FakeRepo()
        self.repo.patch(monkeypatch)
        self.channels = {c: FakeChannel(c) for c in (MGMT, APPLY, OTHER_APPLY)}
        self.config: dict[str, str] = {
            "management_channel": str(MGMT),
            "dj_apply_enabled": "true",
            "dj_apply_channel": str(APPLY),
        }
        self.guild = FakeGuild()
        self.role = SimpleNamespace(id=900, name="DJ")
        self.role_set = True
        self.admins = {ADMIN, ADMIN2}
        self.rights_off: set[tuple[int, str]] = set()
        self.active = True

        async def get_value(pool, guild_id, key):
            return self.config.get(key)

        async def set_value(pool, guild_id, key, value):
            self.config[key] = value

        async def delete_value(pool, guild_id, key):
            self.config.pop(key, None)

        async def get_dj_role(db, guild):
            return self.role if self.role_set else None

        async def bot_is_active(bot, db):
            return self.active

        monkeypatch.setattr(db_config, "get_value", get_value)
        monkeypatch.setattr(db_config, "set_value", set_value)
        monkeypatch.setattr(db_config, "delete_value", delete_value)
        monkeypatch.setattr(roles, "get_dj_role", get_dj_role)
        monkeypatch.setattr(activation, "bot_is_active", bot_is_active)

        self.ctx = make_real_ctx(db=MagicMock())
        self.ctx.is_admin = lambda uid: uid in self.admins
        self.ctx.can = lambda uid, key: uid in self.admins and (uid, key) not in self.rights_off
        self.ctx.log_service = SimpleNamespace(log_attention=AsyncMock(), log_notice=AsyncMock())
        self.bot = MagicMock()
        self.bot.guilds = [self.guild]
        self.bot.get_channel = lambda cid: self.channels.get(cid)
        self.bot.is_ready = lambda: True
        self.bot.fetch_channel = AsyncMock(side_effect=_not_found())
        self.review_view = object()
        self.apply_view = object()
        self.clear_view = object()
        self.service = DjApplicationService(
            self.ctx, self.bot, self.review_view, self.apply_view, self.clear_view
        )

    def member(self, user_id: int = APPLICANT, name: str = "Applicant") -> FakeMember:
        member = FakeMember(user_id, self.guild, name)
        self.guild.members[user_id] = member
        return member

    @property
    def reviews(self) -> list[FakeMessage]:
        return self.channels[MGMT].alive


@pytest.fixture
def env(monkeypatch) -> Env:
    return Env(monkeypatch)


async def _applied(env) -> tuple[FakeMember, FakeMessage]:
    member = env.member()
    assert await env.service.apply(member) == texts.DJ_APPLY_IN_REVIEW
    return member, env.reviews[0]


# --- apply -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"dj_apply_enabled": "false"},
        {"dj_apply_enabled": None},
        {"dj_apply_channel": None},
        {"management_channel": None},
    ],
)
async def test_apply_unavailable_when_off_or_settings_missing(env, change) -> None:
    for key, value in change.items():
        if value is None:
            env.config.pop(key, None)
        else:
            env.config[key] = value
    assert await env.service.apply(env.member()) == texts.DJ_APPLY_UNAVAILABLE
    assert env.repo.rows == {} and env.reviews == []


async def test_apply_unavailable_without_dj_role(env) -> None:
    env.role_set = False
    assert await env.service.apply(env.member()) == texts.DJ_APPLY_UNAVAILABLE


async def test_review_off_needs_no_management_channel(env) -> None:
    env.config.pop("management_channel")
    env.config["dj_apply_review"] = "false"
    member = env.member()
    assert await env.service.apply(member) == texts.DJ_APPLY_ROLE_GIVEN
    assert env.role in member.roles


async def test_apply_unavailable_checked_before_the_role(env) -> None:
    env.config["dj_apply_enabled"] = "false"
    member = env.member()
    member.roles.append(env.role)
    assert await env.service.apply(member) == texts.DJ_APPLY_UNAVAILABLE


async def test_apply_already_dj(env) -> None:
    member = env.member()
    member.roles.append(env.role)
    assert await env.service.apply(member) == texts.DJ_APPLY_ALREADY_DJ
    assert env.repo.rows == {} and env.reviews == []


async def test_already_dj_closes_a_stale_open_row(env) -> None:
    member, review = await _applied(env)
    member.roles.append(env.role)  # given by hand
    assert await env.service.apply(member) == texts.DJ_APPLY_ALREADY_DJ
    assert [r["status"] for r in env.repo.of(APPLICANT)] == ["closed"]
    assert texts.DJ_REVIEW_STATUS_ALREADY_DJ in review.last["content"]
    assert review.last["view"] is None


async def test_declined_member_gets_the_declined_reply(env) -> None:
    member = env.member()
    env.repo.add(APPLICANT, "declined")
    assert await env.service.apply(member) == texts.DJ_APPLY_DECLINED
    assert env.reviews == []


async def test_declined_wins_over_review_off(env) -> None:
    env.config["dj_apply_review"] = "false"
    member = env.member()
    env.repo.add(APPLICANT, "declined")
    assert await env.service.apply(member) == texts.DJ_APPLY_DECLINED
    assert member.roles == []


async def test_review_on_opens_and_posts_one_review(env) -> None:
    member, review = await _applied(env)
    assert [r["status"] for r in env.repo.of(APPLICANT)] == ["open"]
    row = env.repo.of(APPLICANT)[0]
    assert (row["review_channel_id"], row["review_message_id"]) == (MGMT, review.id)
    assert review.kwargs["view"] is env.review_view
    assert review.kwargs["allowed_mentions"].users is False
    assert f"<@{APPLICANT}>" in review.kwargs["content"]
    assert "Applicant" in review.kwargs["content"]
    assert member.roles == []


async def test_repeated_apply_posts_one_review(env) -> None:
    member, _ = await _applied(env)
    assert await env.service.apply(member) == texts.DJ_APPLY_IN_REVIEW
    assert await env.service.apply(member) == texts.DJ_APPLY_IN_REVIEW
    assert len(env.reviews) == 1 and len(env.repo.of(APPLICANT)) == 1


async def test_parallel_apply_posts_one_review(env) -> None:
    """Both presses pass the check; the unique index (created False) decides."""
    env.repo.slow_check = True
    member = env.member()
    replies = await asyncio.gather(*(env.service.apply(member) for _ in range(3)))
    assert replies == [texts.DJ_APPLY_IN_REVIEW] * 3
    assert len(env.reviews) == 1 and len(env.repo.of(APPLICANT)) == 1


async def test_review_off_grants_the_role_and_logs_once(env) -> None:
    env.config["dj_apply_review"] = "false"
    member = env.member()
    assert await env.service.apply(member) == texts.DJ_APPLY_ROLE_GIVEN
    assert await env.service.apply(member) == texts.DJ_APPLY_ALREADY_DJ
    assert member.roles == [env.role]
    env.ctx.log_service.log_notice.assert_awaited_once_with(
        texts.LOG_DJ_APPLY_TITLE, texts.log_dj_apply_granted(APPLICANT)
    )
    assert env.repo.rows == {} and env.reviews == []


async def test_review_off_role_failure_is_logged(env) -> None:
    env.config["dj_apply_review"] = "false"
    member = env.member()
    member.add_error = _forbidden()
    assert await env.service.apply(member) == texts.DJ_APPLY_ROLE_FAILED
    env.ctx.log_service.log_attention.assert_awaited_once()
    env.ctx.log_service.log_notice.assert_not_awaited()


async def test_review_off_role_failure_is_logged_once_until_a_grant_works(env) -> None:
    env.config["dj_apply_review"] = "false"
    log = env.ctx.log_service.log_attention
    first, second, third = env.member(1, "A"), env.member(2, "B"), env.member(3, "C")
    first.add_error = second.add_error = third.add_error = _forbidden()
    assert await env.service.apply(first) == texts.DJ_APPLY_ROLE_FAILED
    assert await env.service.apply(second) == texts.DJ_APPLY_ROLE_FAILED
    assert log.await_count == 1
    third.add_error = None
    assert await env.service.apply(third) == texts.DJ_APPLY_ROLE_GIVEN
    assert await env.service.apply(first) == texts.DJ_APPLY_ROLE_FAILED
    assert log.await_count == 2


async def test_open_application_stays_reviewable_after_review_is_switched_off(env) -> None:
    member, review = await _applied(env)
    env.config["dj_apply_review"] = "false"
    assert await env.service.apply(member) == texts.DJ_APPLY_IN_REVIEW
    assert member.roles == []
    assert await env.service.decide(review.id, ADMIN, True) == texts.dj_review_accepted_reply(
        APPLICANT
    )


async def test_a_failed_review_post_leaves_the_row_open_and_reconcile_posts_it(env) -> None:
    env.channels[MGMT].send_error = RuntimeError("boom")
    member = env.member()
    assert await env.service.apply(member) == texts.DJ_APPLY_IN_REVIEW
    assert env.repo.status(env.repo.of(APPLICANT)[0]["id"]) == "open"
    env.channels[MGMT].send_error = None
    await env.service.reconcile()
    assert len(env.reviews) == 1


async def test_apply_while_idle_or_in_maintenance(env) -> None:
    member = env.member()
    env.active = False
    assert await env.service.apply(member) == texts.DJ_APPLY_IDLE
    env.active = True
    env.ctx.maintenance = "busy"
    assert await env.service.apply(member) == texts.MAINTENANCE
    assert env.repo.rows == {}


async def test_apply_never_raises(env, monkeypatch) -> None:
    async def broken(*args):
        raise RuntimeError("db down")

    monkeypatch.setattr(db_apps, "active_for", broken)
    assert await env.service.apply(env.member()) == texts.DJ_APPLY_FAILED


# --- decide ----------------------------------------------------------------------------


async def test_accept_grants_the_role_and_approves(env) -> None:
    member, review = await _applied(env)
    reply = await env.service.decide(review.id, ADMIN, True)
    assert reply == texts.dj_review_accepted_reply(APPLICANT)
    assert member.roles == [env.role]
    row = env.repo.of(APPLICANT)[0]
    assert row["status"] == "approved" and row["decided_by"] == ADMIN
    assert texts.dj_review_accepted(ADMIN) in review.last["content"]
    assert review.last["view"] is None
    assert review.last["allowed_mentions"].users is False


async def test_decline_blocks_a_later_apply(env) -> None:
    member, review = await _applied(env)
    assert await env.service.decide(review.id, ADMIN, False) == texts.DJ_REVIEW_DECLINED_REPLY
    assert member.roles == []
    assert texts.dj_review_declined(ADMIN) in review.last["content"]
    assert review.last["view"] is env.clear_view
    assert await env.service.apply(member) == texts.DJ_APPLY_DECLINED
    assert len(env.reviews) == 1


async def test_declined_review_gets_the_clear_view(env) -> None:
    _, review = await _applied(env)
    await env.service.decide(review.id, ADMIN, False)
    assert review.edits[-1]["view"] is env.clear_view
    assert env.clear_view is not None


def test_clear_view_is_required(env) -> None:
    with pytest.raises(TypeError):
        DjApplicationService(env.ctx, env.bot, env.review_view, env.apply_view)  # type: ignore[call-arg]


async def test_accept_reports_already_dj_when_the_row_closed_meanwhile(env) -> None:
    member, review = await _applied(env)
    app_id = env.repo.of(APPLICANT)[0]["id"]

    def closed_by_a_press() -> None:
        env.repo.rows[app_id]["status"] = "closed"

    member.on_add = closed_by_a_press
    assert await env.service.decide(review.id, ADMIN, True) == texts.DJ_REVIEW_ALREADY_DJ_REPLY


async def test_own_application_is_refused(env) -> None:
    env.admins.add(APPLICANT)
    member, review = await _applied(env)
    assert await env.service.decide(review.id, APPLICANT, True) == texts.DJ_REVIEW_OWN
    assert await env.service.decide(review.id, APPLICANT, False) == texts.DJ_REVIEW_OWN
    assert env.repo.of(APPLICANT)[0]["status"] == "open" and member.roles == []


async def test_blocked_admin_and_stranger_are_refused(env) -> None:
    member, review = await _applied(env)
    env.rights_off.add((ADMIN, REVIEW_RIGHT))
    assert await env.service.decide(review.id, ADMIN, True) == texts.RIGHT_DENIED
    assert await env.service.decide(review.id, STRANGER, True) == texts.DJ_REVIEW_ADMINS_ONLY
    assert env.repo.of(APPLICANT)[0]["status"] == "open" and member.roles == []


async def test_second_decision_is_already_decided(env) -> None:
    _, review = await _applied(env)
    await env.service.decide(review.id, ADMIN, False)
    assert await env.service.decide(review.id, ADMIN2, True) == texts.DJ_REVIEW_ALREADY_DECIDED
    assert env.repo.of(APPLICANT)[0]["status"] == "declined"


async def test_parallel_accept_and_decline_decide_once(env) -> None:
    member, review = await _applied(env)
    replies = await asyncio.gather(
        env.service.decide(review.id, ADMIN, True), env.service.decide(review.id, ADMIN2, False)
    )
    assert replies[1] == texts.DJ_REVIEW_ALREADY_DECIDED
    assert env.repo.of(APPLICANT)[0]["status"] == "approved" and member.roles == [env.role]


async def test_forbidden_role_keeps_the_application_open_and_logs(env) -> None:
    member, review = await _applied(env)
    member.add_error = _forbidden()
    assert await env.service.decide(review.id, ADMIN, True) == texts.DJ_REVIEW_ROLE_FAILED_REPLY
    assert env.repo.of(APPLICANT)[0]["status"] == "open"
    assert texts.dj_review_role_failed(texts.DJ_ROLE_FORBIDDEN) in review.last["content"]
    assert review.last["view"] is env.review_view
    env.ctx.log_service.log_attention.assert_awaited_once()
    member.add_error = None
    await env.service.decide(review.id, ADMIN, True)
    assert env.repo.of(APPLICANT)[0]["status"] == "approved"


async def test_accept_without_dj_role_setting_keeps_it_open(env) -> None:
    _, review = await _applied(env)
    env.role_set = False
    assert await env.service.decide(review.id, ADMIN, True) == texts.DJ_REVIEW_ROLE_FAILED_REPLY
    assert env.repo.of(APPLICANT)[0]["status"] == "open"


async def test_accept_after_the_applicant_left_closes(env) -> None:
    _, review = await _applied(env)
    del env.guild.members[APPLICANT]
    assert await env.service.decide(review.id, ADMIN, True) == texts.DJ_REVIEW_LEFT_REPLY
    assert env.repo.of(APPLICANT)[0]["status"] == "closed"
    assert texts.DJ_REVIEW_STATUS_LEFT in review.last["content"]


async def test_accept_when_the_role_was_given_by_hand_closes(env) -> None:
    member, review = await _applied(env)
    member.roles.append(env.role)
    assert await env.service.decide(review.id, ADMIN, True) == texts.DJ_REVIEW_ALREADY_DJ_REPLY
    assert env.repo.of(APPLICANT)[0]["status"] == "closed" and member.add_calls == []


async def test_decide_unknown_message_and_maintenance(env) -> None:
    assert await env.service.decide(12345, ADMIN, True) == texts.DJ_REVIEW_UNKNOWN
    env.ctx.maintenance = "busy"
    assert await env.service.decide(12345, ADMIN, True) == texts.MAINTENANCE


async def test_decide_works_when_the_review_message_is_gone(env) -> None:
    member, review = await _applied(env)
    env.channels[MGMT].deleted.add(review.id)
    assert await env.service.decide(review.id, ADMIN, True) == texts.dj_review_accepted_reply(
        APPLICANT
    )
    assert member.roles == [env.role]


# --- clear -----------------------------------------------------------------------------


async def test_clear_frees_the_member(env) -> None:
    member, review = await _applied(env)
    await env.service.decide(review.id, ADMIN, False)
    assert await env.service.clear(review.id, ADMIN2) == texts.DJ_REVIEW_CLEARED_REPLY
    assert env.repo.of(APPLICANT)[0]["status"] == "closed"
    assert texts.dj_review_cleared(ADMIN2) in review.last["content"]
    assert review.last["view"] is None
    assert await env.service.apply(member) == texts.DJ_APPLY_IN_REVIEW
    assert len(env.reviews) == 2


async def test_clear_needs_the_clear_right_and_a_decline(env) -> None:
    _, review = await _applied(env)
    assert await env.service.clear(review.id, ADMIN) == texts.DJ_REVIEW_NOT_DECLINED
    await env.service.decide(review.id, ADMIN, False)
    env.rights_off.add((ADMIN2, CLEAR_RIGHT))
    assert await env.service.clear(review.id, ADMIN2) == texts.RIGHT_DENIED
    assert await env.service.clear(review.id, STRANGER) == texts.DJ_REVIEW_ADMINS_ONLY
    assert env.repo.of(APPLICANT)[0]["status"] == "declined"


async def test_applicant_cannot_clear_their_own_decline(env) -> None:
    env.admins.add(APPLICANT)
    _, review = await _applied(env)
    await env.service.decide(review.id, ADMIN, False)
    assert await env.service.clear(review.id, APPLICANT) == texts.DJ_REVIEW_OWN_CLEAR
    assert env.repo.of(APPLICANT)[0]["status"] == "declined"


async def test_clear_by_id(env) -> None:
    _, review = await _applied(env)
    await env.service.decide(review.id, ADMIN, False)
    app_id = env.repo.of(APPLICANT)[0]["id"]
    env.rights_off.add((ADMIN2, CLEAR_RIGHT))
    assert await env.service.clear_by_id(app_id, ADMIN2) == texts.RIGHT_DENIED
    assert await env.service.clear_by_id(app_id, ADMIN) == texts.DJ_REVIEW_CLEARED_REPLY
    assert env.repo.status(app_id) == "closed"
    assert await env.service.clear_by_id(app_id, ADMIN) == texts.DJ_REVIEW_NOT_DECLINED
    assert await env.service.clear_by_id(999, ADMIN) == texts.DJ_REVIEW_UNKNOWN


async def test_clear_from_page_needs_no_right_and_logs(env) -> None:
    _, review = await _applied(env)
    await env.service.decide(review.id, ADMIN, False)
    app_id = env.repo.of(APPLICANT)[0]["id"]
    env.ctx.can = lambda uid, key: False
    assert await env.service.clear_from_page(app_id) == texts.DJ_REVIEW_CLEARED_REPLY
    assert env.repo.status(app_id) == "closed"
    assert texts.dj_review_cleared(None) in review.last["content"]
    env.ctx.log_service.log_notice.assert_awaited_once_with(
        texts.LOG_DJ_APPLY_TITLE, texts.log_dj_apply_cleared(APPLICANT)
    )
    assert await env.service.clear_from_page(app_id) == texts.DJ_REVIEW_NOT_DECLINED
    env.ctx.maintenance = "busy"
    assert await env.service.clear_from_page(app_id) == texts.MAINTENANCE


# --- member left -----------------------------------------------------------------------


async def test_member_left_closes_only_an_open_application(env) -> None:
    member, review = await _applied(env)
    await env.service.member_left(member)
    assert env.repo.of(APPLICANT)[0]["status"] == "closed"
    assert texts.DJ_REVIEW_STATUS_LEFT in review.last["content"]
    assert review.last["view"] is None

    other = env.member(ADMIN2 + 100, "Other")
    declined = env.repo.add(other.id, "declined")
    await env.service.member_left(other)
    assert env.repo.status(declined) == "declined"


async def test_member_left_without_application_does_nothing(env) -> None:
    await env.service.member_left(env.member())
    assert env.repo.rows == {}


# --- Apply message ---------------------------------------------------------------------


async def test_sync_creates_the_apply_message(env) -> None:
    await env.service.sync_apply_message()
    [msg] = env.channels[APPLY].alive
    assert msg.kwargs["view"] is env.apply_view
    assert env.config["dj_apply_message"] == f"{APPLY}:{msg.id}"
    await env.service.sync_apply_message()
    assert len(env.channels[APPLY].sent) == 1


async def test_sync_recreates_a_deleted_apply_message(env) -> None:
    await env.service.sync_apply_message()
    first = env.channels[APPLY].sent[0]
    env.channels[APPLY].deleted.add(first.id)
    await env.service.sync_apply_message()
    [msg] = env.channels[APPLY].alive
    assert msg.id != first.id
    assert env.config["dj_apply_message"] == f"{APPLY}:{msg.id}"


async def test_sync_moves_the_message_when_the_channel_changes(env) -> None:
    await env.service.sync_apply_message()
    env.config["dj_apply_channel"] = str(OTHER_APPLY)
    await env.service.sync_apply_message()
    assert env.channels[APPLY].alive == []
    [msg] = env.channels[OTHER_APPLY].alive
    assert env.config["dj_apply_message"] == f"{OTHER_APPLY}:{msg.id}"


@pytest.mark.parametrize("how", ["disabled", "no role", "no management channel", "idle"])
async def test_sync_removes_the_message(env, how) -> None:
    await env.service.sync_apply_message()
    if how == "disabled":
        env.config["dj_apply_enabled"] = "false"
    elif how == "no role":
        env.role_set = False
    elif how == "no management channel":
        env.config.pop("management_channel")
    else:
        env.active = False
    await env.service.sync_apply_message()
    assert env.channels[APPLY].alive == []
    assert "dj_apply_message" not in env.config


async def test_sync_without_management_channel_is_fine_when_review_is_off(env) -> None:
    env.config.pop("management_channel")
    env.config["dj_apply_review"] = "false"
    await env.service.sync_apply_message()
    assert len(env.channels[APPLY].alive) == 1


async def test_sync_never_raises(env) -> None:
    env.channels[APPLY].send_error = _forbidden()
    await env.service.sync_apply_message()
    assert "dj_apply_message" not in env.config
    env.ctx.log_service.log_attention.assert_awaited_once()
    await env.service.sync_apply_message()
    env.ctx.log_service.log_attention.assert_awaited_once()  # reported once


async def test_deleted_apply_message_event_recreates_it(env) -> None:
    await env.service.sync_apply_message()
    first = env.channels[APPLY].sent[0]
    env.channels[APPLY].deleted.add(first.id)
    await env.service.on_messages_deleted(APPLY, [first.id])
    assert len(env.channels[APPLY].alive) == 1


async def test_deleted_review_event_reposts_it(env) -> None:
    _, review = await _applied(env)
    env.channels[MGMT].deleted.add(review.id)
    await env.service.on_messages_deleted(MGMT, [123, review.id])  # bulk form
    assert len(env.reviews) == 1 and env.reviews[0].id != review.id


async def test_deletes_in_other_channels_are_ignored(env, monkeypatch) -> None:
    await env.service.sync_apply_message()
    first = env.channels[APPLY].sent[0]
    env.channels[APPLY].deleted.add(first.id)
    lookups = []

    async def by_message(pool, message_id):
        lookups.append(message_id)

    monkeypatch.setattr(db_apps, "by_message", by_message)
    await env.service.on_messages_deleted(12345, [first.id])
    assert lookups == [] and env.channels[APPLY].alive == []


# --- reconcile -------------------------------------------------------------------------


async def test_reconcile_reposts_a_missing_review_and_is_idempotent(env) -> None:
    _, review = await _applied(env)
    env.channels[MGMT].deleted.add(review.id)
    await env.service.reconcile()
    await env.service.reconcile()
    [new] = env.reviews
    assert new.id != review.id
    assert env.repo.of(APPLICANT)[0]["review_message_id"] == new.id


async def test_reconcile_posts_rows_without_a_message(env) -> None:
    env.member()
    env.repo.add(APPLICANT)
    await env.service.reconcile()
    await env.service.reconcile()
    assert len(env.reviews) == 1


async def test_reconcile_closes_open_rows_of_members_who_left(env) -> None:
    _, review = await _applied(env)
    gone = env.repo.add(STRANGER, "declined")
    del env.guild.members[APPLICANT]
    await env.service.reconcile()
    assert env.repo.of(APPLICANT)[0]["status"] == "closed"
    assert texts.DJ_REVIEW_STATUS_LEFT in review.last["content"]
    assert env.repo.status(gone) == "declined"  # a decline stays (spec call 9)


async def test_reconcile_keeps_rows_while_the_member_cache_is_not_ready(env) -> None:
    _, review = await _applied(env)
    del env.guild.members[APPLICANT]
    env.guild.chunked = False
    await env.service.reconcile()
    assert env.repo.of(APPLICANT)[0]["status"] == "open"


async def test_reconcile_closes_rows_of_members_who_got_the_role_by_hand(env) -> None:
    member, review = await _applied(env)
    member.roles.append(env.role)
    await env.service.reconcile()
    assert env.repo.of(APPLICANT)[0]["status"] == "closed"
    assert texts.DJ_REVIEW_STATUS_ALREADY_DJ in review.last["content"]


async def test_reconcile_never_raises(env, monkeypatch) -> None:
    async def broken(*args):
        raise RuntimeError("db down")

    monkeypatch.setattr(db_apps, "list_open", broken)
    await env.service.reconcile()


def test_context_has_the_service_field() -> None:
    ctx = make_real_ctx()
    assert ctx.dj_application_service is None  # type: ignore[attr-defined]
    assert any(f.name == "dj_application_service" for f in dataclasses.fields(ctx))  # type: ignore[arg-type]


async def test_raw_delete_listeners_forward_to_on_messages_deleted(env) -> None:
    env.service.on_messages_deleted = AsyncMock()
    await env.service.on_raw_message_delete(SimpleNamespace(channel_id=7, message_id=9))
    env.service.on_messages_deleted.assert_awaited_with(7, [9])
    await env.service.on_raw_bulk_message_delete(
        SimpleNamespace(channel_id=7, message_ids={1, 2})
    )
    channel, ids = env.service.on_messages_deleted.await_args.args
    assert channel == 7 and sorted(ids) == [1, 2]


# --- the subject a view records (admin history) -------------------------------------------


async def test_decisions_and_clears_name_the_applicant(env) -> None:
    member, review = await _applied(env)
    declined = await env.service.decide(review.id, ADMIN, False)
    cleared = await env.service.clear(review.id, ADMIN2)
    assert getattr(declined, "subject", None) == "Applicant"
    assert getattr(cleared, "subject", None) == "Applicant"
    assert await env.service.apply(member) == texts.DJ_APPLY_IN_REVIEW
    review2 = env.reviews[-1]
    accepted = await env.service.decide(review2.id, ADMIN, True)
    assert getattr(accepted, "subject", None) == "Applicant"


async def test_refused_decisions_and_clears_have_no_subject(env) -> None:
    _, review = await _applied(env)
    replies = [
        await env.service.clear(review.id, ADMIN),  # not declined
        await env.service.decide(review.id + 99, ADMIN, True),  # unknown
        await env.service.decide(review.id, STRANGER, True),
    ]
    await env.service.decide(review.id, ADMIN, True)
    replies.append(await env.service.decide(review.id, ADMIN, False))  # already decided
    assert [getattr(r, "subject", None) for r in replies] == [None] * 4


# --- the application text --------------------------------------------------------------

ANSWERS = {"about": "I am Nova", "genres": "Techno", "style": "Live stream"}


def _fields(message: FakeMessage) -> dict[str, str]:
    return {f.name: f.value for f in message.kwargs["embed"].fields}


async def test_the_form_is_wanted_only_when_an_application_can_be_opened(env) -> None:
    member = env.member()
    assert await env.service.wants_text(member) is False  # off by default
    env.config["dj_apply_text"] = "true"
    assert await env.service.wants_text(member) is True
    env.config["dj_apply_review"] = "false"
    assert await env.service.wants_text(member) is False
    env.config["dj_apply_review"] = "true"
    env.active = False
    assert await env.service.wants_text(member) is False
    env.active = True
    env.config["dj_apply_enabled"] = "false"
    assert await env.service.wants_text(member) is False
    env.config["dj_apply_enabled"] = "true"
    member.roles.append(env.role)
    assert await env.service.wants_text(member) is False
    member.roles.clear()
    env.repo.add(APPLICANT, "declined")
    assert await env.service.wants_text(member) is False


async def test_a_failed_form_check_never_raises(env, monkeypatch) -> None:
    monkeypatch.setattr(db_config, "get_value", AsyncMock(side_effect=RuntimeError))
    assert await env.service.wants_text(env.member()) is False


async def test_the_answers_are_stored_and_shown_in_the_review(env) -> None:
    env.config["dj_apply_text"] = "true"
    answers = {**ANSWERS, "about": "  **Hi** \x00<@1>\r\n\r\nline two "}
    assert await env.service.apply(env.member(), answers) == texts.DJ_APPLY_IN_REVIEW
    [message] = env.reviews
    fields = _fields(message)
    assert list(fields) == ["About you and experience", "Main Genre", "Live or presets"]
    assert fields["Main Genre"] == "Techno"
    assert fields["About you and experience"].startswith("\\*\\*Hi")
    assert "<@1>" not in fields["About you and experience"]
    assert env.repo.of(APPLICANT)[0]["answers"]["about"] == "**Hi** <@1>\nline two"


async def test_the_answers_stay_after_a_decision_and_a_repost(env) -> None:
    env.config["dj_apply_text"] = "true"
    await env.service.apply(env.member(), ANSWERS)
    [first] = env.reviews
    env.channels[MGMT].deleted.add(first.id)
    await env.service.reconcile()
    [second] = env.reviews
    assert second.id != first.id and _fields(second) == _fields(first)
    await env.service.decide(second.id, ADMIN, False)
    assert "embed" not in second.last and "embeds" not in second.last  # an edit keeps them


async def test_long_answers_fit_the_embed_limits(env) -> None:
    env.config["dj_apply_text"] = "true"
    await env.service.apply(env.member(), {**dict.fromkeys(ANSWERS, "*" * 4000), "style": "Preset"})
    embed = env.reviews[0].kwargs["embed"]
    assert all(len(f.value) <= 1024 for f in embed.fields) and len(embed) <= 6000


async def test_a_choice_outside_the_options_opens_no_application(env) -> None:
    env.config["dj_apply_text"] = "true"
    answers = {**ANSWERS, "style": "something else"}
    assert await env.service.apply(env.member(), answers) == texts.DJ_APPLY_FORM_EMPTY
    assert not env.repo.of(APPLICANT)


async def test_a_repost_keeps_the_experience_answer_of_an_older_application(env) -> None:
    env.config["dj_apply_text"] = "true"
    await env.service.apply(env.member(), ANSWERS)
    [first] = env.reviews
    env.repo.of(APPLICANT)[0]["answers"]["experience"] = "5 years"
    env.channels[MGMT].deleted.add(first.id)
    await env.service.reconcile()
    [second] = env.reviews
    assert _fields(second)["Experience"] == "5 years"


async def test_missing_answers_open_no_application(env) -> None:
    env.config["dj_apply_text"] = "true"
    member = env.member()
    assert await env.service.apply(member) == texts.DJ_APPLY_FORM_NEEDED
    blank = {**ANSWERS, "genres": " \n\u200b"}
    assert await env.service.apply(member, blank) == texts.DJ_APPLY_FORM_EMPTY
    assert env.repo.of(APPLICANT) == [] and env.reviews == []


async def test_without_the_setting_the_review_has_no_embed(env) -> None:
    _, message = await _applied(env)
    assert "embed" not in message.kwargs


async def test_switching_settings_never_posts_a_second_apply_message(env) -> None:
    await env.service.sync_apply_message()
    [first] = env.channels[APPLY].sent
    for key in ("dj_apply_text", "dj_apply_review"):
        for value in ("true", "false", "true"):
            env.config[key] = value
            await env.service.sync_apply_message()
    assert env.channels[APPLY].sent == [first] and env.channels[APPLY].alive == [first]
