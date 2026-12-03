"""Tests for DiscordEventService: gating and creation."""
import dataclasses
import datetime
import itertools
from unittest.mock import AsyncMock, MagicMock

import disnake
import pytest

from bot.db import discord_events as de_db
from bot.db.discord_events import DiscordEventRow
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


def _forbidden() -> disnake.Forbidden:
    return disnake.Forbidden(MagicMock(status=403, reason="x"), "Missing Permissions")


def _http() -> disnake.HTTPException:
    return disnake.HTTPException(MagicMock(status=500, reason="x"), "boom")


def full_event(page_id: str = "page-1", **kw):
    slots = [make_slot(i, dj_page_id=f"dj-{i}") for i in range(1, 4)]
    return make_event(
        event_id="Rave", page_id=page_id, date=EVENT_DATE, slot_count=3, slots=slots, **kw
    )


def open_event(page_id: str = "page-2"):
    slots = [make_slot(1, dj_page_id="dj-1"), make_slot(2), make_slot(3)]
    return make_event(page_id=page_id, date=EVENT_DATE, slot_count=3, slots=slots)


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

        async def set_created(db, event_id, discord_event_id, digest, poster_id):
            if self.set_created_error is not None:
                raise self.set_created_error
            self.rows[event_id] = DiscordEventRow(
                event_id, discord_event_id, de_db.CREATED, digest, poster_id
            )

        async def delete_row(db, event_id):
            self.rows.pop(event_id, None)

        mp.setattr("bot.services.discord_events.activation.is_active", is_active)
        mp.setattr("bot.services.discord_events.settings_store.load", load)
        for fn in (list_rows, claim, set_created, delete_row):
            mp.setattr(f"bot.services.discord_events.db_discord_events.{fn.__name__}", fn)

        self.can_manage = True
        mp.setattr(
            "bot.services.discord_events.settings_store.can_manage_events",
            lambda guild: self.can_manage,
        )

        self.create_error: Exception | None = None
        self.created: list[dict] = []

        async def create_scheduled_event(**kwargs):
            if self.create_error is not None:
                raise self.create_error
            self.created.append(kwargs)
            return MagicMock(id=next(self.ids))

        self.guild = MagicMock(id=GUILD)
        self.guild.create_scheduled_event = create_scheduled_event
        self.bot = MagicMock()
        self.bot.guilds = [self.guild]
        self.log = MagicMock(log_attention=AsyncMock())
        self.ctx = MagicMock(maintenance=False)
        self.service = de.DiscordEventService(self.bot, MagicMock(), self.log, ctx=self.ctx)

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


async def test_restart_deletes_stale_claim_and_retries(env):
    env.set_created_error = RuntimeError("db down")
    env.events(full_event())
    await env.service.tick(NOW)
    env.set_created_error = None
    restarted = de.DiscordEventService(env.bot, MagicMock(), env.log, ctx=env.ctx)
    await restarted.tick(NOW)
    assert len(env.created) == 2
    assert env.rows["page-1"].state == de_db.CREATED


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
