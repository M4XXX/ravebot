"""Tests for bot/services/posters.py: reconcile, review messages, votes, new backgrounds."""
import asyncio
import dataclasses
import datetime
import itertools
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import disnake
import pytest

from bot.db import announcements as db_ann
from bot.db import config as db_config
from bot.db import djs as db_djs
from bot.db import events as db_events
from bot.db import posters as db_posters
from bot.db.announcements import AnnouncementPost
from bot.db.posters import Poster
from bot.poster.template import default_template, to_json
from bot.services import activation, poster_settings
from bot.services import posters as svc
from bot.services.poster_settings import PosterSettings
from bot.services.posters import PosterService
from bot.timezone import get_timezone
from bot.ui import texts
from tests.conftest import make_real_ctx
from tests.notion.factories import make_event, make_slot

TODAY = datetime.date(2026, 11, 29)
GUILD = 4242
MGMT = 500
OTHER_MGMT = 600
IMAGES = 77
ADMIN = 1
ADMIN2 = 2
STRANGER = 99

_ids = itertools.count(1000)


def _not_found() -> disnake.NotFound:
    return disnake.NotFound(MagicMock(status=404, reason="gone"), "Unknown Message")


def _forbidden() -> disnake.Forbidden:
    return disnake.Forbidden(MagicMock(status=403, reason="x"), "Missing Access")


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
        if self.channel.edit_errors:
            raise self.channel.edit_errors.pop(0)
        self.edits.append(kwargs)


class _Gone:
    async def edit(self, **kwargs) -> None:
        raise _not_found()


class FakeChannel:
    def __init__(self, channel_id: int) -> None:
        self.id = channel_id
        self.messages: dict[int, FakeMessage] = {}
        self.sent: list[FakeMessage] = []
        self.deleted: set[int] = set()
        self.send_error: Exception | None = None
        self.edit_errors: list[Exception] = []
        self.fetches: list[int] = []
        self.fetch_error: Exception | None = None

    async def fetch_message(self, message_id: int) -> FakeMessage:
        self.fetches.append(message_id)
        if self.fetch_error is not None:
            raise self.fetch_error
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
        return self.messages.get(message_id) or _Gone()


class FakeRepo:
    """In-memory posters, votes, events and announcement posts."""

    def __init__(self) -> None:
        self.posters: dict[int, dict] = {}
        self.events: list = []
        self.posts: list[AnnouncementPost] = []
        self.template: str | None = None
        self.purged: list[list[str]] = []
        self.assets: list = []
        self.fail_set_review = 0
        self.fail_reopen = 0
        self._next = itertools.count(1)

    def _poster(self, row: dict) -> Poster:
        return Poster(
            id=row["id"], event_id=row["event_id"], version=row["version"],
            digest=row["digest"], background_id=row["background_id"],
            review_channel_id=row["channel"], review_message_id=row["message"],
            review_closed=row["closed"], created_at=row["created_at"],
            votes=dict(row["votes"]),
        )

    def versions(self, event_id: str) -> list[Poster]:
        rows = sorted(
            (r for r in self.posters.values() if r["event_id"] == event_id),
            key=lambda r: r["version"],
        )
        return [self._poster(r) for r in rows]

    def patch(self, monkeypatch) -> None:
        repo = self

        async def latest_poster(pool, event_id):
            found = repo.versions(event_id)
            return found[-1] if found else None

        async def get_poster(pool, poster_id):
            row = repo.posters.get(poster_id)
            return None if row is None else repo._poster(row)

        async def get_poster_by_message(pool, message_id):
            row = next((r for r in repo.posters.values() if r["message"] == message_id), None)
            return None if row is None else repo._poster(row)

        async def list_posters(pool, event_id):
            return repo.versions(event_id)

        async def create_poster(pool, event_id, digest, background_id, background, image):
            version = len(repo.versions(event_id)) + 1
            pid = next(repo._next)
            repo.posters[pid] = {
                "id": pid, "event_id": event_id, "version": version, "digest": digest,
                "background_id": background_id, "background": background, "image": image,
                "channel": None, "message": None, "closed": False,
                "created_at": datetime.datetime(2026, 11, 29, tzinfo=datetime.UTC),
                "votes": {},
            }
            return repo._poster(repo.posters[pid])

        async def get_image(pool, poster_id):
            return repo.posters[poster_id]["image"]

        async def get_background_copy(pool, poster_id):
            return repo.posters[poster_id]["background"]

        async def set_review_message(pool, poster_id, channel_id, message_id):
            if repo.fail_set_review:
                repo.fail_set_review -= 1
                raise ConnectionError("db down")
            repo.posters[poster_id]["channel"] = channel_id
            repo.posters[poster_id]["message"] = message_id

        async def clear_review_message(pool, poster_id, message_id):
            if repo.posters[poster_id]["message"] == message_id:
                repo.posters[poster_id]["message"] = None
                repo.posters[poster_id]["channel"] = None

        async def clear_review_channel(pool, channel_id):
            for row in repo.posters.values():
                if row["channel"] == channel_id:
                    row["channel"] = row["message"] = None

        async def close_review(pool, poster_id):
            repo.posters[poster_id]["closed"] = True

        async def reopen_review(pool, poster_id):
            if repo.fail_reopen:
                repo.fail_reopen -= 1
                raise ConnectionError("db down")
            repo.posters[poster_id]["closed"] = False

        async def set_vote(pool, poster_id, admin_id, vote):
            votes = repo.posters[poster_id]["votes"]
            votes.pop(admin_id, None)
            votes[admin_id] = vote

        async def purge_images(pool, event_ids):
            repo.purged.append(list(event_ids))

        async def get_template(pool, guild_id):
            return repo.template

        async def load_assets(pool, guild_id):
            return repo.assets

        for name, fn in locals().items():
            if callable(fn) and name not in ("repo", "pool"):
                if hasattr(db_posters, name):
                    monkeypatch.setattr(db_posters, name, fn)

        async def list_events(pool, include_past=False):
            return [e for e in repo.events if include_past or e.date >= TODAY]

        async def get_event(pool, uid):
            return next((e for e in repo.events if e.page_id == uid), None)

        async def list_posts(pool, event_id=None):
            return [p for p in repo.posts if event_id is None or p.event_id == event_id]

        monkeypatch.setattr(db_events, "list_events", list_events)
        monkeypatch.setattr(db_events, "get_event", get_event)
        monkeypatch.setattr(db_ann, "list_posts", list_posts)


class FakeBackgrounds:
    def __init__(self, ids: list[int]) -> None:
        self.ids = ids
        self.calls: list[tuple[set[int], set[int]]] = []
        self.running = False  # a history scan of the channel is running

    def scanning(self, channel_id: int) -> bool:
        return self.running

    async def take(self, guild_id, channel_id, tried, assigned):
        self.calls.append((set(tried), set(assigned)))
        usable = [i for i in self.ids if i not in tried]
        free = [i for i in usable if i not in assigned] or usable
        if not free:
            return None
        return free[0], f"bg{free[0]}".encode()


class Env:
    def __init__(self, monkeypatch, backgrounds=(11, 12, 13)) -> None:
        self.repo = FakeRepo()
        self.repo.patch(monkeypatch)
        self.channels = {MGMT: FakeChannel(MGMT), OTHER_MGMT: FakeChannel(OTHER_MGMT)}
        self.config = {"management_channel": str(MGMT)}
        self.settings = PosterSettings(True, IMAGES, True, True, True)
        self.missing: list[str] = []
        self.active = True
        self.renders: list[bytes] = []
        self.render_error: dict[str, Exception] = {}
        self.admins = {ADMIN, ADMIN2}
        # (admin id, right key) pairs switched off; vote counting must ignore them
        self.rights_off: set[tuple[int, str]] = set()

        async def get_value(pool, guild_id, key):
            return self.config.get(key)

        async def load(db, guild_id, intent):
            return self.settings

        async def missing_requirements(db, guild, settings):
            return list(self.missing)

        async def is_active(db, guild_id):
            return self.active

        async def get_dj_details(pool, user_ids):
            return {}

        async def get_logo_image(pool, uid):
            return None

        def fake_render(data, template, background, assets, fonts):
            title = data.texts.get("title", "")
            if title in self.render_error:
                raise self.render_error[title]
            self.renders.append(background)
            return b"jpeg:" + background

        monkeypatch.setattr(db_config, "get_value", get_value)
        monkeypatch.setattr(poster_settings, "load", load)
        monkeypatch.setattr(poster_settings, "missing_requirements", missing_requirements)
        monkeypatch.setattr(activation, "is_active", is_active)
        monkeypatch.setattr(db_djs, "get_dj_details", get_dj_details)
        monkeypatch.setattr(db_djs, "get_logo_image", get_logo_image)
        monkeypatch.setattr(svc, "render", fake_render)
        self.today = TODAY
        self.now = datetime.datetime(2026, 11, 29, 12, 0, tzinfo=get_timezone())
        monkeypatch.setattr(svc, "_today", lambda: self.today)
        monkeypatch.setattr(svc, "_now", lambda: self.now)
        # Renders at once unless a test switches the settle time on
        self.clock = 0.0
        monkeypatch.setattr(svc, "_clock", lambda: self.clock)
        monkeypatch.setattr(svc, "POSTER_SETTLE_SECONDS", 0)

        self.ctx = make_real_ctx(db=MagicMock())
        self.ctx.is_admin = lambda uid: uid in self.admins
        self.ctx.can = lambda uid, key: uid in self.admins and (uid, key) not in self.rights_off
        self.ctx.log_service = SimpleNamespace(log_attention=AsyncMock())
        self.ctx.announcement_service = SimpleNamespace(tick=AsyncMock())
        self.ctx.poster_intent = True
        self.bot = MagicMock()
        self.bot.guilds = [SimpleNamespace(id=GUILD)]
        self.bot.get_channel = lambda cid: self.channels.get(cid)
        self.bot.is_ready = lambda: True
        self.bot.fetch_channel = AsyncMock(side_effect=_not_found())
        self.backgrounds = FakeBackgrounds(list(backgrounds))
        self.view = object()
        self.service = PosterService(self.ctx, self.bot, self.backgrounds, view=self.view)

    @property
    def sent(self) -> list[FakeMessage]:
        return self.channels[MGMT].sent

    def add_event(self, page_id="ev1", name="Rave", date=None, booked=True, **kw):
        count = kw.pop("slot_count", 2)
        slots = [
            make_slot(n, dj_page_id=f"dj{n}" if booked else None, dj_name=f"DJ {n}",
                      discord_id=100 + n)
            for n in range(1, count + 1)
        ]
        event = make_event(
            event_id=f"2026-12-05 {name}", page_id=page_id, date=date or datetime.date(2026, 12, 5),
            slot_count=count, slots=slots, **kw,
        )
        self.repo.events = [e for e in self.repo.events if e.page_id != page_id] + [event]
        return event

    def rename_dj(self, page_id: str, name: str) -> None:
        event = next(e for e in self.repo.events if e.page_id == page_id)
        slots = (dataclasses.replace(event.slots[0], dj_name=name), *event.slots[1:])
        self.add_event_obj(dataclasses.replace(event, slots=slots))

    def add_event_obj(self, event) -> None:
        self.repo.events = [e for e in self.repo.events if e.page_id != event.page_id] + [event]


def _shown(poster_id: int | None, state: str = "posted") -> AnnouncementPost:
    """A general announcement (posted by default) showing this poster version."""
    return AnnouncementPost(1, "ev1", "general", None, 9, 99, state, "d", True, poster_id)


@pytest.fixture
def env(monkeypatch) -> Env:
    return Env(monkeypatch)


# --- reconcile ---------------------------------------------------------------------------


async def test_one_review_per_fully_booked_event(env) -> None:
    env.add_event("ev1", "Rave")
    env.add_event("ev2", "Other")
    await env.service.reconcile()
    assert len(env.sent) == 2
    msg = env.sent[0]
    assert msg.kwargs["view"] is env.view
    assert isinstance(msg.kwargs["file"], disnake.File)
    mentions = msg.kwargs["allowed_mentions"]
    assert mentions.users is False and mentions.everyone is False and mentions.roles is False
    assert texts.POSTER_REVIEW_QUESTION in msg.kwargs["content"]
    poster = env.repo.versions("ev1")[0]
    assert (poster.review_channel_id, poster.review_message_id) == (MGMT, msg.id)
    # two events get two different backgrounds
    assert {p.background_id for e in ("ev1", "ev2") for p in env.repo.versions(e)} == {11, 12}


async def test_no_review_for_open_canceled_or_past_events(env) -> None:
    env.add_event("open", booked=False)
    env.add_event("canceled", status="Canceled")
    env.add_event("done", status="Done")
    env.add_event("past", date=TODAY - datetime.timedelta(days=1))
    await env.service.reconcile()
    assert env.sent == [] and env.repo.posters == {}


async def test_a_second_reconcile_posts_nothing(env) -> None:
    env.add_event()
    await env.service.reconcile()
    await env.service.reconcile()
    assert len(env.sent) == 1 and len(env.repo.posters) == 1


async def test_lineup_change_makes_version_2_with_the_same_background(env) -> None:
    env.add_event()
    await env.service.reconcile()
    first = env.repo.versions("ev1")[0]
    await env.service.vote(env.sent[0].id, ADMIN, "accept")
    env.rename_dj("ev1", "DJ Renamed")
    await env.service.reconcile()
    v1, v2 = env.repo.versions("ev1")
    assert v2.version == 2 and v2.background_id == first.background_id and v2.votes == {}
    assert env.renders[-1] == env.renders[0]
    assert len(env.sent) == 2
    assert v1.review_closed is True
    last_edit = env.sent[0].edits[-1]
    assert last_edit["view"] is None and texts.POSTER_REVIEW_OUTDATED in last_edit["content"]


async def test_version_1_stays_open_while_an_announcement_shows_it(env) -> None:
    env.add_event()
    await env.service.reconcile()
    v1 = env.repo.versions("ev1")[0]
    env.repo.posts = [_shown(v1.id)]
    env.rename_dj("ev1", "DJ Renamed")
    await env.service.reconcile()
    v1, v2 = env.repo.versions("ev1")
    assert v1.review_closed is False and v2.review_closed is False
    # the picture is removed later: then the old review closes
    env.repo.posts = [dataclasses.replace(env.repo.posts[0], poster_id=None)]
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is True


async def test_open_lineup_after_change_makes_no_new_version(env) -> None:
    event = env.add_event()
    await env.service.reconcile()
    slots = (dataclasses.replace(event.slots[0], dj_page_id=None), *event.slots[1:])
    env.add_event_obj(dataclasses.replace(event, slots=slots))
    await env.service.reconcile()
    assert len(env.repo.versions("ev1")) == 1 and len(env.sent) == 1
    state = await env.service.state_for(env.repo.events[0])
    assert state.fresh is False


async def test_canceled_event_closes_its_review(env) -> None:
    event = env.add_event()
    await env.service.reconcile()
    env.add_event_obj(dataclasses.replace(event, status="Canceled"))
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is True
    assert texts.POSTER_REVIEW_ENDED in env.sent[0].edits[-1]["content"]


async def test_five_notify_calls_run_one_reconcile(env, monkeypatch) -> None:
    calls = []

    async def reconcile():
        calls.append(1)

    monkeypatch.setattr(env.service, "reconcile", reconcile)
    monkeypatch.setattr(svc, "POSTER_DEBOUNCE_SECONDS", 0.01)
    for _ in range(5):
        env.service.notify_changed()
    await asyncio.sleep(0.05)
    assert calls == [1]


async def test_disabled_does_nothing(env) -> None:
    env.add_event()
    env.settings = dataclasses.replace(env.settings, enabled=False)
    await env.service.reconcile()
    assert env.sent == [] and env.repo.posters == {}


@pytest.mark.parametrize("cause", ["missing", "idle", "maintenance"])
async def test_not_ready_does_nothing(env, cause) -> None:
    env.add_event()
    if cause == "missing":
        env.missing = ["no channel"]
    elif cause == "idle":
        env.active = False
    else:
        env.ctx.maintenance = "restoring"
    await env.service.reconcile()
    assert env.sent == [] and env.repo.posters == {}


async def test_render_error_is_logged_once_and_other_events_go_on(env) -> None:
    env.add_event("bad", "Broken")
    env.add_event("good", "Fine")
    env.render_error["Broken"] = RuntimeError("boom")
    await env.service.reconcile()
    await env.service.reconcile()
    assert [p["event_id"] for p in env.repo.posters.values()] == ["good"]
    log = env.ctx.log_service.log_attention
    assert log.await_count == 1
    assert log.await_args.args[0] == texts.LOG_POSTER_RENDER_TITLE


async def test_no_background_is_logged_once(monkeypatch) -> None:
    env = Env(monkeypatch, backgrounds=())
    env.add_event("ev1")
    env.add_event("ev2", "Other")
    await env.service.reconcile()
    await env.service.reconcile()
    assert env.repo.posters == {}
    log = env.ctx.log_service.log_attention
    assert log.await_count == 1
    assert log.await_args.args[0] == texts.LOG_POSTER_NO_BACKGROUND_TITLE


async def test_a_database_error_in_take_does_not_block_other_events(env, monkeypatch) -> None:
    env.add_event("ev1")
    env.add_event("ev2", "Other")
    take = env.backgrounds.take
    calls = []

    async def flaky(guild_id, channel_id, tried, assigned):
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("db down")
        return await take(guild_id, channel_id, tried, assigned)

    monkeypatch.setattr(env.backgrounds, "take", flaky)
    await env.service.reconcile()
    assert len(env.repo.posters) == 1 and len(env.sent) == 1


async def test_deleted_review_message_is_posted_again(env) -> None:
    env.add_event()
    await env.service.reconcile()
    first = env.sent[0]
    env.channels[MGMT].deleted.add(first.id)
    await env.service.on_raw_message_delete(SimpleNamespace(message_id=first.id))
    await env.service.reconcile()
    assert len(env.sent) == 2
    assert env.repo.versions("ev1")[0].review_message_id == env.sent[1].id
    assert len(env.repo.posters) == 1  # the same version


async def test_a_version_without_review_message_is_posted(env) -> None:
    """Restart between storing the version and posting its review."""
    env.add_event()
    env.channels[MGMT].send_error = RuntimeError("network")
    await env.service.reconcile()
    assert len(env.repo.posters) == 1 and env.sent == []
    env.channels[MGMT].send_error = None
    fresh = PosterService(env.ctx, env.bot, env.backgrounds, view=env.view)
    await fresh.reconcile()
    assert len(env.sent) == 1 and len(env.repo.posters) == 1


async def test_a_failed_id_write_does_not_post_the_review_twice(env) -> None:
    env.add_event()
    env.repo.fail_set_review = 1
    await env.service.reconcile()
    assert len(env.sent) == 1 and env.repo.versions("ev1")[0].review_message_id is None
    await env.service.reconcile()
    assert len(env.sent) == 1
    assert env.repo.versions("ev1")[0].review_message_id == env.sent[0].id


async def test_a_changed_management_channel_applies_to_new_versions(env) -> None:
    env.add_event()
    await env.service.reconcile()
    env.config["management_channel"] = str(OTHER_MGMT)
    env.rename_dj("ev1", "DJ Renamed")
    await env.service.reconcile()
    assert len(env.channels[OTHER_MGMT].sent) == 1
    assert env.repo.versions("ev1")[1].review_channel_id == OTHER_MGMT


async def test_forbidden_channel_is_reported_once(env) -> None:
    env.add_event()
    env.channels[MGMT].send_error = _forbidden()
    await env.service.reconcile()
    await env.service.reconcile()
    assert env.ctx.log_service.log_attention.await_count == 1


async def test_images_of_old_events_are_purged(env) -> None:
    env.add_event("old", date=TODAY - datetime.timedelta(days=8))
    env.add_event("recent", date=TODAY - datetime.timedelta(days=7))
    await env.service.reconcile()
    assert env.repo.purged == [["old"]]


async def test_unreadable_template_falls_back_and_is_logged_once(env) -> None:
    env.repo.template = "{not json"
    env.add_event()
    await env.service.reconcile()
    env.rename_dj("ev1", "x")
    await env.service.reconcile()
    log = env.ctx.log_service.log_attention
    assert log.await_count == 1 and log.await_args.args[0] == texts.LOG_POSTER_TEMPLATE_TITLE
    assert len(env.repo.posters) == 2


async def test_inputs_map_assets_by_kind(env, monkeypatch) -> None:
    from bot.db.posters import Asset

    env.repo.assets = [
        Asset(id=1, guild_id=1, kind="club_logo", name="c", data=b"club"),
        Asset(id=5, guild_id=1, kind="font", name="f", data=b"font"),
        Asset(id=8, guild_id=1, kind="image", name="i", data=b"img"),
    ]
    seen: dict = {}

    async def library(uploads):
        seen.update(uploads)
        return await orig(uploads)

    orig = env.service._font_library
    monkeypatch.setattr(env.service, "_font_library", library)
    inputs = await env.service._inputs(1)
    assert inputs.assets == {"club_logo": b"club", "image:8": b"img"}
    assert seen == {"upload:5": b"font"}


# --- votes -------------------------------------------------------------------------------


async def _reviewed(env) -> FakeMessage:
    env.add_event()
    await env.service.reconcile()
    return env.sent[0]


async def test_vote_is_saved_listed_and_replaced(env) -> None:
    msg = await _reviewed(env)
    assert await env.service.vote(msg.id, ADMIN, "accept") == texts.POSTER_VOTE_ACCEPTED
    assert f"Accepted by: <@{ADMIN}>" in msg.edits[-1]["content"]
    assert msg.edits[-1]["allowed_mentions"].users is False
    state = await env.service.state_for(env.repo.events[0])
    assert state.approved is True and state.fresh is True
    assert await env.service.vote(msg.id, ADMIN, "block") == texts.POSTER_VOTE_BLOCKED
    content = msg.edits[-1]["content"]
    assert "Accepted by: nobody" in content and f"Blocked by: <@{ADMIN}>" in content
    assert env.repo.versions("ev1")[0].votes == {ADMIN: "block"}
    assert (await env.service.state_for(env.repo.events[0])).approved is False
    await asyncio.sleep(0)
    assert env.ctx.announcement_service.tick.await_count == 2


async def test_block_from_a_removed_admin_no_longer_counts(env) -> None:
    msg = await _reviewed(env)
    await env.service.vote(msg.id, ADMIN, "accept")
    await env.service.vote(msg.id, ADMIN2, "block")
    assert (await env.service.state_for(env.repo.events[0])).approved is False
    env.admins.discard(ADMIN2)
    assert (await env.service.state_for(env.repo.events[0])).approved is True


async def test_block_still_counts_after_the_poster_right_is_switched_off(env) -> None:
    """Rights are checked when a button is pressed; stored votes count by admin membership."""
    msg = await _reviewed(env)
    await env.service.vote(msg.id, ADMIN, "accept")
    await env.service.vote(msg.id, ADMIN2, "block")
    env.rights_off.add((ADMIN2, "button:poster-review"))
    env.rights_off.add((ADMIN, "button:poster-review"))
    event = env.repo.events[0]
    assert (await env.service.state_for(event)).approved is False
    poster = env.repo.versions("ev1")[0]
    text = env.service._review_text(poster, event)
    assert f"Blocked by: <@{ADMIN2}>" in text and f"Accepted by: <@{ADMIN}>" in text


async def test_accept_still_counts_when_the_rights_did_not_load(env) -> None:
    msg = await _reviewed(env)
    await env.service.vote(msg.id, ADMIN2, "accept")
    env.ctx.can = lambda uid, key: False  # rights not loaded: every admin is denied
    assert (await env.service.state_for(env.repo.events[0])).approved is True


async def test_vote_and_new_background_need_the_poster_right(env) -> None:
    msg = await _reviewed(env)
    env.rights_off.add((ADMIN, "button:poster-review"))
    assert await env.service.vote(msg.id, ADMIN, "accept") == texts.RIGHT_DENIED
    assert await env.service.vote(msg.id, ADMIN, "block") == texts.RIGHT_DENIED
    assert await env.service.new_background(msg.id, ADMIN) == texts.RIGHT_DENIED
    assert env.repo.versions("ev1")[0].votes == {}
    assert len(env.repo.versions("ev1")) == 1
    assert await env.service.vote(msg.id, ADMIN2, "accept") == texts.POSTER_VOTE_ACCEPTED


async def test_non_admin_is_refused(env) -> None:
    msg = await _reviewed(env)
    assert await env.service.vote(msg.id, STRANGER, "accept") == texts.POSTER_ADMINS_ONLY
    assert await env.service.new_background(msg.id, STRANGER) == texts.POSTER_ADMINS_ONLY
    assert env.repo.versions("ev1")[0].votes == {}


async def test_vote_on_closed_or_ended_review_is_refused(env) -> None:
    event = env.add_event()
    await env.service.reconcile()
    msg = env.sent[0]
    env.add_event_obj(dataclasses.replace(event, status="Canceled"))
    assert await env.service.vote(msg.id, ADMIN, "accept") == texts.POSTER_REVIEW_CLOSED
    await env.service.reconcile()
    env.add_event_obj(event)
    assert await env.service.vote(msg.id, ADMIN, "accept") == texts.POSTER_REVIEW_CLOSED
    assert await env.service.vote(12345, ADMIN, "accept") == texts.POSTER_REVIEW_UNKNOWN


async def test_accept_on_an_outdated_version_is_not_fresh(env) -> None:
    msg = await _reviewed(env)
    env.rename_dj("ev1", "Changed before reconcile")
    assert await env.service.vote(msg.id, ADMIN, "accept") == texts.POSTER_VOTE_ACCEPTED_OUTDATED
    state = await env.service.state_for(env.repo.events[0])
    assert state.approved is True and state.fresh is False


async def test_state_for_is_not_fresh_when_the_digest_fails(env, monkeypatch) -> None:
    await _reviewed(env)
    await env.service.vote(env.sent[0].id, ADMIN, "accept")

    async def broken(pool, user_ids):
        raise ConnectionError("down")

    monkeypatch.setattr(db_djs, "get_dj_details", broken)
    state = await env.service.state_for(env.repo.events[0])
    assert state.approved is True and state.fresh is False


async def test_state_for_reports_a_closed_review(env) -> None:
    await _reviewed(env)
    poster = env.repo.versions("ev1")[0]
    assert (await env.service.state_for(env.repo.events[0])).closed is False
    env.repo.posters[poster.id]["closed"] = True
    assert (await env.service.state_for(env.repo.events[0])).closed is True


async def test_state_for_of_another_event_is_none(env) -> None:
    await _reviewed(env)
    other = env.add_event("ev2", "Other", booked=False)
    assert await env.service.state_for(other, env.repo.versions("ev1")[0].id) is None
    assert await env.service.state_for(other) is None


async def test_file_for_returns_the_image(env) -> None:
    await _reviewed(env)
    poster = env.repo.versions("ev1")[0]
    file = await env.service.file_for(poster.id)
    assert file.filename == "poster.jpg" and file.fp.read() == b"jpeg:bg11"
    env.repo.posters[poster.id]["image"] = None
    assert await env.service.file_for(poster.id) is None


# --- new background ---------------------------------------------------------------------


async def test_new_background_excludes_tried_ones(env) -> None:
    msg = await _reviewed(env)
    assert await env.service.new_background(msg.id, ADMIN) == texts.POSTER_NEW_BG_DONE
    v1, v2 = env.repo.versions("ev1")
    assert (v1.background_id, v2.background_id) == (11, 12) and v2.votes == {}
    assert v1.review_closed is True and len(env.sent) == 2
    await env.service.new_background(env.sent[1].id, ADMIN)
    assert env.repo.versions("ev1")[2].background_id == 13
    assert env.backgrounds.calls[-1][0] == {11, 12}


async def test_new_background_when_all_were_tried_offers_another(monkeypatch) -> None:
    env = Env(monkeypatch, backgrounds=(11, 12))
    msg = await _reviewed(env)
    await env.service.new_background(msg.id, ADMIN)  # 12
    assert await env.service.new_background(env.sent[1].id, ADMIN) == texts.POSTER_NEW_BG_DONE
    assert env.repo.versions("ev1")[2].background_id == 11


async def test_new_background_with_no_other_image_tells_the_admin(monkeypatch) -> None:
    env = Env(monkeypatch, backgrounds=(11,))
    msg = await _reviewed(env)
    assert await env.service.new_background(msg.id, ADMIN) == texts.POSTER_NO_OTHER_BACKGROUND
    assert len(env.repo.posters) == 1 and len(env.sent) == 1


async def test_new_background_render_failure_changes_nothing(env) -> None:
    msg = await _reviewed(env)
    env.render_error["Rave"] = RuntimeError("boom")
    assert await env.service.new_background(msg.id, ADMIN) == texts.POSTER_NEW_BG_FAILED
    assert len(env.repo.posters) == 1
    assert env.repo.versions("ev1")[0].review_closed is False


async def test_new_background_only_on_the_latest_version_of_a_full_event(env) -> None:
    msg = await _reviewed(env)
    v1 = env.repo.versions("ev1")[0]
    env.repo.posts = [_shown(v1.id)]
    env.rename_dj("ev1", "DJ Renamed")
    await env.service.reconcile()
    assert await env.service.new_background(msg.id, ADMIN) == texts.POSTER_NEW_BG_NOT_LATEST
    event = env.repo.events[0]
    slots = (dataclasses.replace(event.slots[0], dj_page_id=None), *event.slots[1:])
    env.add_event_obj(dataclasses.replace(event, slots=slots))
    assert await env.service.new_background(env.sent[1].id, ADMIN) == texts.POSTER_NEW_BG_NOT_FULL


# --- affected events and the real renderer ----------------------------------------------


async def test_affected_events_counts_changed_digests(env) -> None:
    env.add_event("ev1")
    env.add_event("ev2", "Other")
    await env.service.reconcile()
    assert await env.service.affected_events(default_template()) == 0
    changed = dataclasses.replace(default_template(), darken=50)
    assert await env.service.affected_events(changed) == 2


async def test_reconcile_with_the_real_renderer(env, monkeypatch) -> None:
    from bot.poster import render
    from bot.services.poster_backgrounds import prepare_background

    monkeypatch.setattr(svc, "render", render.render)
    background = prepare_background(_png())

    async def take(guild_id, channel_id, tried, assigned):
        return 11, background

    monkeypatch.setattr(env.backgrounds, "take", take)
    env.repo.template = to_json(default_template())
    env.add_event()
    await env.service.reconcile()
    image = env.repo.versions("ev1")[0]
    assert env.repo.posters[image.id]["image"][:2] == b"\xff\xd8"


def _png() -> bytes:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (200, 300), (30, 30, 80)).save(out, "PNG")
    return out.getvalue()


async def test_a_vote_edit_without_a_view_keeps_the_buttons(env) -> None:
    msg = await _reviewed(env)
    env.service.view = None
    await env.service.vote(msg.id, ADMIN, "accept")
    assert "view" not in msg.edits[-1]


# --- review fixes: claimed posts, purge gate, event end ----------------------------------


async def test_a_claimed_post_with_the_version_keeps_its_review_open(env) -> None:
    env.add_event()
    await env.service.reconcile()
    v1 = env.repo.versions("ev1")[0]
    env.repo.posts = [_shown(v1.id, state="claimed")]  # still sending
    env.rename_dj("ev1", "DJ Renamed")
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is False
    env.repo.posts = [_shown(v1.id)]  # the send finished
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is False
    assert await env.service.vote(env.sent[0].id, ADMIN, "block") == texts.POSTER_VOTE_BLOCKED


async def test_a_closed_version_that_became_public_is_reopened(env) -> None:
    env.add_event()
    await env.service.reconcile()
    v1 = env.repo.versions("ev1")[0]
    env.repo.posts = [_shown(None, state="claimed")]  # poster id not stored yet
    env.rename_dj("ev1", "DJ Renamed")
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is True
    env.repo.posts = [_shown(v1.id)]  # posted with version 1 after all
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is False
    edit = env.sent[0].edits[-1]
    assert edit["view"] is env.view and texts.POSTER_REVIEW_OUTDATED not in edit["content"]
    assert await env.service.vote(env.sent[0].id, ADMIN, "block") == texts.POSTER_VOTE_BLOCKED


async def _closed_while_claimed(env) -> Poster:
    """Version 1 closed as outdated while its announcement was claimed without the id."""
    env.add_event()
    await env.service.reconcile()
    v1 = env.repo.versions("ev1")[0]
    env.repo.posts = [_shown(None, state="claimed")]
    env.rename_dj("ev1", "DJ Renamed")
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is True
    return v1


async def test_a_closed_version_of_an_ended_event_is_not_reopened(env) -> None:
    v1 = await _closed_while_claimed(env)
    env.add_event_obj(dataclasses.replace(env.repo.events[0], status="Canceled"))
    env.repo.posts = [_shown(v1.id)]  # posted with version 1, event now canceled
    edits = len(env.sent[0].edits)
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is True
    assert len(env.sent[0].edits) == edits


@pytest.mark.parametrize("failure", ["http", "channel"])
async def test_a_failed_reopen_edit_is_retried_until_the_buttons_are_back(
    env, failure
) -> None:
    v1 = await _closed_while_claimed(env)
    env.repo.posts = [_shown(v1.id)]
    msg = env.sent[0]
    edits = len(msg.edits)
    if failure == "http":
        env.channels[MGMT].edit_errors = [
            disnake.HTTPException(MagicMock(status=500, reason="x"), "oops")
        ] * 2
    else:
        env.bot.get_channel = lambda cid: None
        env.bot.is_ready = lambda: False
    await env.service.reconcile()
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is True  # not blockable yet: retried
    assert len(msg.edits) == edits
    env.channels[MGMT].edit_errors = []
    env.bot.get_channel = lambda cid: env.channels.get(cid)
    env.bot.is_ready = lambda: True
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is False
    assert msg.edits[-1]["view"] is env.view
    await env.service.reconcile()
    assert len(msg.edits) == edits + 1  # no repeated edit once it worked
    assert env.ctx.log_service.log_attention.await_count == 0


async def test_a_failed_edit_is_logged_once(env, caplog) -> None:
    v1 = await _closed_while_claimed(env)
    env.repo.posts = [_shown(v1.id)]
    env.channels[MGMT].edit_errors = [
        disnake.HTTPException(MagicMock(status=500, reason="x"), "oops")
    ] * 3
    with caplog.at_level("WARNING", logger="bot.services.posters"):
        for _ in range(3):
            await env.service.reconcile()
    assert sum("editing the review" in r.getMessage() for r in caplog.records) == 1


async def test_the_latest_version_shown_by_a_post_is_reopened(env) -> None:
    event = env.add_event()
    await env.service.reconcile()
    v1 = env.repo.versions("ev1")[0]
    env.add_event_obj(dataclasses.replace(event, status="Canceled"))
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is True
    # restored with an open lineup: no new version, but the public version 1 is reopened
    slots = (dataclasses.replace(event.slots[0], dj_page_id=None), *event.slots[1:])
    env.add_event_obj(dataclasses.replace(event, slots=slots))
    env.repo.posts = [_shown(v1.id)]
    await env.service.reconcile()
    assert len(env.repo.posters) == 1
    assert env.repo.versions("ev1")[0].review_closed is False
    assert env.sent[0].edits[-1]["view"] is env.view


@pytest.mark.parametrize("cause", ["disabled", "missing", "idle"])
async def test_old_images_are_purged_even_when_posters_cannot_work(env, cause) -> None:
    env.add_event("old", date=TODAY - datetime.timedelta(days=8))
    if cause == "disabled":
        env.settings = dataclasses.replace(env.settings, enabled=False)
    elif cause == "missing":
        env.missing = ["no channel"]
    else:
        env.active = False
    await env.service.reconcile()
    assert env.repo.purged == [["old"]]


async def test_no_purge_during_maintenance(env) -> None:
    env.add_event("old", date=TODAY - datetime.timedelta(days=8))
    env.ctx.maintenance = "restoring"
    await env.service.reconcile()
    assert env.repo.purged == []


async def test_review_stays_open_until_the_event_ends_after_midnight(env) -> None:
    night = TODAY - datetime.timedelta(days=1)
    env.today = night
    env.now = datetime.datetime.combine(night, datetime.time(12, 0), tzinfo=get_timezone())
    env.add_event(date=night, start=datetime.time(23, 0))  # 2 slots: ends 01:00
    await env.service.reconcile()
    msg = env.sent[0]
    env.today = TODAY
    env.now = datetime.datetime.combine(TODAY, datetime.time(0, 30), tzinfo=get_timezone())
    env.rename_dj("ev1", "Late change")
    await env.service.reconcile()
    assert len(env.repo.posters) == 1  # no new version for yesterday's event
    assert env.repo.versions("ev1")[0].review_closed is False
    assert await env.service.vote(msg.id, ADMIN, "block") == texts.POSTER_VOTE_BLOCKED
    env.now = datetime.datetime.combine(TODAY, datetime.time(1, 0), tzinfo=get_timezone())
    assert await env.service.vote(msg.id, ADMIN, "accept") == texts.POSTER_REVIEW_CLOSED
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is True


async def test_an_event_that_ended_earlier_today_gets_no_new_versions(env) -> None:
    env.add_event(date=TODAY, start=datetime.time(8, 0))  # ends 10:00, now is 12:00
    await env.service.reconcile()
    await env.service.reconcile()
    assert env.repo.posters == {} and env.sent == []


async def test_new_background_is_refused_after_midnight(env) -> None:
    night = TODAY - datetime.timedelta(days=1)
    env.today = night
    env.now = datetime.datetime.combine(night, datetime.time(12, 0), tzinfo=get_timezone())
    env.add_event(date=night, start=datetime.time(23, 0))
    await env.service.reconcile()
    env.today = TODAY
    env.now = datetime.datetime.combine(TODAY, datetime.time(0, 30), tzinfo=get_timezone())
    assert await env.service.new_background(env.sent[0].id, ADMIN) == texts.POSTER_NEW_BG_TOO_LATE
    assert len(env.repo.posters) == 1


# --- review fixes round 3: deleted channels, lookup errors, reopen order ----------------


def _http_error() -> disnake.HTTPException:
    return disnake.HTTPException(MagicMock(status=500, reason="x"), "oops")


async def test_a_reopen_in_a_deleted_channel_posts_the_review_in_the_configured_one(env) -> None:
    v1 = await _closed_while_claimed(env)
    env.repo.posts = [_shown(v1.id)]
    del env.channels[MGMT]  # deleted: get_channel None, fetch_channel NotFound
    env.config["management_channel"] = str(OTHER_MGMT)
    await env.service.reconcile()
    poster = env.repo.versions("ev1")[0]
    assert poster.review_closed is False
    assert poster.review_channel_id == OTHER_MGMT
    reposted = [m for m in env.channels[OTHER_MGMT].sent if m.id == poster.review_message_id]
    assert len(reposted) == 1 and reposted[0].kwargs["view"] is env.view
    count = len(env.channels[OTHER_MGMT].sent)
    await env.service.reconcile()
    assert len(env.channels[OTHER_MGMT].sent) == count


async def test_a_deleted_review_channel_reposts_open_reviews(env) -> None:
    env.add_event()
    await env.service.reconcile()
    env.config["management_channel"] = str(OTHER_MGMT)
    del env.channels[MGMT]
    await env.service.on_guild_channel_delete(SimpleNamespace(id=MGMT))
    await env.service.reconcile()
    poster = env.repo.versions("ev1")[0]
    assert poster.review_channel_id == OTHER_MGMT and poster.review_closed is False
    assert len(env.channels[OTHER_MGMT].sent) == 1


async def test_a_channel_lookup_error_is_logged_once_per_channel(env, caplog) -> None:
    msg = await _reviewed(env)
    env.bot.get_channel = lambda cid: None
    env.bot.fetch_channel = AsyncMock(side_effect=_http_error())
    with caplog.at_level("WARNING", logger="bot.services.posters"):
        for _ in range(3):
            await env.service.vote(msg.id, ADMIN, "accept")
        env.bot.fetch_channel = AsyncMock(return_value=env.channels[MGMT])
        await env.service.vote(msg.id, ADMIN, "accept")
        env.bot.fetch_channel = AsyncMock(side_effect=_http_error())
        await env.service.vote(msg.id, ADMIN, "accept")
    lookups = [r for r in caplog.records if "lookup failed" in r.getMessage()]
    assert len(lookups) == 2  # once, and again after a lookup worked in between


async def test_a_db_error_during_reopen_is_retried(env) -> None:
    v1 = await _closed_while_claimed(env)
    env.repo.posts = [_shown(v1.id)]
    env.repo.fail_reopen = 1
    await env.service.reconcile()
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is False
    assert env.sent[0].edits[-1]["view"] is env.view


async def test_buttons_are_restored_before_the_review_is_marked_open(env, monkeypatch) -> None:
    v1 = await _closed_while_claimed(env)
    env.repo.posts = [_shown(v1.id)]
    order = []
    reopen = db_posters.reopen_review

    async def tracked(pool, poster_id):
        order.append(("reopen", len(env.sent[0].edits)))
        await reopen(pool, poster_id)

    monkeypatch.setattr(db_posters, "reopen_review", tracked)
    edits = len(env.sent[0].edits)
    await env.service.reconcile()
    assert order == [("reopen", edits + 1)]


async def test_unrestorable_buttons_of_a_public_poster_are_logged_once(env) -> None:
    v1 = await _closed_while_claimed(env)
    env.repo.posts = [_shown(v1.id)]
    env.channels[MGMT].edit_errors = [_forbidden()] * 3
    for _ in range(3):
        await env.service.reconcile()
    log = env.ctx.log_service.log_attention
    assert log.await_count == 1
    assert log.await_args.args[0] == texts.LOG_POSTER_UNBLOCKABLE_TITLE
    assert env.repo.versions("ev1")[0].review_closed is True


# --- reviews lost while the bot was not listening ---------------------------------------


async def test_a_review_channel_deleted_while_offline_is_posted_in_the_configured_one(
    env,
) -> None:
    """No delete event reached the bot: the pass finds the channel gone and reposts."""
    env.add_event()
    await env.service.reconcile()
    del env.channels[MGMT]  # deleted while offline: not cached, fetch_channel NotFound
    env.config["management_channel"] = str(OTHER_MGMT)
    await env.service.reconcile()
    poster = env.repo.versions("ev1")[0]
    assert poster.review_closed is False and poster.review_channel_id == OTHER_MGMT
    assert len(env.channels[OTHER_MGMT].sent) == 1
    assert env.channels[OTHER_MGMT].sent[0].kwargs["view"] is env.view
    await env.service.reconcile()
    assert len(env.channels[OTHER_MGMT].sent) == 1  # no duplicate


@pytest.mark.parametrize("cause", ["not_ready", "http", "forbidden"])
async def test_an_unreachable_review_channel_is_not_treated_as_gone(env, cause) -> None:
    env.add_event()
    await env.service.reconcile()
    env.bot.get_channel = lambda cid: None
    if cause == "not_ready":
        env.bot.is_ready = lambda: False
    else:
        error = _http_error() if cause == "http" else _forbidden()
        env.bot.fetch_channel = AsyncMock(side_effect=error)
    await env.service.reconcile()
    poster = env.repo.versions("ev1")[0]
    assert poster.review_message_id == env.sent[0].id and poster.review_channel_id == MGMT
    assert len(env.sent) == 1


async def test_one_channel_lookup_per_distinct_channel_per_pass(env) -> None:
    env.add_event("ev1", name="A")
    env.add_event("ev2", name="B")
    await env.service.reconcile()
    assert len(env.sent) == 2
    env.bot.get_channel = lambda cid: None
    env.bot.fetch_channel = AsyncMock(side_effect=_http_error())
    await env.service.reconcile()
    assert env.bot.fetch_channel.await_count == 1
    await env.service.reconcile()
    assert env.bot.fetch_channel.await_count == 2


async def test_cached_review_channels_cost_no_lookup(env) -> None:
    env.add_event()
    await env.service.reconcile()
    await env.service.reconcile()
    env.bot.fetch_channel.assert_not_awaited()


async def test_a_review_message_deleted_while_offline_is_posted_again_after_a_restart(
    env,
) -> None:
    env.add_event()
    await env.service.reconcile()
    first = env.sent[0]
    env.channels[MGMT].deleted.add(first.id)  # no delete event reached the bot
    restarted = PosterService(env.ctx, env.bot, env.backgrounds, view=env.view)
    await restarted.reconcile()
    assert len(env.sent) == 2
    assert env.repo.versions("ev1")[0].review_message_id == env.sent[1].id
    fetches = len(env.channels[MGMT].fetches)
    await restarted.reconcile()
    await restarted.reconcile()
    assert len(env.sent) == 2
    assert len(env.channels[MGMT].fetches) == fetches  # verified once per process


async def test_a_review_message_is_checked_again_after_a_new_session(env) -> None:
    env.add_event()
    await env.service.reconcile()
    env.channels[MGMT].deleted.add(env.sent[0].id)
    await env.service.reconcile()
    assert len(env.sent) == 1  # posted by this process: no check
    await env.service.on_ready()  # new gateway session: deletes may have been missed
    await env.service.reconcile()
    assert len(env.sent) == 2


@pytest.mark.parametrize("error", ["http", "forbidden"])
async def test_a_failed_message_check_keeps_the_review(env, error) -> None:
    env.add_event()
    await env.service.reconcile()
    restarted = PosterService(env.ctx, env.bot, env.backgrounds, view=env.view)
    env.channels[MGMT].fetch_error = _http_error() if error == "http" else _forbidden()
    await restarted.reconcile()
    await restarted.reconcile()
    assert len(env.sent) == 1
    assert env.repo.versions("ev1")[0].review_message_id == env.sent[0].id
    # an HTTP error is retried next pass, Forbidden is not asked again
    assert len(env.channels[MGMT].fetches) == (2 if error == "http" else 1)


async def test_a_failed_delete_handling_checks_the_messages_again(env, monkeypatch) -> None:
    env.add_event()
    await env.service.reconcile()
    first = env.sent[0]
    env.channels[MGMT].deleted.add(first.id)

    async def broken(pool, message_id):
        raise ConnectionError("db down")

    real = db_posters.get_poster_by_message
    monkeypatch.setattr(db_posters, "get_poster_by_message", broken)
    await env.service.on_raw_message_delete(SimpleNamespace(message_id=first.id))
    monkeypatch.setattr(db_posters, "get_poster_by_message", real)
    await env.service.reconcile()
    assert len(env.sent) == 2


async def test_a_deleted_channel_drops_unsaved_review_ids(env) -> None:
    env.add_event()
    env.repo.fail_set_review = 1
    await env.service.reconcile()  # sent in MGMT, id not stored
    env.config["management_channel"] = str(OTHER_MGMT)
    del env.channels[MGMT]
    await env.service.on_guild_channel_delete(SimpleNamespace(id=MGMT))
    await env.service.reconcile()
    poster = env.repo.versions("ev1")[0]
    assert poster.review_channel_id == OTHER_MGMT
    assert len(env.channels[OTHER_MGMT].sent) == 1


async def test_no_background_is_not_reported_while_the_channel_is_scanned(monkeypatch):
    env = Env(monkeypatch, backgrounds=())
    env.add_event()
    env.backgrounds.running = True
    await env.service.reconcile()
    env.ctx.log_service.log_attention.assert_not_awaited()
    env.backgrounds.running = False
    await env.service.reconcile()
    env.ctx.log_service.log_attention.assert_awaited_once()


# --- final review fixes -----------------------------------------------------------------


async def test_a_block_is_accepted_while_posters_are_switched_off(env) -> None:
    msg = await _reviewed(env)
    await env.service.vote(msg.id, ADMIN, "accept")
    env.settings = dataclasses.replace(env.settings, enabled=False)
    assert await env.service.vote(msg.id, ADMIN2, "block") == texts.POSTER_VOTE_BLOCKED
    assert env.repo.versions("ev1")[0].votes == {ADMIN: "accept", ADMIN2: "block"}
    assert f"Blocked by: <@{ADMIN2}>" in msg.edits[-1]["content"]
    await asyncio.sleep(0)
    assert env.ctx.announcement_service.tick.await_count == 2  # the picture goes soon
    # an accept could make a poster public: refused while off
    assert await env.service.vote(msg.id, ADMIN2, "accept") == texts.POSTER_REVIEW_OFF
    assert env.repo.versions("ev1")[0].votes[ADMIN2] == "block"


async def test_a_vote_does_not_wait_for_a_running_reconcile(env) -> None:
    msg = await _reviewed(env)
    async with env.service._lock:  # a pass downloading and rendering
        reply = await asyncio.wait_for(env.service.vote(msg.id, ADMIN, "block"), 1)
    assert reply == texts.POSTER_VOTE_BLOCKED
    assert env.repo.versions("ev1")[0].votes == {ADMIN: "block"}


async def test_a_vote_never_creates_a_version(env) -> None:
    msg = await _reviewed(env)
    env.rename_dj("ev1", "Changed")
    await env.service.vote(msg.id, ADMIN, "accept")
    await env.service.vote(msg.id, ADMIN, "block")
    assert len(env.repo.posters) == 1 and len(env.sent) == 1


async def test_missing_requirements_are_logged_once_per_distinct_list(env) -> None:
    env.add_event()
    env.missing = ["no channel"]
    await env.service.reconcile()
    await env.service.reconcile()
    log = env.ctx.log_service.log_attention
    assert log.await_count == 1
    assert log.await_args.args[0] == texts.LOG_POSTER_INACTIVE_TITLE
    assert "no channel" in log.await_args.args[1]
    env.missing = ["no channel", "no intent"]
    await env.service.reconcile()
    assert log.await_count == 2
    env.missing = []
    await env.service.reconcile()
    env.missing = ["no channel"]  # missing again after it worked: logged again
    await env.service.reconcile()
    assert log.await_count == 3


async def test_missing_requirements_are_not_logged_while_posters_are_off(env) -> None:
    env.settings = dataclasses.replace(env.settings, enabled=False)
    env.missing = ["no channel"]
    await env.service.reconcile()
    env.ctx.log_service.log_attention.assert_not_awaited()


async def test_caches_keyed_by_row_ids_are_dropped_after_a_backup_import(env) -> None:
    env.add_event()
    env.repo.fail_set_review = 1
    await env.service.reconcile()  # sent, id not stored: remembered for the next pass
    assert len(env.sent) == 1 and env.service._unsaved
    env.ctx.maintenance_starts += 1  # an import replaced the rows meanwhile
    await env.service.reconcile()
    assert len(env.sent) == 2  # the imported row gets its own review
    assert env.repo.versions("ev1")[0].review_message_id == env.sent[1].id
    assert env.service._verified == {env.sent[1].id}


async def test_the_first_poster_waits_until_the_lineup_is_settled(env, monkeypatch) -> None:
    monkeypatch.setattr(svc, "POSTER_SETTLE_SECONDS", 30)
    env.add_event()  # just became fully booked
    await env.service.reconcile()
    env.clock = 29
    await env.service.reconcile()
    assert env.repo.posters == {}
    env.clock = 30
    await env.service.reconcile()
    assert len(env.repo.posters) == 1 and len(env.sent) == 1


async def test_quick_successive_changes_render_one_new_version(env, monkeypatch) -> None:
    env.add_event()
    await env.service.reconcile()
    monkeypatch.setattr(svc, "POSTER_SETTLE_SECONDS", 30)
    env.clock = 100
    env.rename_dj("ev1", "First")
    await env.service.reconcile()
    env.clock = 110
    env.rename_dj("ev1", "Second")  # the settle time starts again
    await env.service.reconcile()
    env.clock = 135
    await env.service.reconcile()
    assert len(env.repo.versions("ev1")) == 1
    env.clock = 140
    await env.service.reconcile()
    await env.service.reconcile()
    versions = env.repo.versions("ev1")
    assert len(versions) == 2 and len(env.renders) == 2


async def test_a_change_undone_before_it_settled_renders_nothing(env, monkeypatch) -> None:
    env.add_event()
    await env.service.reconcile()
    monkeypatch.setattr(svc, "POSTER_SETTLE_SECONDS", 30)
    env.rename_dj("ev1", "Typo")
    await env.service.reconcile()
    env.rename_dj("ev1", "DJ 1")  # back as it was
    env.clock = 100
    await env.service.reconcile()
    env.rename_dj("ev1", "Typo")  # a new change waits its own settle time
    await env.service.reconcile()
    assert len(env.repo.versions("ev1")) == 1


async def test_a_version_on_a_final_announcement_stays_blockable_until_the_end(env) -> None:
    env.add_event()
    await env.service.reconcile()
    v1 = env.repo.versions("ev1")[0]
    env.repo.posts = [_shown(v1.id, state="ended")]  # general post final at the start
    env.rename_dj("ev1", "DJ Renamed")
    await env.service.reconcile()
    v1, v2 = env.repo.versions("ev1")
    assert v1.review_closed is False and v2.review_closed is False
    assert await env.service.vote(env.sent[0].id, ADMIN, "block") == texts.POSTER_VOTE_BLOCKED
    env.repo.posts = [_shown(None, state="ended")]  # the picture was removed
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is True


async def test_a_closed_version_on_a_final_announcement_is_reopened(env) -> None:
    v1 = await _closed_while_claimed(env)
    env.repo.posts = [_shown(v1.id, state="ended")]
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is False
    assert env.sent[0].edits[-1]["view"] is env.view


async def test_a_final_announcement_does_not_keep_reviews_open_after_the_end(env) -> None:
    env.add_event()
    await env.service.reconcile()
    v1 = env.repo.versions("ev1")[0]
    env.repo.posts = [_shown(v1.id, state="ended")]
    env.now = datetime.datetime(2026, 12, 6, 12, 0, tzinfo=get_timezone())  # after the end
    await env.service.reconcile()
    assert env.repo.versions("ev1")[0].review_closed is True
    assert await env.service.vote(env.sent[0].id, ADMIN, "block") == texts.POSTER_REVIEW_CLOSED


# --- the subject a view records (admin history) ---------------------------------------


async def test_a_stored_vote_and_a_new_background_name_the_event(env) -> None:
    msg = await _reviewed(env)
    name = texts.event_name(env.repo.events[0])
    accepted = await env.service.vote(msg.id, ADMIN, "accept")
    blocked = await env.service.vote(msg.id, ADMIN, "block")
    done = await env.service.new_background(msg.id, ADMIN)
    assert [getattr(r, "subject", None) for r in (accepted, blocked, done)] == [name] * 3


async def test_a_refused_vote_or_new_background_has_no_subject(env) -> None:
    msg = await _reviewed(env)
    for reply in (
        await env.service.vote(msg.id + 1000, ADMIN, "accept"),  # unknown review
        await env.service.vote(msg.id, STRANGER, "accept"),
        await env.service.new_background(msg.id + 1000, ADMIN),
        await env.service.new_background(msg.id, STRANGER),
    ):
        assert getattr(reply, "subject", None) is None


async def test_pressing_the_same_vote_again_has_no_subject(env) -> None:
    """A repeated Accept or Block changes nothing: the view records no second entry."""
    msg = await _reviewed(env)
    first = await env.service.vote(msg.id, ADMIN, "block")
    again = await env.service.vote(msg.id, ADMIN, "block")
    assert getattr(first, "subject", None) is not None
    assert getattr(again, "subject", None) is None
    assert again == texts.POSTER_VOTE_BLOCKED
    switched = await env.service.vote(msg.id, ADMIN, "accept")
    assert getattr(switched, "subject", None) is not None
    repeated = await env.service.vote(msg.id, ADMIN, "accept")
    assert getattr(repeated, "subject", None) is None
    assert env.repo.versions("ev1")[0].votes == {ADMIN: "accept"}
