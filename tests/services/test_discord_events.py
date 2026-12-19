"""Tests for DiscordEventService: gating, creation, update, delete and cover."""
import dataclasses
import datetime
import itertools
from unittest.mock import AsyncMock, MagicMock, PropertyMock

import disnake
import pytest

from bot.db import discord_events as de_db
from bot.db.discord_events import DiscordEventRow
from bot.poster.rules import PosterState
from bot.services import discord_events as de
from bot.services.discord_event_settings import DiscordEventSettings
from bot.timezone import get_timezone
from tests.fake_events import fake_events
from tests.notion.factories import make_event, make_slot

GUILD = 4242
ZONE = get_timezone()
EVENT_DATE = datetime.date(2026, 12, 5)
NOW = datetime.datetime(2026, 12, 1, 12, 0, tzinfo=ZONE)
TEMPLATE = "{title}"
LINEUP_TEMPLATE = "{title}\n{lineup}"
BOT_ID = 777
RUNNING = datetime.datetime(2026, 12, 5, 21, 0, tzinfo=ZONE)
ENDED = datetime.datetime(2026, 12, 5, 23, 30, tzinfo=ZONE)


def _forbidden() -> disnake.Forbidden:
    return disnake.Forbidden(MagicMock(status=403, reason="x"), "Missing Permissions")


def _http() -> disnake.HTTPException:
    return disnake.HTTPException(MagicMock(status=500, reason="x"), "boom")


def _bad_request() -> disnake.HTTPException:
    return disnake.HTTPException(MagicMock(status=400, reason="x"), "Invalid image")


def _not_found() -> disnake.NotFound:
    return disnake.NotFound(MagicMock(status=404, reason="x"), "Unknown Guild Scheduled Event")


def full_event(page_id: str = "page-1", **kw):
    slots = [make_slot(i, dj_page_id=f"dj-{i}") for i in range(1, 4)]
    return make_event(
        event_id="Rave", page_id=page_id, date=EVENT_DATE, slot_count=3, slots=slots, **kw
    )


def open_event(page_id: str = "page-2"):
    slots = [make_slot(1, dj_page_id="dj-1"), make_slot(2), make_slot(3)]
    return make_event(page_id=page_id, date=EVENT_DATE, slot_count=3, slots=slots)


def gap_event(page_id: str = "page-1"):
    """`full_event` after slot 2 was freed."""
    slots = [make_slot(1, dj_page_id="dj-1"), make_slot(3, dj_page_id="dj-3")]
    return make_event(
        event_id="Rave", page_id=page_id, date=EVENT_DATE, slot_count=3, slots=slots
    )


class FakeDiscordEvent:
    def __init__(
        self,
        env: "Env",
        event_id: int,
        creator_id: int,
        name: str = "",
        start: datetime.datetime | None = None,
    ) -> None:
        self.env = env
        self.id = event_id
        self.creator_id = creator_id
        self.name = name
        self.scheduled_start_time = start
        self.status = disnake.GuildScheduledEventStatus.scheduled
        self.edits: list[dict] = []
        self.edit_error: Exception | None = None
        self.delete_error: Exception | None = None
        self.deleted = False

    async def edit(self, **kwargs):
        if self.edit_error is not None:
            raise self.edit_error
        if self.env.refuse_images and kwargs.get("image") is not None:
            raise _bad_request()
        self.edits.append(kwargs)
        return self

    async def delete(self):
        if self.delete_error is not None:
            raise self.delete_error
        self.deleted = True
        self.env.discord.pop(self.id, None)


class FakePosters:
    def __init__(self) -> None:
        self.versions: dict[int, PosterState] = {}
        self.latest: int | None = None
        self.covers: dict[int, bytes | None] = {}
        self.cover_calls: list[int] = []
        self.state_error: Exception | None = None
        self.title_font = "michroma"
        self.font_error: Exception | None = None
        self.fonts_drawn: list[str] = []

    def add(self, poster_id: int, approved: bool, fresh: bool = True) -> None:
        self.versions[poster_id] = PosterState(poster_id, approved, fresh)
        self.latest = poster_id

    async def state_for(self, event, poster_id=None):
        if self.state_error is not None:
            raise self.state_error
        key = self.latest if poster_id is None else poster_id
        return None if key is None else self.versions.get(key)

    async def cover_font(self, chosen=""):
        if self.font_error is not None:
            raise self.font_error
        return chosen or self.title_font

    async def cover_for(self, poster_id, event, font):
        self.cover_calls.append(poster_id)
        self.fonts_drawn.append(font)
        return self.covers.get(poster_id, f"cover-{poster_id}".encode())


class Env:
    def __init__(self, monkeypatch) -> None:
        self.rows: dict[str, DiscordEventRow] = {}
        self.active = True
        self.settings = DiscordEventSettings(enabled=True, template=TEMPLATE)
        self.row_reads = 0
        self.set_created_error: Exception | None = None
        self.ids = itertools.count(900)
        mp = monkeypatch

        async def is_active(db, guild_id):
            assert guild_id == GUILD
            return self.active

        async def load(db, guild_id):
            assert guild_id == GUILD
            return self.settings

        async def list_rows(db):
            self.row_reads += 1
            return list(self.rows.values())

        async def claim(db, event_id):
            if event_id in self.rows:
                return False
            self.rows[event_id] = DiscordEventRow(event_id, None, de_db.CLAIMED, "", None)
            return True

        async def set_created(
            db, event_id, discord_event_id, digest, poster_id, cover_font=None,
            cover_title=None,
        ):
            if self.set_created_error is not None:
                raise self.set_created_error
            self.rows[event_id] = DiscordEventRow(
                event_id, discord_event_id, de_db.CREATED, digest, poster_id, cover_font,
                cover_title,
            )

        async def delete_row(db, event_id):
            self.rows.pop(event_id, None)

        async def set_edited(
            db, event_id, digest, poster_id, cover_font=None, cover_title=None
        ):
            row = self.rows[event_id]
            self.rows[event_id] = dataclasses.replace(
                row, digest=digest, poster_id=poster_id, cover_font=cover_font,
                cover_title=cover_title,
            )

        async def set_state(db, event_id, state):
            self.rows[event_id] = dataclasses.replace(self.rows[event_id], state=state)

        mp.setattr("bot.services.discord_events.activation.is_active", is_active)
        mp.setattr("bot.services.discord_events.settings_store.load", load)
        for fn in (list_rows, claim, set_created, delete_row, set_edited, set_state):
            mp.setattr(f"bot.services.discord_events.db_discord_events.{fn.__name__}", fn)

        self.can_manage = True
        mp.setattr(
            "bot.services.discord_events.settings_store.can_manage_events",
            lambda guild: self.can_manage,
        )

        self.poster_enabled = True
        self.poster_settings_error: Exception | None = None

        async def load_posters(db, guild_id, intent):
            assert guild_id == GUILD and intent is False
            if self.poster_settings_error is not None:
                raise self.poster_settings_error
            return MagicMock(enabled=self.poster_enabled)

        mp.setattr("bot.services.discord_events.poster_settings.load", load_posters)

        self.create_error: Exception | None = None
        self.created: list[dict] = []
        self.discord: dict[int, FakeDiscordEvent] = {}
        self.fetch_error: Exception | None = None
        self.fetch_errors: dict[int, Exception] = {}
        self.refuse_images = False
        self.create_calls: list[dict] = []

        async def create_scheduled_event(**kwargs):
            self.create_calls.append(kwargs)
            if self.create_error is not None:
                raise self.create_error
            if self.refuse_images and kwargs.get("image") is not None:
                raise _bad_request()
            self.created.append(kwargs)
            discord_event = FakeDiscordEvent(
                self, next(self.ids), BOT_ID, kwargs["name"], kwargs["scheduled_start_time"]
            )
            self.discord[discord_event.id] = discord_event
            return discord_event

        async def fetch_scheduled_event(event_id):
            if self.fetch_error is not None:
                raise self.fetch_error
            if event_id in self.fetch_errors:
                raise self.fetch_errors[event_id]
            if event_id not in self.discord:
                raise _not_found()
            return self.discord[event_id]

        self.guild = MagicMock(id=GUILD)
        self.guild.create_scheduled_event = create_scheduled_event
        self.guild.fetch_scheduled_event = fetch_scheduled_event
        # The gateway cache: every Discord event the fake knows of
        type(self.guild).scheduled_events = PropertyMock(
            side_effect=lambda: list(self.discord.values())
        )
        self.bot = MagicMock()
        self.bot.guilds = [self.guild]
        self.bot.user.id = BOT_ID
        self.log = MagicMock(log_attention=AsyncMock())
        self.ctx = MagicMock(maintenance=False)
        self.posters = FakePosters()
        self.service = de.DiscordEventService(
            self.bot, MagicMock(), self.log, posters=self.posters, ctx=self.ctx
        )

    def edits(self, discord_id: int = 900) -> list[dict]:
        return self.discord[discord_id].edits

    def events(self, *events) -> None:
        fake_events.list_events = AsyncMock(return_value=list(events))


@pytest.fixture
def env(monkeypatch):
    return Env(monkeypatch)


async def test_setting_off_is_a_complete_noop(env):
    env.settings = dataclasses.replace(env.settings, enabled=False)
    env.events(full_event())
    await env.service.tick(NOW)
    assert env.row_reads == 0
    assert env.created == []
    env.log.log_attention.assert_not_awaited()
    fake_events.list_events.assert_not_awaited()


async def test_inactive_guild_does_nothing(env):
    env.active = False
    env.events(full_event())
    await env.service.tick(NOW)
    assert env.created == [] and env.row_reads == 0


async def test_missing_permission_logs_once_without_api_calls(env):
    env.can_manage = False
    env.events(full_event())
    await env.service.tick(NOW)
    await env.service.tick(NOW)
    assert env.created == []
    assert env.rows == {}
    assert env.log.log_attention.await_count == 1


async def test_maintenance_does_nothing(env):
    env.ctx.maintenance = True
    env.events(full_event())
    await env.service.tick(NOW)
    assert env.created == [] and env.row_reads == 0


async def test_creates_event_once(env):
    event = full_event()
    env.events(event)
    await env.service.tick(NOW)
    assert len(env.created) == 1
    fields = de.build_fields(event, TEMPLATE, NOW)
    call = env.created[0]
    assert call == {
        "name": fields.name,
        "scheduled_start_time": fields.start,
        "scheduled_end_time": fields.end,
        "entity_type": disnake.GuildScheduledEventEntityType.external,
        "entity_metadata": call["entity_metadata"],
        "privacy_level": disnake.GuildScheduledEventPrivacyLevel.guild_only,
        "description": fields.description,
    }
    assert call["entity_metadata"].location == fields.location
    row = env.rows["page-1"]
    assert row.state == de_db.CREATED
    assert row.discord_event_id == 900
    assert row.digest == de.fields_digest(fields, None)
    assert row.poster_id is None
    await env.service.tick(NOW)
    assert len(env.created) == 1


async def test_not_fully_booked_creates_nothing(env):
    env.events(open_event())
    await env.service.tick(NOW)
    assert env.created == [] and env.rows == {}


async def test_start_in_the_past_creates_nothing(env):
    env.events(full_event())
    await env.service.tick(datetime.datetime(2026, 12, 6, tzinfo=ZONE))
    assert env.created == [] and env.rows == {}


async def test_canceled_event_creates_nothing(env):
    env.events(full_event(status="Canceled"))
    await env.service.tick(NOW)
    assert env.created == []


async def test_stale_claim_is_deleted_and_retried(env):
    env.rows["page-1"] = DiscordEventRow("page-1", None, de_db.CLAIMED, "", None)
    env.events(full_event())
    await env.service.tick(NOW)
    assert len(env.created) == 1
    assert env.rows["page-1"].state == de_db.CREATED


@pytest.mark.parametrize("error", [_forbidden(), _http(), RuntimeError("x")])
async def test_create_failure_removes_row_and_reports_once(env, error):
    env.create_error = error
    env.events(full_event())
    await env.service.tick(NOW)
    assert env.rows == {}
    await env.service.tick(NOW)
    assert env.rows == {}
    assert env.log.log_attention.await_count == 1
    env.create_error = None
    await env.service.tick(NOW)
    assert env.rows["page-1"].state == de_db.CREATED


async def test_set_created_failure_is_reported_and_never_raises(env):
    env.set_created_error = RuntimeError("db down")
    env.events(full_event())
    await env.service.tick(NOW)
    assert len(env.created) == 1
    assert env.log.log_attention.await_count == 1


async def test_unrecorded_event_is_not_recreated_and_is_recorded_later(env):
    env.set_created_error = RuntimeError("db down")
    env.events(full_event())
    await env.service.tick(NOW)
    await env.service.tick(NOW)
    await env.service.tick(NOW)
    assert len(env.created) == 1
    assert env.rows["page-1"].state == de_db.CLAIMED
    assert env.log.log_attention.await_count == 1
    env.set_created_error = None
    await env.service.tick(NOW)
    assert len(env.created) == 1
    assert env.rows["page-1"].state == de_db.CREATED
    assert env.rows["page-1"].discord_event_id == 900
    await env.service.tick(NOW)
    assert len(env.created) == 1
    assert env.service._unrecorded == {}


async def test_unrecorded_entry_is_dropped_when_event_disappears(env):
    env.set_created_error = RuntimeError("db down")
    env.events(full_event())
    await env.service.tick(NOW)
    env.events()
    await env.service.tick(NOW)
    assert env.service._unrecorded == {}


async def test_restart_adopts_the_unrecorded_discord_event(env):
    env.set_created_error = RuntimeError("db down")
    env.events(full_event())
    await env.service.tick(NOW)
    env.set_created_error = None
    restarted = de.DiscordEventService(env.bot, MagicMock(), env.log, ctx=env.ctx)
    await restarted.tick(NOW)
    assert len(env.created) == 1
    assert env.rows["page-1"].state == de_db.CREATED
    assert env.rows["page-1"].discord_event_id == 900


async def test_delete_failure_still_reports_create_failure(env, monkeypatch):
    env.create_error = _forbidden()

    async def broken_delete(db, event_id):
        raise RuntimeError("db down")

    monkeypatch.setattr("bot.services.discord_events.db_discord_events.delete_row", broken_delete)
    env.events(full_event())
    await env.service.tick(NOW)
    assert env.log.log_attention.await_count == 1


async def test_permission_loss_logs_again_after_regaining(env):
    env.events(full_event())
    env.can_manage = False
    await env.service.tick(NOW)
    env.can_manage = True
    env.events()
    await env.service.tick(NOW)
    env.can_manage = False
    await env.service.tick(NOW)
    assert env.log.log_attention.await_count == 2


async def test_tick_never_raises(env):
    fake_events.list_events = AsyncMock(side_effect=RuntimeError("x"))
    await env.service.tick(NOW)


# --- update -------------------------------------------------------------------------


async def _created(env, event=None, now=NOW):
    """Tick once so `event` (default `full_event()`) gets its Discord event 900."""
    env.events(event or full_event())
    await env.service.tick(now)
    assert env.rows["page-1"].state == de_db.CREATED


async def test_open_slot_edits_once_with_open_line(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    await _created(env)
    env.events(gap_event())
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    edit = env.edits()[0]
    fields = de.build_fields(gap_event(), LINEUP_TEMPLATE, NOW)
    assert "open slot" in edit["description"]
    assert edit["description"] == fields.description
    assert edit["name"] == fields.name
    assert edit["scheduled_start_time"] == fields.start
    assert edit["scheduled_end_time"] == fields.end
    assert edit["entity_metadata"].location == fields.location
    assert "image" not in edit
    assert env.rows["page-1"].digest == de.fields_digest(fields, None)
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    assert len(env.created) == 1


async def test_unchanged_event_makes_no_call(env):
    await _created(env)
    env.guild.fetch_scheduled_event = AsyncMock(side_effect=AssertionError("no call"))
    await env.service.tick(NOW)
    assert env.edits() == []
    env.log.log_attention.assert_not_awaited()


async def test_running_event_edit_omits_start(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    await _created(env)
    env.events(gap_event())
    await env.service.tick(RUNNING)
    assert len(env.edits()) == 1
    assert "scheduled_start_time" not in env.edits()[0]
    assert "open slot" in env.edits()[0]["description"]


async def test_ended_event_makes_no_call(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    await _created(env)
    env.guild.fetch_scheduled_event = AsyncMock(side_effect=AssertionError("no call"))
    env.events(gap_event())
    await env.service.tick(ENDED)
    env.events(dataclasses.replace(gap_event(), status="Canceled"))
    await env.service.tick(ENDED)
    assert env.edits() == []
    assert not env.discord[900].deleted
    env.log.log_attention.assert_not_awaited()


@pytest.mark.parametrize("error", [_forbidden(), _http(), RuntimeError("x")])
async def test_edit_failure_reports_once_and_retries(env, error):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    await _created(env)
    digest = env.rows["page-1"].digest
    env.discord[900].edit_error = error
    env.events(gap_event())
    await env.service.tick(NOW)
    await env.service.tick(NOW)
    assert env.rows["page-1"].digest == digest
    assert env.log.log_attention.await_count == 1
    env.discord[900].edit_error = None
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    assert env.rows["page-1"].digest != digest


async def test_failure_of_one_event_does_not_stop_others(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    env.events(full_event("page-1"), full_event("page-3"))
    await env.service.tick(NOW)
    env.discord[900].edit_error = _http()
    env.events(gap_event("page-1"), gap_event("page-3"))
    await env.service.tick(NOW)
    assert env.discord[900].edits == []
    assert len(env.discord[901].edits) == 1


# --- gone -----------------------------------------------------------------------------


async def test_not_found_on_edit_marks_gone_and_never_recreates(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    await _created(env)
    env.discord[900].edit_error = _not_found()
    env.events(gap_event())
    await env.service.tick(NOW)
    assert env.rows["page-1"].state == de_db.GONE
    env.discord[900].edit_error = None
    env.events(full_event())
    await env.service.tick(NOW)
    env.events(full_event(status="Canceled"))
    await env.service.tick(NOW)
    env.events()
    await env.service.tick(NOW)
    assert len(env.created) == 1
    assert env.edits() == [] and not env.discord[900].deleted
    assert env.rows["page-1"].state == de_db.GONE
    env.log.log_attention.assert_not_awaited()


async def test_deleted_by_hand_marks_gone(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    await _created(env)
    del env.discord[900]
    env.events(gap_event())
    await env.service.tick(NOW)
    assert env.rows["page-1"].state == de_db.GONE
    env.events(full_event())
    await env.service.tick(NOW)
    assert len(env.created) == 1


async def test_foreign_creator_is_never_edited_or_deleted(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    await _created(env)
    env.discord[900].creator_id = 1234
    env.events(gap_event())
    await env.service.tick(NOW)
    assert env.edits() == []
    assert env.rows["page-1"].state == de_db.GONE
    env.events(full_event(status="Canceled"))
    await env.service.tick(NOW)
    env.events()
    await env.service.tick(NOW)
    assert not env.discord[900].deleted
    assert len(env.created) == 1


async def test_foreign_creator_is_not_deleted_on_cancel(env):
    await _created(env)
    env.discord[900].creator_id = 1234
    env.events(full_event(status="Canceled"))
    await env.service.tick(NOW)
    assert not env.discord[900].deleted
    assert env.rows["page-1"].state == de_db.GONE


# --- delete ---------------------------------------------------------------------------


async def test_canceled_event_deletes_discord_event_and_row(env):
    await _created(env)
    env.events(full_event(status="Canceled"))
    await env.service.tick(NOW)
    assert 900 not in env.discord
    assert env.rows == {}
    await env.service.tick(NOW)
    assert len(env.created) == 1


async def test_deleted_bot_event_deletes_discord_event_and_row(env):
    await _created(env)
    env.events()
    await env.service.tick(NOW)
    assert 900 not in env.discord
    assert env.rows == {}


async def test_running_canceled_event_is_deleted(env):
    await _created(env)
    env.events(full_event(status="Canceled"))
    await env.service.tick(RUNNING)
    assert 900 not in env.discord and env.rows == {}


async def test_delete_of_missing_discord_event_does_not_raise(env):
    await _created(env)
    del env.discord[900]
    env.events()
    await env.service.tick(NOW)
    assert env.rows == {}
    env.log.log_attention.assert_not_awaited()


async def test_not_found_on_delete_call_removes_row(env):
    await _created(env)
    env.discord[900].delete_error = _not_found()
    env.events()
    await env.service.tick(NOW)
    assert env.rows == {}
    env.log.log_attention.assert_not_awaited()


@pytest.mark.parametrize("error", [_forbidden(), _http()])
async def test_delete_failure_keeps_row_and_reports_once(env, error):
    await _created(env)
    env.discord[900].delete_error = error
    env.events()
    await env.service.tick(NOW)
    await env.service.tick(NOW)
    assert env.rows["page-1"].state == de_db.CREATED
    assert env.log.log_attention.await_count == 1
    env.discord[900].delete_error = None
    await env.service.tick(NOW)
    assert env.rows == {}


async def test_unrecorded_event_is_deleted_when_bot_event_is_canceled(env):
    env.set_created_error = RuntimeError("db down")
    env.events(full_event())
    await env.service.tick(NOW)
    env.events(full_event(status="Canceled"))
    await env.service.tick(NOW)
    assert 900 not in env.discord
    assert env.service._unrecorded == {}
    assert env.rows == {}


async def test_unrecorded_retry_stores_digest_of_creation_fields(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    env.set_created_error = RuntimeError("db down")
    env.events(full_event())
    await env.service.tick(NOW)
    env.set_created_error = None
    env.events(gap_event())
    await env.service.tick(NOW)
    created_fields = de.build_fields(full_event(), LINEUP_TEMPLATE, NOW)
    assert env.rows["page-1"].digest == de.fields_digest(created_fields, None)
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    assert "open slot" in env.edits()[0]["description"]


# --- setting off ----------------------------------------------------------------------


async def test_setting_off_after_creation_edits_and_deletes_nothing(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    await _created(env)
    env.settings = dataclasses.replace(env.settings, enabled=False)
    env.events(gap_event())
    await env.service.tick(NOW)
    env.events()
    await env.service.tick(NOW)
    assert env.edits() == [] and 900 in env.discord
    assert env.rows["page-1"].state == de_db.CREATED


# --- cover ----------------------------------------------------------------------------


async def test_unapproved_poster_is_not_attached_at_creation(env):
    env.posters.add(1, approved=False)
    await _created(env)
    assert "image" not in env.created[0]
    assert env.rows["page-1"].poster_id is None
    assert env.posters.cover_calls == []


async def test_stale_approved_poster_is_not_attached_at_creation(env):
    env.posters.add(1, approved=True, fresh=False)
    await _created(env)
    assert "image" not in env.created[0]
    assert env.rows["page-1"].poster_id is None


async def test_approved_poster_is_attached_at_creation(env):
    env.posters.add(1, approved=True)
    await _created(env)
    assert env.created[0]["image"] == b"cover-1"
    row = env.rows["page-1"]
    assert row.poster_id == 1
    assert row.digest == de.fields_digest(de.build_fields(full_event(), TEMPLATE, NOW), 1)
    await env.service.tick(NOW)
    assert env.edits() == []
    assert env.posters.cover_calls == [1]


async def test_cover_is_attached_on_edit_once_approved(env):
    env.posters.add(1, approved=False)
    await _created(env)
    env.posters.add(1, approved=True)
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    assert env.edits()[0]["image"] == b"cover-1"
    assert env.rows["page-1"].poster_id == 1
    await env.service.tick(NOW)
    assert len(env.edits()) == 1


async def test_new_unapproved_version_removes_cover(env):
    env.posters.add(1, approved=True)
    await _created(env)
    env.posters.add(2, approved=False)
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    assert env.edits()[0]["image"] is None
    assert env.rows["page-1"].poster_id is None
    env.posters.add(2, approved=True)
    await env.service.tick(NOW)
    assert env.edits()[1]["image"] == b"cover-2"
    assert env.rows["page-1"].poster_id == 2


async def test_blocked_poster_removes_cover(env):
    env.posters.add(1, approved=True)
    await _created(env)
    env.posters.add(1, approved=False)
    await env.service.tick(NOW)
    assert env.edits()[0]["image"] is None
    assert env.rows["page-1"].poster_id is None


async def test_poster_off_removes_approved_cover(env):
    env.posters.add(1, approved=True)
    await _created(env)
    env.poster_enabled = False
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    assert env.edits()[0]["image"] is None
    assert env.rows["page-1"].poster_id is None
    await env.service.tick(NOW)
    assert len(env.edits()) == 1


async def test_unreadable_poster_settings_keep_the_cover(env):
    env.posters.add(1, approved=True)
    await _created(env)
    env.poster_settings_error = RuntimeError("db down")
    await env.service.tick(NOW)
    assert env.edits() == []
    assert env.rows["page-1"].poster_id == 1


async def test_poster_off_removes_unapproved_cover(env):
    env.posters.add(1, approved=True)
    await _created(env)
    env.poster_enabled = False
    env.posters.add(1, approved=False)
    await env.service.tick(NOW)
    assert env.edits()[0]["image"] is None
    assert env.rows["page-1"].poster_id is None


async def test_poster_off_never_adds_cover(env):
    env.poster_enabled = False
    env.posters.add(1, approved=True)
    await _created(env)
    assert "image" not in env.created[0]
    await env.service.tick(NOW)
    assert env.edits() == [] and env.posters.cover_calls == []


async def test_missing_cover_image_leaves_event_without_cover(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    env.posters.add(1, approved=False)
    await _created(env)
    env.posters.add(1, approved=True)
    env.posters.covers[1] = None
    env.events(gap_event())
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    assert "image" not in env.edits()[0]
    assert "open slot" in env.edits()[0]["description"]
    assert env.rows["page-1"].poster_id is None
    env.log.log_attention.assert_not_awaited()


async def test_version_blocked_right_before_attaching_is_not_attached(env):
    env.posters.add(1, approved=True)
    calls = 0
    original = env.posters.state_for

    async def flip(event, poster_id=None):
        nonlocal calls
        calls += 1
        if calls > 1:
            env.posters.versions[1] = PosterState(1, False, True)
        return await original(event, poster_id)

    env.posters.state_for = flip
    await _created(env)
    assert "image" not in env.created[0]
    assert env.rows["page-1"].poster_id is None


async def test_closed_review_version_is_not_attached(env):
    env.posters.versions[1] = PosterState(1, True, True, closed=True)
    env.posters.latest = 1
    await _created(env)
    assert "image" not in env.created[0]


async def test_poster_error_goes_on_without_cover_changes(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    env.posters.add(1, approved=True)
    await _created(env)
    env.posters.state_error = RuntimeError("db down")
    env.events(gap_event())
    await env.service.tick(NOW)
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    assert "image" not in env.edits()[0]
    assert env.rows["page-1"].poster_id == 1
    env.log.log_attention.assert_not_awaited()


async def test_poster_error_at_creation_creates_without_cover(env):
    env.posters.state_error = RuntimeError("db down")
    await _created(env)
    assert "image" not in env.created[0]


async def test_cover_render_error_does_not_fail_edit(env):
    env.posters.add(1, approved=False)
    await _created(env)
    env.posters.add(1, approved=True)

    async def broken(poster_id, event, font):
        raise RuntimeError("render")

    env.posters.cover_for = broken
    await env.service.tick(NOW)
    assert env.edits() == []
    assert env.rows["page-1"].poster_id is None
    assert env.rows["page-1"].state == de_db.CREATED


async def test_poster_off_never_adds_cover_on_edit(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    await _created(env)
    env.poster_enabled = False
    env.posters.add(1, approved=True)
    env.events(gap_event())
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    assert "image" not in env.edits()[0]
    assert env.posters.cover_calls == []


# --- cover font ------------------------------------------------------------------------


def _choose(env, font: str) -> None:
    env.settings = dataclasses.replace(env.settings, cover_font=font)


async def test_cover_uses_the_poster_title_font(env):
    env.posters.title_font = "audiowide"
    env.posters.add(1, approved=True)
    await _created(env)
    assert env.posters.fonts_drawn == ["audiowide"]
    assert env.rows["page-1"].cover_font == "audiowide"


async def test_choosing_and_resetting_the_font_redraws_the_cover_once_each(env):
    env.posters.add(1, approved=True)
    await _created(env)
    _choose(env, "orbitron")
    await env.service.tick(NOW)
    await env.service.tick(NOW)
    assert [e["image"] for e in env.edits()] == [b"cover-1"]
    assert env.posters.fonts_drawn == ["michroma", "orbitron"]
    row = env.rows["page-1"]
    assert (row.poster_id, row.cover_font) == (1, "orbitron")
    _choose(env, "")
    await env.service.tick(NOW)
    await env.service.tick(NOW)
    assert len(env.edits()) == 2 and env.posters.fonts_drawn[-1] == "michroma"
    assert env.rows["page-1"].cover_font == "michroma"


async def test_a_cover_from_before_the_font_column_counts_as_the_default_font(env):
    env.posters.add(1, approved=True)
    await _created(env)
    env.rows["page-1"] = dataclasses.replace(env.rows["page-1"], cover_font=None)
    await env.service.tick(NOW)
    assert env.edits() == []
    env.posters.title_font = "audiowide"
    await env.service.tick(NOW)
    assert len(env.edits()) == 1 and env.rows["page-1"].cover_font == "audiowide"


async def test_font_change_with_an_outdated_poster_keeps_the_cover(env):
    env.posters.add(1, approved=True)
    await _created(env)
    env.posters.add(1, approved=True, fresh=False)
    _choose(env, "orbitron")
    await env.service.tick(NOW)
    assert env.edits() == []
    row = env.rows["page-1"]
    assert (row.poster_id, row.cover_font) == (1, "michroma")


async def test_font_change_without_a_cover_edits_nothing(env):
    await _created(env)
    _choose(env, "orbitron")
    await env.service.tick(NOW)
    assert env.edits() == []


async def test_other_edits_keep_the_cover_font(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    env.posters.add(1, approved=True)
    await _created(env)
    env.events(gap_event())
    await env.service.tick(NOW)
    assert "image" not in env.edits()[0]
    assert env.rows["page-1"].cover_font == "michroma"


async def test_unreadable_font_keeps_the_cover(env):
    env.posters.add(1, approved=True)
    await _created(env)
    env.posters.font_error = RuntimeError("db down")
    await env.service.tick(NOW)
    assert env.edits() == [] and env.rows["page-1"].poster_id == 1
    env.posters.add(1, approved=False)  # blocked: the cover goes even so
    await env.service.tick(NOW)
    assert env.edits()[0]["image"] is None and env.rows["page-1"].poster_id is None


# --- refused cover ---------------------------------------------------------------------


async def test_refused_cover_at_creation_creates_without_it_once(env):
    env.refuse_images = True
    env.posters.add(1, approved=True)
    await _created(env)
    assert [("image" in c) for c in env.create_calls] == [True, False]
    row = env.rows["page-1"]
    assert row.poster_id is None
    assert row.digest == de.fields_digest(de.build_fields(full_event(), TEMPLATE, NOW), None)
    assert env.log.log_attention.await_count == 1
    await env.service.tick(NOW)
    await env.service.tick(NOW)
    assert len(env.create_calls) == 2 and env.edits() == []
    assert env.log.log_attention.await_count == 1


async def test_refused_cover_retry_failure_releases_the_claim(env):
    env.posters.add(1, approved=True)
    env.events(full_event())
    env.create_error = _bad_request()
    await env.service.tick(NOW)
    assert env.rows == {}
    assert len(env.create_calls) == 2
    assert "image" not in env.create_calls[1]


async def test_refused_cover_on_edit_edits_without_it_and_stops(env):
    env.posters.add(1, approved=False)
    await _created(env)
    env.refuse_images = True
    env.posters.add(1, approved=True)
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    assert "image" not in env.edits()[0]
    assert env.rows["page-1"].poster_id is None
    assert env.log.log_attention.await_count == 1
    await env.service.tick(NOW)
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    assert env.log.log_attention.await_count == 1


async def test_refused_cover_on_edit_removes_the_old_cover(env):
    env.posters.add(1, approved=True)
    await _created(env)
    env.refuse_images = True
    env.posters.add(2, approved=True)
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    assert env.edits()[0]["image"] is None
    assert env.rows["page-1"].poster_id is None
    await env.service.tick(NOW)
    assert len(env.edits()) == 1


async def test_refused_cover_is_tried_again_for_a_new_version(env):
    env.posters.add(1, approved=False)
    await _created(env)
    env.refuse_images = True
    env.posters.add(1, approved=True)
    await env.service.tick(NOW)
    env.refuse_images = False
    env.posters.add(2, approved=True)
    await env.service.tick(NOW)
    assert env.edits()[-1]["image"] == b"cover-2"
    assert env.rows["page-1"].poster_id == 2


# --- Discord status and fetch errors ---------------------------------------------------


async def test_active_discord_event_edit_omits_a_future_start(env):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    await _created(env)
    env.discord[900].status = disnake.GuildScheduledEventStatus.active
    env.events(gap_event())
    await env.service.tick(NOW)
    assert len(env.edits()) == 1
    assert "scheduled_start_time" not in env.edits()[0]
    assert "open slot" in env.edits()[0]["description"]


@pytest.mark.parametrize(
    "status",
    [disnake.GuildScheduledEventStatus.canceled, disnake.GuildScheduledEventStatus.completed],
)
async def test_finished_discord_event_marks_gone(env, status):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    await _created(env)
    env.discord[900].status = status
    env.events(gap_event())
    await env.service.tick(NOW)
    assert env.edits() == []
    assert env.rows["page-1"].state == de_db.GONE


@pytest.mark.parametrize("error", [_forbidden(), _http()])
async def test_fetch_failure_on_update_reports_once_and_others_go_on(env, error):
    env.settings = dataclasses.replace(env.settings, template=LINEUP_TEMPLATE)
    env.events(full_event("page-1"), full_event("page-3"))
    await env.service.tick(NOW)
    env.fetch_errors[900] = error
    env.events(gap_event("page-1"), gap_event("page-3"))
    await env.service.tick(NOW)
    await env.service.tick(NOW)
    assert env.discord[900].edits == []
    assert len(env.discord[901].edits) == 1
    assert env.rows["page-1"].state == de_db.CREATED
    assert env.log.log_attention.await_count == 1


@pytest.mark.parametrize("error", [_forbidden(), _http()])
async def test_fetch_failure_on_delete_reports_once_and_others_go_on(env, error):
    env.events(full_event("page-1"), full_event("page-3"))
    await env.service.tick(NOW)
    env.fetch_errors[900] = error
    env.events()
    await env.service.tick(NOW)
    await env.service.tick(NOW)
    assert 900 in env.discord and 901 not in env.discord
    assert env.rows["page-1"].state == de_db.CREATED and "page-3" not in env.rows
    assert env.log.log_attention.await_count == 1


# --- adoption ---------------------------------------------------------------------------


def _cached(env, discord_id: int, creator_id: int = BOT_ID) -> FakeDiscordEvent:
    """A Discord event in the gateway cache with the name and start of `full_event()`."""
    fields = de.build_fields(full_event(), TEMPLATE, NOW)
    discord_event = FakeDiscordEvent(env, discord_id, creator_id, fields.name, fields.start)
    env.discord[discord_id] = discord_event
    return discord_event


async def test_stale_claim_adopts_matching_bot_event(env):
    env.rows["page-1"] = DiscordEventRow("page-1", None, de_db.CLAIMED, "", None)
    _cached(env, 555)
    env.events(full_event())
    await env.service.tick(NOW)
    assert env.create_calls == []
    row = env.rows["page-1"]
    assert row.state == de_db.CREATED and row.discord_event_id == 555
    fields = de.build_fields(full_event(), TEMPLATE, NOW)
    assert row.digest == de.fields_digest(fields, None)
    edits = env.discord[555].edits
    assert len(edits) == 1 and edits[0]["image"] is None  # cover state made known
    await env.service.tick(NOW)
    assert env.create_calls == [] and len(edits) == 1


async def test_adoption_sends_the_approved_cover(env):
    env.posters.add(1, approved=True)
    _cached(env, 555)
    env.events(full_event())
    await env.service.tick(NOW)
    assert env.create_calls == []
    assert env.discord[555].edits[0]["image"] == b"cover-1"
    assert env.rows["page-1"].poster_id == 1
    await env.service.tick(NOW)
    assert len(env.discord[555].edits) == 1


async def test_adoption_edit_failure_retries_with_the_cover(env):
    _cached(env, 555).edit_error = _http()
    env.events(full_event())
    await env.service.tick(NOW)
    assert env.create_calls == []
    assert env.rows["page-1"].discord_event_id == 555
    env.discord[555].edit_error = None
    await env.service.tick(NOW)
    assert len(env.discord[555].edits) == 1
    assert env.discord[555].edits[0]["image"] is None
    await env.service.tick(NOW)
    assert len(env.discord[555].edits) == 1


async def test_foreign_cached_event_is_not_adopted(env):
    _cached(env, 555, creator_id=1234)
    env.events(full_event())
    await env.service.tick(NOW)
    assert len(env.created) == 1
    assert env.rows["page-1"].discord_event_id == 900
    assert env.discord[555].edits == []


async def test_referenced_cached_event_is_not_adopted(env):
    _cached(env, 555)
    env.rows["page-9"] = DiscordEventRow("page-9", 555, de_db.GONE, "", None)
    env.events(full_event())
    await env.service.tick(NOW)
    assert len(env.created) == 1
    assert env.rows["page-1"].discord_event_id == 900


async def test_two_matching_cached_events_are_not_adopted(env):
    _cached(env, 555)
    _cached(env, 556)
    env.events(full_event())
    await env.service.tick(NOW)
    assert len(env.created) == 1
    assert env.rows["page-1"].discord_event_id == 900


@pytest.mark.parametrize(
    "status",
    [disnake.GuildScheduledEventStatus.canceled, disnake.GuildScheduledEventStatus.completed],
)
async def test_finished_cached_event_is_not_adopted(env, status):
    _cached(env, 555).status = status
    env.events(full_event())
    await env.service.tick(NOW)
    assert len(env.created) == 1


async def test_cached_event_with_other_start_is_not_adopted(env):
    _cached(env, 555).scheduled_start_time = NOW
    env.events(full_event())
    await env.service.tick(NOW)
    assert len(env.created) == 1


# --- event name ------------------------------------------------------------------------


async def test_discord_event_shows_the_name_without_the_date(env):
    event = dataclasses.replace(full_event(), event_id="2026-12-05 New Year Special")
    fields = de.build_fields(event, "{title}", NOW)
    assert (fields.name, fields.description) == ("New Year Special", "New Year Special")


async def test_cover_from_before_the_title_column_is_drawn_again_once(env):
    env.posters.add(1, approved=True)
    await _created(env)
    assert env.rows["page-1"].cover_title == "Rave"
    env.rows["page-1"] = dataclasses.replace(env.rows["page-1"], cover_title=None)
    await env.service.tick(NOW)
    await env.service.tick(NOW)
    assert [e.get("image") for e in env.edits()] == [b"cover-1"]
    assert env.rows["page-1"].cover_title == "Rave"


async def test_rename_updates_the_event_and_waits_for_the_new_poster(env):
    env.posters.add(1, approved=True)
    await _created(env)
    env.events(dataclasses.replace(full_event(), event_id="2026-12-05 Special"))
    env.posters.add(1, approved=True, fresh=False)  # the poster shows the old name
    await env.service.tick(NOW)
    assert env.edits()[0]["name"] == "Special" and "image" not in env.edits()[0]
    env.posters.add(2, approved=True)
    await env.service.tick(NOW)
    assert env.edits()[1]["image"] == b"cover-2"
    assert env.rows["page-1"].cover_title == "Special"
