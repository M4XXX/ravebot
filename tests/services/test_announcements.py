"""Tests for bot/services/announcements.py (general announcements)."""
import asyncio
import dataclasses
import datetime
import io
import itertools
import logging
from unittest.mock import AsyncMock, MagicMock

import disnake
import pytest

from bot.db.announcements import AnnouncementPost, AnnouncementRule
from bot.poster.rules import PosterState, is_approved
from bot.services.announcement_settings import AnnouncementSettings
from bot.services.announcement_template import DEFAULT_TEMPLATES, GENERAL, MAX_LENGTH
from bot.services.announcements import AnnouncementService, digest
from bot.services.poster_settings import PosterSettings
from bot.timezone import get_timezone
from bot.ui import texts
from tests.fake_events import fake_events
from tests.notion.factories import make_event, make_slot

GUILD = 4242
CHANNEL = 500
OTHER_CHANNEL = 600
ZONE = get_timezone()
EVENT_DATE = datetime.date(2026, 12, 5)
CREATED = datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC)
# Rule "3 days before at 18:00" for EVENT_DATE posts at 2026-12-02 18:00 local
POST_AT = datetime.datetime(2026, 12, 2, 18, 0, tzinfo=ZONE)
DUE = POST_AT + datetime.timedelta(minutes=5)
START = datetime.datetime(2026, 12, 5, 20, 0, tzinfo=ZONE)

_ids = itertools.count(1000)


def _not_found() -> disnake.NotFound:
    return disnake.NotFound(MagicMock(status=404, reason="gone"), "Unknown Message")


def _forbidden() -> disnake.Forbidden:
    return disnake.Forbidden(MagicMock(status=403, reason="x"), "Missing Access")


class FakeMessage:
    def __init__(self, channel: "FakeChannel", kwargs: dict) -> None:
        self.id = next(_ids)
        self.channel = channel
        self.kwargs = kwargs
        self.content = kwargs.get("content")
        self.published = False
        file = kwargs.get("file")
        self.picture = None if file is None else file.filename

    async def publish(self) -> None:
        if self.channel.publish_gate is not None:
            await self.channel.publish_gate.wait()
        if self.channel.publish_error is not None:
            raise self.channel.publish_error
        self.published = True

    async def delete(self) -> None:
        self.channel.deleted.add(self.id)
        if self.channel.delete_error is not None:
            raise self.channel.delete_error

    async def edit(self, **kwargs) -> None:
        if self.id in self.channel.deleted:
            raise _not_found()
        if self.channel.edit_error is not None:
            raise self.channel.edit_error
        if "file" in kwargs and self.channel.file_error is not None:
            self.channel.failed_file_calls += 1
            raise self.channel.file_error
        if "content" in kwargs:  # like Discord: an edit without content keeps the text
            self.content = kwargs["content"]
        if "attachments" in kwargs:
            assert kwargs["attachments"] == []
            self.picture = None
        if "file" in kwargs:
            self.picture = kwargs["file"].filename
        self.channel.edit_calls.append((self.id, kwargs))


class _GoneMessage:
    def __init__(self, message_id: int) -> None:
        self.id = message_id

    async def edit(self, **kwargs) -> None:
        raise _not_found()


class FakeChannel:
    def __init__(self, channel_id: int) -> None:
        self.id = channel_id
        self.messages: dict[int, FakeMessage] = {}
        self.sent: list[FakeMessage] = []
        self.edit_calls: list[tuple[int, dict]] = []
        self.deleted: set[int] = set()
        self.send_error: Exception | None = None
        self.edit_error: Exception | None = None
        self.gate: asyncio.Event | None = None
        self.delete_error: Exception | None = None
        self.type = disnake.ChannelType.news
        self.publish_error: Exception | None = None
        self.publish_gate: asyncio.Event | None = None
        self.file_error: Exception | None = None  # raised only by calls with a file
        self.failed_file_calls = 0

    async def send(self, **kwargs) -> FakeMessage:
        await asyncio.sleep(0)
        if self.gate is not None:
            await self.gate.wait()
        if self.send_error is not None:
            raise self.send_error
        if "file" in kwargs and self.file_error is not None:
            self.failed_file_calls += 1
            raise self.file_error
        msg = FakeMessage(self, kwargs)
        self.messages[msg.id] = msg
        self.sent.append(msg)
        return msg

    def get_partial_message(self, message_id: int):
        return self.messages.get(message_id) or _GoneMessage(message_id)


class FakeStore:
    """In-memory announcement_rules and announcement_posts tables."""

    def __init__(self) -> None:
        self.rules: list[AnnouncementRule] = []
        self.posts: dict[int, AnnouncementPost] = {}
        self._next = itertools.count(1)
        self.claims = 0
        self.mark_error: Exception | None = None
        self.poster_calls: list[tuple[int, int | None]] = []

    def add_rule(self, days: int = 3, at: datetime.time = datetime.time(18, 0),
                 created: datetime.datetime = CREATED) -> AnnouncementRule:
        rule = AnnouncementRule(len(self.rules) + 1, days, at, created)
        self.rules.append(rule)
        return rule

    def _update(self, post_id: int, **changes) -> None:
        self.posts[post_id] = dataclasses.replace(self.posts[post_id], **changes)

    def patch(self, monkeypatch) -> None:
        async def list_rules(db, guild_id):
            assert guild_id == GUILD
            return list(self.rules)

        async def claim_post(db, event_id, kind, rule_id, channel_id, with_poster=False):
            await asyncio.sleep(0)
            self.claims += 1
            for p in self.posts.values():
                if (p.event_id, p.kind, p.rule_id) == (event_id, kind, rule_id):
                    return None
            post = AnnouncementPost(
                next(self._next), event_id, kind, rule_id, channel_id, None, "claimed", "",
                with_poster=with_poster,
            )
            self.posts[post.id] = post
            return post

        async def get_post(db, event_id, kind, rule_id):
            for p in self.posts.values():
                if (p.event_id, p.kind, p.rule_id) == (event_id, kind, rule_id):
                    return p
            return None

        async def list_posts(db, event_id=None):
            return [p for p in self.posts.values() if event_id in (None, p.event_id)]

        async def mark_posted(db, post_id, message_id, digest):
            if self.mark_error is not None:
                raise self.mark_error
            self._update(post_id, state="posted", message_id=message_id, digest=digest)

        async def set_digest(db, post_id, digest):
            self._update(post_id, digest=digest)

        async def set_state(db, post_id, state):
            self._update(post_id, state=state)

        async def set_poster(db, post_id, poster_id):
            self.poster_calls.append((post_id, poster_id))
            self._update(post_id, poster_id=poster_id)

        async def release_claim(db, post_id):
            if post_id in self.posts and self.posts[post_id].state == "claimed":
                del self.posts[post_id]

        base = "bot.services.announcements.ann_db"
        for fn in (list_rules, claim_post, get_post, list_posts, mark_posted, set_digest,
                   set_state, set_poster, release_claim):
            monkeypatch.setattr(f"{base}.{fn.__name__}", fn)

    def by_state(self, state: str) -> list[AnnouncementPost]:
        return [p for p in self.posts.values() if p.state == state]


class FakePosters:
    """PosterService stand-in: versions with votes, freshness and review state."""

    def __init__(self) -> None:
        self.versions: dict[int, dict] = {}
        self.admins = {1, 2}
        self.calls = 0
        self.error: Exception | None = None
        self.file_error: Exception | None = None
        self.no_file = False  # file_for finds no image (purged)
        self._next = itertools.count(1)

    def add(self, event_id: str = "ev-1", votes: dict | None = None, fresh: bool = True,
            background: int = 70) -> int:
        poster_id = next(self._next)
        for v in self.versions.values():
            if v["event"] == event_id:
                v["fresh"] = False  # a new version means the event changed
        self.versions[poster_id] = {"event": event_id, "votes": dict(votes or {}),
                                    "fresh": fresh, "closed": False, "background": background}
        return poster_id

    def vote(self, poster_id: int, admin_id: int, vote: str | None) -> None:
        votes = self.versions[poster_id]["votes"]
        if vote is None:
            votes.pop(admin_id, None)
        else:
            votes[admin_id] = vote

    async def state_for(self, event, poster_id=None):
        self.calls += 1
        if self.error is not None:
            raise self.error
        mine = [pid for pid, v in self.versions.items() if v["event"] == event.page_id]
        if poster_id is None:
            if not mine:
                return None
            poster_id = max(mine)
        v = self.versions.get(poster_id)
        if v is None or v["event"] != event.page_id:
            return None
        approved = is_approved(v["votes"], self.admins.__contains__)
        return PosterState(poster_id, approved, v["fresh"], v["closed"])

    async def file_for(self, poster_id: int):
        if self.file_error is not None:
            raise self.file_error
        if self.no_file:
            return None
        return disnake.File(io.BytesIO(b"jpeg"), filename=f"poster-{poster_id}.jpg")


class Env:
    def __init__(self, monkeypatch) -> None:
        self._monkeypatch = monkeypatch
        self.store = FakeStore()
        self.store.patch(monkeypatch)
        self.active = True
        self.settings = AnnouncementSettings(
            channel_id=CHANNEL,
            general_enabled=True,
            start_enabled=False,
            general_template=DEFAULT_TEMPLATES[GENERAL],
            start_template="",
            general_since=CREATED,
        )
        self.channels = {CHANNEL: FakeChannel(CHANNEL), OTHER_CHANNEL: FakeChannel(OTHER_CHANNEL)}

        async def is_active(db, guild_id):
            assert guild_id == GUILD
            return self.active

        async def load_settings(db, guild_id):
            assert guild_id == GUILD
            return self.settings

        monkeypatch.setattr("bot.services.announcements.activation.is_active", is_active)
        monkeypatch.setattr("bot.services.announcements.load_settings", load_settings)

        self.past: list = []

        async def list_events(db, *, include_past: bool = False):
            upcoming = await fake_events.list_events(db)
            return [*self.past, *upcoming] if include_past else upcoming

        monkeypatch.setattr("bot.db.events.list_events", list_events)

        self.bot = MagicMock()
        self.bot.guilds = [MagicMock(id=GUILD)]
        self.bot.get_channel = MagicMock(side_effect=lambda cid: self.channels.get(cid))
        self.bot.is_ready = MagicMock(return_value=True)
        self.bot.fetch_channel = AsyncMock(side_effect=_not_found())
        self.log = MagicMock(log_attention=AsyncMock())
        self.service = AnnouncementService(self.bot, MagicMock(), self.log)

    @property
    def channel(self) -> FakeChannel:
        return self.channels[CHANNEL]

    def events(self, *events) -> None:
        fake_events.list_events = AsyncMock(return_value=list(events))

    def configure(self, **changes) -> None:
        self.settings = dataclasses.replace(self.settings, **changes)

    def use_posters(self, **switches) -> FakePosters:
        """Give the service a poster service; switches change PosterSettings."""
        self.posters = FakePosters()
        self.poster_settings = PosterSettings(
            enabled=True, channel_id=700, general=True, start=True, intent=True
        )
        self.set_posters(**switches)
        self.used: list[int] = []

        async def load(db, guild_id, intent):
            assert guild_id == GUILD
            return self.poster_settings

        async def get_poster(db, poster_id):
            return MagicMock(id=poster_id,
                             background_id=self.posters.versions[poster_id]["background"])

        async def mark_background_used(db, attachment_id):
            self.used.append(attachment_id)

        mp = self._monkeypatch
        mp.setattr("bot.services.announcements.poster_settings.load", load)
        mp.setattr("bot.services.announcements.db_posters.get_poster", get_poster)
        mp.setattr(
            "bot.services.announcements.db_posters.mark_background_used", mark_background_used
        )
        self.service = AnnouncementService(self.bot, MagicMock(), self.log, posters=self.posters)
        return self.posters

    def set_posters(self, **switches) -> None:
        self.poster_settings = dataclasses.replace(self.poster_settings, **switches)


@pytest.fixture
def env(monkeypatch) -> Env:
    return Env(monkeypatch)


def _event(page_id: str = "ev-1", booked: int = 3, count: int = 3, status: str | None = "Planned",
           names: tuple[str, ...] = (), **kw):
    slots = [
        make_slot(i, dj_page_id=f"dj-{i}",
                  dj_name=names[i - 1] if i <= len(names) else f"DJ {i}", discord_id=100 + i)
        if i <= booked
        else make_slot(i)
        for i in range(1, count + 1)
    ]
    return make_event(
        event_id=f"Event {page_id}", page_id=page_id, date=EVENT_DATE, status=status,
        slot_count=count, slots=slots, **kw,
    )


# --- posting ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_posts_once_per_event_and_rule(env: Env) -> None:
    r1 = env.store.add_rule(3)
    r2 = env.store.add_rule(5)
    env.events(_event("ev-1"), _event("ev-2"))
    await env.service.tick(DUE)
    await env.service.tick(DUE + datetime.timedelta(hours=1))
    # Both rules are due (5 days before passed too), one message per event and rule
    assert len(env.channel.sent) == 4
    keys = sorted((p.event_id, p.rule_id) for p in env.store.by_state("posted"))
    assert keys == [("ev-1", r1.id), ("ev-1", r2.id), ("ev-2", r1.id), ("ev-2", r2.id)]
    post = env.store.by_state("posted")[0]
    assert post.channel_id == CHANNEL
    assert post.message_id in env.channel.messages
    assert post.digest
    assert "Event ev-1" in env.channel.sent[0].content


@pytest.mark.asyncio
async def test_two_concurrent_ticks_post_once(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    await asyncio.gather(env.service.tick(DUE), env.service.tick(DUE))
    assert len(env.channel.sent) == 1
    assert len(env.store.posts) == 1


@pytest.mark.asyncio
async def test_tick_overlapping_a_running_send_waits_and_posts_once(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    env.channel.gate = asyncio.Event()
    first = asyncio.create_task(env.service.tick(DUE))
    for _ in range(20):
        await asyncio.sleep(0)
    second = asyncio.create_task(env.service.tick(DUE))
    for _ in range(20):
        await asyncio.sleep(0)
    env.channel.gate.set()
    await asyncio.gather(first, second)
    assert len(env.channel.sent) == 1
    assert [p.state for p in env.store.posts.values()] == ["posted"]


@pytest.mark.asyncio
async def test_incomplete_lineup_is_skipped_and_not_retried_later(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event(booked=2))
    await env.service.tick(DUE)
    assert env.channel.sent == []
    assert [p.state for p in env.store.posts.values()] == ["gone"]
    env.events(_event(booked=3))
    await env.service.tick(DUE + datetime.timedelta(hours=1))
    assert env.channel.sent == []


@pytest.mark.asyncio
async def test_rule_not_due_before_its_time_and_not_after_the_start(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(POST_AT - datetime.timedelta(minutes=1))
    assert env.channel.sent == []
    await env.service.tick(START)
    assert env.channel.sent == []
    assert env.store.posts == {}
    # A rule created after its post time does not post late either
    env.store.rules = []
    env.store.add_rule(3, created=DUE)
    await env.service.tick(DUE + datetime.timedelta(minutes=1))
    assert env.channel.sent == []


@pytest.mark.asyncio
async def test_no_rules_means_no_post(env: Env) -> None:
    env.events(_event())
    await env.service.tick(DUE)
    assert env.channel.sent == []
    assert env.store.posts == {}


@pytest.mark.asyncio
async def test_disabled_or_no_channel_posts_nothing(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    env.configure(general_enabled=False)
    await env.service.tick(DUE)
    env.configure(general_enabled=True, channel_id=None)
    await env.service.tick(DUE)
    assert env.channel.sent == []
    assert env.store.posts == {}


@pytest.mark.asyncio
async def test_idle_bot_posts_nothing(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    env.active = False
    await env.service.tick(DUE)
    assert env.channel.sent == []
    env.bot.guilds = []
    env.active = True
    await env.service.tick(DUE)
    assert env.channel.sent == []


# --- editing ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_edit_when_lineup_changes_until_the_start_only(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    msg = env.channel.sent[0]
    # Unchanged: no edit
    await env.service.tick(DUE + datetime.timedelta(minutes=1))
    assert env.channel.edit_calls == []
    # Changed lineup before the start: one edit, digest updated
    env.events(_event(names=("Alpha", "Beta", "Gamma")))
    await env.service.tick(DUE + datetime.timedelta(minutes=2))
    assert len(env.channel.edit_calls) == 1
    assert "Alpha" in msg.content
    edit_kwargs = env.channel.edit_calls[0][1]
    assert edit_kwargs["allowed_mentions"].everyone is False
    # A lineup that becomes incomplete still edits the post (it is not removed)
    env.events(_event(booked=2, names=("Alpha", "Beta")))
    await env.service.tick(DUE + datetime.timedelta(minutes=3))
    assert len(env.channel.edit_calls) == 2
    assert [p.state for p in env.store.posts.values()] == ["posted"]
    # After the start: no more edits
    env.events(_event(names=("Omega",)))
    await env.service.tick(START)
    assert len(env.channel.edit_calls) == 2
    assert len(env.channel.sent) == 1


@pytest.mark.asyncio
async def test_general_post_of_a_started_event_is_ended_and_not_canceled_when_it_vanishes(
    env: Env,
) -> None:
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    await env.service.tick(START)
    assert [p.state for p in env.store.posts.values()] == ["ended"]
    env.events()  # e.g. a Notion replace import dropped the past event
    await env.service.tick(START + datetime.timedelta(hours=1))
    assert env.channel.edit_calls == []
    assert [p.state for p in env.store.posts.values()] == ["ended"]


@pytest.mark.asyncio
async def test_general_post_of_an_upcoming_event_that_vanishes_is_canceled(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    env.events()
    await env.service.tick(DUE + datetime.timedelta(minutes=1))
    assert len(env.channel.edit_calls) == 1
    assert env.channel.sent[0].content == texts.ANNOUNCE_CANCELED
    assert [p.state for p in env.store.posts.values()] == ["canceled"]


@pytest.mark.asyncio
async def test_canceled_event_gets_the_fixed_text_once(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    env.events(_event(status="Canceled"))
    await env.service.tick(DUE + datetime.timedelta(minutes=1))
    await env.service.tick(DUE + datetime.timedelta(minutes=2))
    assert len(env.channel.edit_calls) == 1
    assert env.channel.sent[0].content == texts.ANNOUNCE_CANCELED
    assert [p.state for p in env.store.posts.values()] == ["canceled"]
    assert len(env.channel.sent) == 1


@pytest.mark.asyncio
async def test_canceled_event_gets_no_new_post(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event(status="Canceled"), _event("ev-2", status="Done"))
    await env.service.tick(DUE)
    assert env.channel.sent == []
    assert env.store.posts == {}


@pytest.mark.asyncio
async def test_deleted_message_is_not_reposted(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    env.channel.deleted.add(env.channel.sent[0].id)
    env.events(_event(names=("Alpha",)))
    await env.service.tick(DUE + datetime.timedelta(minutes=1))
    await env.service.tick(DUE + datetime.timedelta(minutes=2))
    assert len(env.channel.sent) == 1
    assert [p.state for p in env.store.posts.values()] == ["gone"]


@pytest.mark.asyncio
async def test_forbidden_edit_keeps_post_and_reports_once(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    env.channel.edit_error = _forbidden()
    env.events(_event(names=("Alpha",)))
    await env.service.tick(DUE + datetime.timedelta(minutes=1))
    await env.service.tick(DUE + datetime.timedelta(minutes=2))
    assert [p.state for p in env.store.posts.values()] == ["posted"]
    assert env.log.log_attention.await_count == 1
    # Fixed permission: the edit goes through on the next tick
    env.channel.edit_error = None
    await env.service.tick(DUE + datetime.timedelta(minutes=3))
    assert len(env.channel.edit_calls) == 1


@pytest.mark.asyncio
async def test_channel_change_keeps_editing_old_posts_in_their_channel(env: Env) -> None:
    r1 = env.store.add_rule(5)
    env.events(_event())
    await env.service.tick(datetime.datetime(2026, 11, 30, 18, 5, tzinfo=ZONE))
    assert len(env.channel.sent) == 1
    env.configure(channel_id=OTHER_CHANNEL)
    env.store.add_rule(3)
    env.events(_event(names=("Alpha",)))
    await env.service.tick(DUE)
    other = env.channels[OTHER_CHANNEL]
    assert len(other.sent) == 1
    assert len(env.channel.sent) == 1
    assert len(env.channel.edit_calls) == 1
    assert other.edit_calls == []
    old = next(p for p in env.store.posts.values() if p.rule_id == r1.id)
    assert old.channel_id == CHANNEL


# --- failures --------------------------------------------------------------


@pytest.mark.asyncio
async def test_over_long_fill_sends_nothing_and_logs_once(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event(notes="x" * (MAX_LENGTH + 10)))
    await env.service.tick(DUE)
    await env.service.tick(DUE + datetime.timedelta(minutes=1))
    assert env.channel.sent == []
    assert env.store.posts == {}
    assert env.log.log_attention.await_count == 1
    what = env.log.log_attention.await_args.args[1]
    assert "Event ev-1" in what
    # Shorter notes: the next tick posts
    env.events(_event(notes="short"))
    await env.service.tick(DUE + datetime.timedelta(minutes=2))
    assert len(env.channel.sent) == 1


@pytest.mark.asyncio
async def test_invalid_template_sends_nothing_and_logs_once(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event(), _event("ev-2"))
    env.configure(general_template="**{title}** {oops")
    await env.service.tick(DUE)
    await env.service.tick(DUE + datetime.timedelta(minutes=1))
    assert env.channel.sent == []
    assert env.store.posts == {}
    assert env.log.log_attention.await_count == 1
    # A new template version is reported again
    env.configure(general_template="**{title}** {oops2")
    await env.service.tick(DUE + datetime.timedelta(minutes=2))
    assert env.log.log_attention.await_count == 2


@pytest.mark.asyncio
async def test_failed_send_leaves_no_claim(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    env.channel.send_error = RuntimeError("boom")
    await env.service.tick(DUE)
    assert env.store.posts == {}
    env.channel.send_error = _forbidden()
    await env.service.tick(DUE)
    await env.service.tick(DUE)
    assert env.store.posts == {}
    assert env.log.log_attention.await_count == 1
    env.channel.send_error = None
    await env.service.tick(DUE)
    assert len(env.channel.sent) == 1


@pytest.mark.asyncio
async def test_missing_channel_posts_nothing_and_reports_once(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    env.configure(channel_id=999)
    await env.service.tick(DUE)
    await env.service.tick(DUE)
    assert env.store.posts == {}
    assert env.log.log_attention.await_count == 1


@pytest.mark.asyncio
async def test_stale_claim_is_released_and_retried(env: Env) -> None:
    rule = env.store.add_rule(3)
    env.events(_event())
    post = AnnouncementPost(99, "ev-1", GENERAL, rule.id, CHANNEL, None, "claimed", "")
    env.store.posts[99] = post
    await env.service.tick(DUE)
    assert 99 not in env.store.posts
    assert len(env.channel.sent) == 1


@pytest.mark.asyncio
async def test_tick_never_raises(env: Env) -> None:
    env.store.add_rule(3)
    fake_events.list_events = AsyncMock(side_effect=RuntimeError("db down"))
    await env.service.tick(DUE)


# --- sending ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_roles_only_allowed_mentions(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    env.configure(general_template="<@&123> @everyone **{title}**")
    await env.service.tick(DUE)
    mentions = env.channel.sent[0].kwargs["allowed_mentions"]
    assert mentions.roles is True
    assert mentions.users is False
    assert mentions.everyone is False


@pytest.mark.asyncio
async def test_send_helper_accepts_an_optional_file(env: Env) -> None:
    channel = env.channel
    await env.service._send(channel, "hello")
    assert "file" not in channel.sent[0].kwargs
    file = MagicMock(spec=disnake.File)
    await env.service._send(channel, "with poster", file=file)
    assert channel.sent[1].kwargs["file"] is file
    assert channel.sent[1].kwargs["content"] == "with poster"


# --- fix round 1 -----------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"general_enabled": False}, {"channel_id": None}])
async def test_cancel_edits_existing_posts_with_type_off_or_no_channel(
    env: Env, change: dict
) -> None:
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    env.configure(**change)
    env.events(_event(status="Canceled"))
    await env.service.tick(DUE + datetime.timedelta(minutes=1))
    assert env.channel.sent[0].content == texts.ANNOUNCE_CANCELED
    assert [p.state for p in env.store.posts.values()] == ["canceled"]
    assert len(env.channel.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"general_enabled": False}, {"channel_id": None}])
async def test_lineup_edits_continue_with_type_off_or_no_channel_until_the_start(
    env: Env, change: dict
) -> None:
    env.store.add_rule(3)
    env.store.add_rule(1)  # due later: must not post while off
    env.events(_event())
    await env.service.tick(DUE)
    env.configure(**change)
    env.events(_event(names=("Alpha",)))
    await env.service.tick(datetime.datetime(2026, 12, 4, 18, 5, tzinfo=ZONE))
    assert len(env.channel.edit_calls) == 1
    assert "Alpha" in env.channel.sent[0].content
    assert len(env.channel.sent) == 1
    env.events(_event(names=("Omega",)))
    await env.service.tick(START)
    assert len(env.channel.edit_calls) == 1


@pytest.mark.asyncio
async def test_deleted_event_posts_get_the_canceled_text(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event("ev-1"), _event("ev-2"))
    await env.service.tick(DUE)
    msgs = list(env.channel.sent)
    # ev-1 deleted; ev-2 is now in the past (only in the include_past list)
    env.past = [_event("ev-2")]
    env.events()
    await env.service.tick(DUE + datetime.timedelta(minutes=1))
    await env.service.tick(DUE + datetime.timedelta(minutes=2))
    states = {p.event_id: p.state for p in env.store.posts.values()}
    assert states == {"ev-1": "canceled", "ev-2": "posted"}
    assert msgs[0].content == texts.ANNOUNCE_CANCELED
    assert msgs[1].content != texts.ANNOUNCE_CANCELED
    assert len(env.channel.edit_calls) == 1


@pytest.mark.asyncio
async def test_failed_record_after_send_deletes_the_message_and_retries_once(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    env.store.mark_error = RuntimeError("db down")
    await env.service.tick(DUE)
    first = env.channel.sent[0]
    assert first.id in env.channel.deleted
    assert env.store.posts == {}
    env.store.mark_error = None
    await env.service.tick(DUE + datetime.timedelta(minutes=1))
    assert len(env.channel.sent) == 2
    assert [p.message_id for p in env.store.posts.values()] == [env.channel.sent[1].id]


@pytest.mark.asyncio
async def test_failed_delete_after_failed_record_is_logged_and_never_raises(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    env.store.mark_error = RuntimeError("db down")
    env.channel.delete_error = RuntimeError("discord down")
    await env.service.tick(DUE)
    assert env.store.posts == {}


# --- publishing to following servers ----------------------------------------


async def _publish_done(env: Env) -> None:
    await asyncio.gather(*env.service._publishing)


async def _post_due(env: Env) -> None:
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)


@pytest.mark.asyncio
async def test_publishes_a_new_post_when_switched_on(env: Env) -> None:
    env.configure(publish=True)
    await _post_due(env)
    await _publish_done(env)
    assert [m.published for m in env.channel.sent] == [True]


@pytest.mark.asyncio
async def test_publishes_the_start_announcement_too(env: Env) -> None:
    env.configure(publish=True, general_enabled=False, start_enabled=True,
                  start_template=DEFAULT_TEMPLATES["start"])
    env.events(_event())
    await env.service.tick(START + datetime.timedelta(minutes=1))
    await _publish_done(env)
    assert [m.published for m in env.channel.sent] == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("publish", "kind"),
    [(False, disnake.ChannelType.news), (True, disnake.ChannelType.text)],
)
async def test_does_not_publish_when_off_or_not_an_announcement_channel(
    env: Env, publish: bool, kind: disnake.ChannelType
) -> None:
    env.configure(publish=publish)
    env.channel.type = kind
    await _post_due(env)
    await _publish_done(env)
    assert [m.published for m in env.channel.sent] == [False]
    env.log.log_attention.assert_not_awaited()


@pytest.mark.asyncio
async def test_publish_failure_keeps_the_post_and_reports_once(env: Env) -> None:
    env.configure(publish=True)
    env.channel.publish_error = _forbidden()
    env.store.add_rule(3)
    env.events(_event("ev-1"), _event("ev-2"))
    await env.service.tick(DUE)
    await _publish_done(env)
    assert len(env.store.by_state("posted")) == 2
    assert not env.channel.deleted
    env.log.log_attention.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_waiting_publish_does_not_hold_up_the_tick(env: Env) -> None:
    env.configure(publish=True)
    env.channel.publish_gate = asyncio.Event()
    await asyncio.wait_for(_post_due(env), 1)
    assert env.store.by_state("posted")
    env.channel.publish_gate.set()
    await _publish_done(env)
    assert env.channel.sent[0].published


@pytest.mark.asyncio
async def test_publish_gives_up_after_the_timeout_and_reports(env: Env, monkeypatch) -> None:
    monkeypatch.setattr("bot.services.announcements.PUBLISH_TIMEOUT_SECONDS", 0.01)
    env.configure(publish=True)
    env.channel.publish_gate = asyncio.Event()  # never set: Discord's rate limit wait
    await _post_due(env)
    await _publish_done(env)
    assert not env.channel.sent[0].published
    env.log.log_attention.assert_awaited_once()


# --- posters ----------------------------------------------------------------

LATER = DUE + datetime.timedelta(minutes=1)
LATER2 = DUE + datetime.timedelta(minutes=2)
LATER3 = DUE + datetime.timedelta(minutes=3)


def _post(env: Env, rule_id: int | None = None) -> AnnouncementPost:
    posts = [p for p in env.store.posts.values() if rule_id in (None, p.rule_id)]
    assert len(posts) == 1
    return posts[0]


def _pictures(env: Env) -> list[str | None]:
    return [m.picture for m in env.channel.sent]


@pytest.mark.asyncio
async def test_approved_poster_is_attached_and_stored_before_the_send(env: Env) -> None:
    posters = env.use_posters()
    pid = posters.add(votes={1: "accept"}, background=71)
    env.store.add_rule(3)
    env.events(_event())
    seen: list[list[int | None]] = []
    send = env.channel.send

    async def recording_send(**kwargs):
        seen.append([p.poster_id for p in env.store.posts.values()])
        return await send(**kwargs)

    env.channel.send = recording_send
    await env.service.tick(DUE)
    assert seen == [[pid]]  # the version is on the claimed post before it goes out
    assert _pictures(env) == [f"poster-{pid}.jpg"]
    post = _post(env)
    assert (post.state, post.poster_id, post.with_poster) == ("posted", pid, True)
    assert post.digest == digest(env.channel.sent[0].content) + f"|poster:{pid}"
    assert env.used == [71]
    await env.service.tick(LATER)
    assert env.channel.edit_calls == []


@pytest.mark.asyncio
async def test_pending_poster_posts_the_text_alone_with_the_plain_digest(env: Env) -> None:
    posters = env.use_posters()
    posters.add()
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    assert _pictures(env) == [None]
    post = _post(env)
    assert post.poster_id is None
    assert post.digest == digest(env.channel.sent[0].content)
    assert env.store.poster_calls == []
    assert env.used == []


@pytest.mark.asyncio
async def test_poster_approved_later_is_added(env: Env) -> None:
    posters = env.use_posters()
    pid = posters.add()
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    posters.vote(pid, 1, "accept")
    await env.service.tick(LATER)
    (msg_id, kwargs), = env.channel.edit_calls
    assert kwargs["attachments"] == []
    assert kwargs["file"].filename == f"poster-{pid}.jpg"
    assert _pictures(env) == [f"poster-{pid}.jpg"]
    assert _post(env).poster_id == pid
    assert env.used == [70]
    await env.service.tick(LATER2)
    assert len(env.channel.edit_calls) == 1


@pytest.mark.asyncio
async def test_new_version_pending_keeps_the_old_picture_new_posts_get_none_then_replaced(
    env: Env,
) -> None:
    posters = env.use_posters()
    old = posters.add(votes={1: "accept"})
    r1 = env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    new = posters.add()  # event changed: pending version
    r2 = env.store.add_rule(2)
    await env.service.tick(datetime.datetime(2026, 12, 3, 18, 5, tzinfo=ZONE))
    assert env.channel.edit_calls == []
    assert _pictures(env) == [f"poster-{old}.jpg", None]
    assert _post(env, r1.id).poster_id == old
    assert _post(env, r2.id).poster_id is None
    posters.vote(new, 2, "accept")
    await env.service.tick(datetime.datetime(2026, 12, 3, 18, 6, tzinfo=ZONE))
    assert _pictures(env) == [f"poster-{new}.jpg", f"poster-{new}.jpg"]
    assert _post(env, r1.id).poster_id == new
    assert _post(env, r2.id).poster_id == new
    assert all(k["attachments"] == [] and "file" in k for _, k in env.channel.edit_calls)


@pytest.mark.asyncio
async def test_block_removes_and_approval_again_attaches(env: Env) -> None:
    posters = env.use_posters()
    pid = posters.add(votes={1: "accept"})
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    posters.vote(pid, 2, "block")
    await env.service.tick(LATER)
    (_, kwargs), = env.channel.edit_calls
    assert kwargs["attachments"] == [] and "file" not in kwargs
    assert _pictures(env) == [None]
    post = _post(env)
    assert post.poster_id is None
    assert post.digest == digest(env.channel.sent[0].content)
    posters.vote(pid, 2, None)  # block withdrawn
    await env.service.tick(LATER2)
    assert _pictures(env) == [f"poster-{pid}.jpg"]
    assert _post(env).poster_id == pid


@pytest.mark.asyncio
async def test_removing_the_blocking_admin_attaches_again(env: Env) -> None:
    posters = env.use_posters()
    pid = posters.add(votes={1: "accept", 2: "block"})
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    assert _pictures(env) == [None]
    posters.admins = {1}
    await env.service.tick(LATER)
    assert _pictures(env) == [f"poster-{pid}.jpg"]


@pytest.mark.asyncio
async def test_cancel_removes_the_picture(env: Env) -> None:
    posters = env.use_posters()
    posters.add(votes={1: "accept"})
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    env.events(_event(status="Canceled"))
    await env.service.tick(LATER)
    (_, kwargs), = env.channel.edit_calls
    assert kwargs["content"] == texts.ANNOUNCE_CANCELED
    assert kwargs["attachments"] == [] and "file" not in kwargs
    post = _post(env)
    assert (post.state, post.poster_id) == ("canceled", None)


@pytest.mark.asyncio
async def test_cancel_without_a_picture_sends_no_attachments(env: Env) -> None:
    env.use_posters()
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    env.events(_event(status="Canceled"))
    await env.service.tick(LATER)
    (_, kwargs), = env.channel.edit_calls
    assert "attachments" not in kwargs and "file" not in kwargs


@pytest.mark.asyncio
async def test_kind_switch_off_never_attaches(env: Env) -> None:
    posters = env.use_posters(general=False)
    pid = posters.add()
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    posters.vote(pid, 1, "accept")
    await env.service.tick(LATER)
    assert _pictures(env) == [None]
    assert _post(env).with_poster is False
    assert env.channel.edit_calls == []
    # the start switch is separate
    env.configure(start_enabled=True, start_template=DEFAULT_TEMPLATES["start"])
    await env.service.tick(START)
    assert _pictures(env) == [None, f"poster-{pid}.jpg"]


@pytest.mark.asyncio
async def test_switch_change_does_not_affect_earlier_posts(env: Env) -> None:
    posters = env.use_posters()
    pid = posters.add()
    r1 = env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)  # claimed with the switch on
    env.set_posters(general=False)
    r2 = env.store.add_rule(2)
    await env.service.tick(datetime.datetime(2026, 12, 3, 18, 5, tzinfo=ZONE))  # switch off
    posters.vote(pid, 1, "accept")
    env.set_posters(general=True)  # on again: the post made while off stays without
    await env.service.tick(datetime.datetime(2026, 12, 3, 18, 6, tzinfo=ZONE))
    assert _post(env, r1.id).poster_id == pid
    assert _post(env, r2.id).poster_id is None
    env.set_posters(general=False)  # off: the earlier post keeps following its poster
    posters.vote(pid, 2, "block")
    await env.service.tick(datetime.datetime(2026, 12, 3, 18, 7, tzinfo=ZONE))
    assert _post(env, r1.id).poster_id is None
    assert _pictures(env) == [None, None]


@pytest.mark.asyncio
async def test_feature_disabled_keeps_pictures_and_new_posts_get_none(env: Env) -> None:
    posters = env.use_posters()
    pid = posters.add(votes={1: "accept"})
    r1 = env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    env.set_posters(enabled=False)
    r2 = env.store.add_rule(2)
    await env.service.tick(datetime.datetime(2026, 12, 3, 18, 5, tzinfo=ZONE))
    assert _pictures(env) == [f"poster-{pid}.jpg", None]
    assert _post(env, r1.id).poster_id == pid
    assert _post(env, r2.id).poster_id is None
    assert env.channel.edit_calls == []
    # a text change while off keeps the picture
    env.events(_event(names=("Alpha",)))
    await env.service.tick(datetime.datetime(2026, 12, 3, 18, 6, tzinfo=ZONE))
    assert all("attachments" not in k and "file" not in k for _, k in env.channel.edit_calls)
    assert _pictures(env)[0] == f"poster-{pid}.jpg"


@pytest.mark.asyncio
async def test_text_only_edit_keeps_the_attachment(env: Env) -> None:
    posters = env.use_posters()
    pid = posters.add(votes={1: "accept"})
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    posters.versions[pid]["fresh"] = False  # lineup changed, no new version yet
    env.events(_event(names=("Alpha",)))
    await env.service.tick(LATER)
    (_, kwargs), = env.channel.edit_calls
    assert "attachments" not in kwargs and "file" not in kwargs
    assert "Alpha" in kwargs["content"]
    post = _post(env)
    assert post.poster_id == pid
    assert post.digest == digest(kwargs["content"]) + f"|poster:{pid}"


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["state", "file"])
async def test_poster_errors_never_stop_an_announcement(
    env: Env, which: str, caplog
) -> None:
    posters = env.use_posters()
    pid = posters.add(votes={1: "accept"})
    if which == "state":
        posters.error = RuntimeError("db down")
    else:
        posters.file_error = RuntimeError("db down")
    env.store.add_rule(3)
    env.store.add_rule(2)
    env.events(_event())
    with caplog.at_level(logging.WARNING, logger="bot.services.announcements"):
        await env.service.tick(datetime.datetime(2026, 12, 3, 18, 5, tzinfo=ZONE))
        env.events(_event(names=("Alpha",)))
        await env.service.tick(datetime.datetime(2026, 12, 3, 18, 6, tzinfo=ZONE))
    assert _pictures(env) == [None, None]
    assert len(env.store.by_state("posted")) == 2
    assert all(p.poster_id is None for p in env.store.posts.values())
    assert len(env.channel.edit_calls) == 2  # text edits still go out
    assert all("file" not in k for _, k in env.channel.edit_calls)
    problems = [r for r in caplog.records if "poster" in r.getMessage().lower()]
    assert len(problems) == 1
    posters.error = posters.file_error = None
    await env.service.tick(datetime.datetime(2026, 12, 3, 18, 7, tzinfo=ZONE))
    assert _pictures(env) == [f"poster-{pid}.jpg", f"poster-{pid}.jpg"]


@pytest.mark.asyncio
async def test_failed_send_with_a_poster_leaves_no_claim(env: Env) -> None:
    posters = env.use_posters()
    posters.add(votes={1: "accept"})
    env.store.add_rule(3)
    env.events(_event())
    env.channel.send_error = RuntimeError("boom")
    await env.service.tick(DUE)
    assert env.store.posts == {}
    assert env.used == []


@pytest.mark.asyncio
async def test_closed_review_is_never_attached(env: Env) -> None:
    posters = env.use_posters()
    pid = posters.add(votes={1: "accept"})
    posters.versions[pid]["closed"] = True
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    assert _pictures(env) == [None]
    assert _post(env).poster_id is None


@pytest.mark.asyncio
async def test_state_is_asked_once_per_event_and_version_per_tick(env: Env) -> None:
    posters = env.use_posters()
    pid = posters.add(votes={1: "accept"})
    env.store.add_rule(3)
    env.store.add_rule(2)
    env.events(_event())
    await env.service.tick(datetime.datetime(2026, 12, 3, 18, 5, tzinfo=ZONE))
    assert [p.poster_id for p in env.store.posts.values()] == [pid, pid]
    calls = posters.calls
    await env.service.tick(datetime.datetime(2026, 12, 3, 18, 6, tzinfo=ZONE))
    assert posters.calls - calls == 2  # the latest and the shown version, once each


@pytest.mark.asyncio
async def test_publish_still_runs_with_a_poster(env: Env) -> None:
    posters = env.use_posters()
    posters.add(votes={1: "accept"})
    env.configure(publish=True)
    await _post_due(env)
    await _publish_done(env)
    assert [m.published for m in env.channel.sent] == [True]
    assert _pictures(env)[0] is not None


@pytest.mark.asyncio
async def test_without_a_poster_service_claims_without_poster(env: Env) -> None:
    await _post_due(env)
    post = _post(env)
    assert (post.with_poster, post.poster_id) == (False, None)
    assert post.digest == digest(env.channel.sent[0].content)


def _too_large() -> disnake.HTTPException:
    return disnake.HTTPException(MagicMock(status=413, reason="too large"), "Request entity")


def _poster_logs(caplog) -> list:
    return [r for r in caplog.records if "poster" in r.getMessage().lower()]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [_forbidden, _too_large])
async def test_send_whose_file_fails_goes_out_as_text(env: Env, error, caplog) -> None:
    posters = env.use_posters()
    posters.add(votes={1: "accept"})
    env.channel.file_error = error()
    env.store.add_rule(3)
    env.events(_event())
    with caplog.at_level(logging.WARNING, logger="bot.services.announcements"):
        await env.service.tick(DUE)
    assert _pictures(env) == [None]
    post = _post(env)
    assert (post.state, post.poster_id) == ("posted", None)
    assert post.digest == digest(env.channel.sent[0].content)
    assert env.used == []
    assert len(_poster_logs(caplog)) == 1
    env.log.log_attention.assert_not_awaited()  # not a channel problem
    # not tried again on every tick
    await env.service.tick(LATER)
    assert env.channel.failed_file_calls == 1
    assert env.channel.edit_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [_forbidden, _too_large])
async def test_edit_whose_file_fails_edits_the_text_keeping_the_picture(
    env: Env, error, caplog
) -> None:
    posters = env.use_posters()
    old = posters.add(votes={1: "accept"})
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    new = posters.add(votes={1: "accept"})
    env.channel.file_error = error()
    env.events(_event(names=("Alpha",)))
    with caplog.at_level(logging.WARNING, logger="bot.services.announcements"):
        await env.service.tick(LATER)
        await env.service.tick(LATER2)
    (_, kwargs), = env.channel.edit_calls
    assert "Alpha" in kwargs["content"]
    assert "file" not in kwargs and "attachments" not in kwargs
    assert _pictures(env) == [f"poster-{old}.jpg"]
    post = _post(env)
    assert post.poster_id == old
    assert post.digest == digest(kwargs["content"]) + f"|poster:{old}"
    assert env.channel.failed_file_calls == 1  # not retried every tick
    assert len(_poster_logs(caplog)) == 1
    env.log.log_attention.assert_not_awaited()
    # retried later: the permission is back
    env.channel.file_error = None
    await env.service.tick(DUE + datetime.timedelta(hours=2))
    assert _pictures(env) == [f"poster-{new}.jpg"]
    assert _post(env).poster_id == new


@pytest.mark.asyncio
async def test_real_channel_problem_with_a_poster_is_still_reported(env: Env) -> None:
    posters = env.use_posters()
    posters.add(votes={1: "accept"})
    env.channel.send_error = _forbidden()
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    assert env.store.posts == {}
    env.log.log_attention.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_poster_settings_post_on_time_without_a_picture(
    env: Env, monkeypatch
) -> None:
    posters = env.use_posters()
    posters.add(votes={1: "accept"})
    r1 = env.store.add_rule(3)
    env.events(_event())

    async def broken(db, guild_id, intent):
        raise ConnectionError("db down")

    good = "bot.services.announcements.poster_settings.load"
    import bot.services.announcements as module
    loader = module.poster_settings.load
    monkeypatch.setattr(good, broken)
    await env.service.tick(DUE)
    post = _post(env)
    assert (post.state, post.with_poster, post.poster_id) == ("posted", False, None)
    assert _pictures(env) == [None]
    monkeypatch.setattr(good, loader)
    r2 = env.store.add_rule(2)
    await env.service.tick(datetime.datetime(2026, 12, 3, 18, 5, tzinfo=ZONE))
    assert _post(env, r1.id).poster_id is None  # claimed without the poster
    later = _post(env, r2.id)
    assert later.with_poster is True and later.poster_id is not None


def _server_error() -> disnake.HTTPException:
    return disnake.HTTPException(MagicMock(status=500, reason="oops"), "Internal")


async def _shown_then_newer(env: Env) -> tuple[FakePosters, int, int]:
    """A post showing version A, then a newer approved version B."""
    posters = env.use_posters()
    old = posters.add(votes={1: "accept"})
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    new = posters.add(votes={1: "accept"})
    return posters, old, new


def _assert_removed(env: Env) -> None:
    assert _pictures(env) == [None]
    post = _post(env)
    assert post.poster_id is None
    assert post.digest == digest(env.channel.sent[0].content)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [_forbidden, _too_large])
async def test_refused_newer_version_removes_a_blocked_shown_picture(env: Env, error) -> None:
    posters, old, _new = await _shown_then_newer(env)
    posters.vote(old, 2, "block")
    env.channel.file_error = error()
    await env.service.tick(LATER)
    (_, kwargs), = env.channel.edit_calls
    assert kwargs["attachments"] == [] and "file" not in kwargs
    _assert_removed(env)


@pytest.mark.asyncio
async def test_remembered_refusal_removes_a_picture_blocked_later(env: Env) -> None:
    posters, old, _new = await _shown_then_newer(env)
    env.channel.file_error = _too_large()
    await env.service.tick(LATER)  # refused: the approved old picture stays
    assert _pictures(env) == [f"poster-{old}.jpg"]
    posters.vote(old, 2, "block")
    await env.service.tick(LATER2)  # the refusal is remembered, the old one is blocked
    assert env.channel.failed_file_calls == 1
    assert env.channel.edit_calls[-1][1]["attachments"] == []
    _assert_removed(env)


@pytest.mark.asyncio
async def test_missing_image_of_newer_version_removes_a_blocked_shown_picture(env: Env) -> None:
    posters, old, _new = await _shown_then_newer(env)
    posters.vote(old, 2, "block")
    posters.no_file = True
    await env.service.tick(LATER)
    _assert_removed(env)


@pytest.mark.asyncio
async def test_server_error_on_a_send_with_file_is_no_text_fallback(env: Env) -> None:
    posters = env.use_posters()
    posters.add(votes={1: "accept"})
    env.channel.file_error = _server_error()
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    assert env.channel.sent == []  # may have gone out: no second copy
    assert env.store.posts == {}
    env.channel.file_error = None
    await env.service.tick(LATER)  # retried with the picture
    assert _pictures(env) == ["poster-1.jpg"]


@pytest.mark.asyncio
async def test_server_error_on_an_edit_with_file_is_no_text_fallback(env: Env) -> None:
    _posters, old, new = await _shown_then_newer(env)
    env.channel.file_error = _server_error()
    await env.service.tick(LATER)
    assert env.channel.edit_calls == []
    assert _post(env).poster_id == old
    env.channel.file_error = None
    await env.service.tick(LATER2)  # no refusal remembered: tried again at once
    assert _post(env).poster_id == new


@pytest.mark.asyncio
async def test_refusal_memory_is_cleared_after_success_and_when_the_post_ends(env: Env) -> None:
    _posters, old, new = await _shown_then_newer(env)
    env.channel.file_error = _too_large()
    await env.service.tick(LATER)
    assert env.service._attach_failed
    env.channel.file_error = None
    await env.service.tick(DUE + datetime.timedelta(hours=2))
    assert _post(env).poster_id == new
    assert env.service._attach_failed == {}
    newest = _posters.add(votes={1: "accept"})
    env.channel.file_error = _too_large()
    await env.service.tick(DUE + datetime.timedelta(hours=3))
    assert (_post(env).id, newest) in env.service._attach_failed
    env.events(_event(status="Canceled"))
    await env.service.tick(DUE + datetime.timedelta(hours=4))
    await env.service.tick(DUE + datetime.timedelta(hours=5))
    assert env.service._attach_failed == {}
    assert old != new


# --- final review fixes -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_block_while_posters_are_off_removes_the_shown_picture(env: Env) -> None:
    posters = env.use_posters()
    pid = posters.add(votes={1: "accept"})
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    env.set_posters(enabled=False)
    posters.vote(pid, 2, "block")
    await env.service.tick(LATER)
    (_, kwargs), = env.channel.edit_calls
    assert kwargs["attachments"] == [] and "file" not in kwargs
    _assert_removed(env)
    # withdrawn while off: never added again while off
    posters.vote(pid, 2, None)
    await env.service.tick(LATER2)
    assert _pictures(env) == [None] and len(env.channel.edit_calls) == 1


@pytest.mark.asyncio
async def test_posters_off_never_replace_the_shown_picture(env: Env) -> None:
    posters, old, _new = await _shown_then_newer(env)
    env.set_posters(enabled=False)
    await env.service.tick(LATER)
    assert env.channel.edit_calls == []
    assert _post(env).poster_id == old


async def _general_post_of_a_running_event(env: Env) -> tuple[FakePosters, int]:
    """A general post with an approved picture, made final by the event start."""
    posters = env.use_posters()
    pid = posters.add(votes={1: "accept"})
    env.store.add_rule(3)
    env.events(_event())
    await env.service.tick(DUE)
    await env.service.tick(START + datetime.timedelta(minutes=1))
    assert _post(env).state == "ended" and _post(env).poster_id == pid
    assert env.channel.edit_calls == []
    return posters, pid


def _assert_stripped(env: Env) -> None:
    (_, kwargs), = env.channel.edit_calls
    assert kwargs == {"attachments": []}  # the picture only, the text stays
    assert _pictures(env) == [None]
    post = _post(env)
    assert (post.state, post.poster_id) == ("ended", None)
    assert post.digest == digest(env.channel.sent[0].content)


@pytest.mark.asyncio
async def test_a_block_during_the_event_strips_the_final_general_post(env: Env) -> None:
    posters, pid = await _general_post_of_a_running_event(env)
    posters.vote(pid, 2, "block")
    await env.service.tick(START + datetime.timedelta(minutes=2))
    _assert_stripped(env)
    posters.vote(pid, 2, None)  # approved again: a final post gets no picture back
    await env.service.tick(START + datetime.timedelta(minutes=3))
    assert len(env.channel.edit_calls) == 1


@pytest.mark.asyncio
async def test_canceling_a_running_event_strips_the_final_general_post(env: Env) -> None:
    await _general_post_of_a_running_event(env)
    env.events(_event(status="Canceled"))
    await env.service.tick(START + datetime.timedelta(minutes=2))
    _assert_stripped(env)


@pytest.mark.asyncio
async def test_an_approved_picture_stays_on_the_final_general_post(env: Env) -> None:
    posters, pid = await _general_post_of_a_running_event(env)
    posters.add(votes={1: "accept"})  # newer version: final posts are not replaced
    await env.service.tick(START + datetime.timedelta(minutes=2))
    assert env.channel.edit_calls == []
    assert _post(env).poster_id == pid


@pytest.mark.asyncio
async def test_deleting_a_running_event_strips_the_final_general_post(env: Env) -> None:
    await _general_post_of_a_running_event(env)
    env.events()  # deleted
    await env.service.tick(START + datetime.timedelta(minutes=2))
    _assert_stripped(env)


@pytest.mark.asyncio
async def test_a_version_superseded_before_the_send_is_not_attached(env: Env) -> None:
    """New background: v2 (same digest) is stored while the tick holds v1 as newest."""
    posters = env.use_posters()
    v1 = posters.add(votes={1: "accept"})
    env.store.add_rule(3)
    env.events(_event())
    asked = posters.state_for

    async def state_for(event, poster_id=None):
        state = await asked(event, poster_id)
        if poster_id is None and len(posters.versions) == 1:
            posters.add()  # v2 appears right after the tick asked for the newest
            posters.versions[v1]["fresh"] = True  # same content: v1 is not outdated
        return state

    posters.state_for = state_for
    await env.service.tick(DUE)
    assert _pictures(env) == [None]
    assert _post(env).poster_id is None


@pytest.mark.asyncio
async def test_remembered_refusals_are_dropped_after_a_backup_import(env: Env) -> None:
    from types import SimpleNamespace

    _posters, _old, new = await _shown_then_newer(env)
    env.service.ctx = SimpleNamespace(maintenance_starts=0)
    env.channel.file_error = _too_large()
    await env.service.tick(LATER)
    assert env.service._attach_failed
    env.channel.file_error = None
    env.service.ctx.maintenance_starts = 1  # post ids may now name other posts
    await env.service.tick(LATER2)
    assert _post(env).poster_id == new
