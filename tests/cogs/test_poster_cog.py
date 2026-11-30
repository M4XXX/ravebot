"""Tests for bot/cogs/poster_cog.py (/poster commands, history scans, listeners, loop)."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import disnake
import pytest

from bot.context import BotContext
from bot.services import activation, poster_settings
from bot.services.poster_settings import PosterSettings
from bot.ui import texts

G = 111
CHANNEL = 20
OTHER = 30


class Backgrounds:
    def __init__(self) -> None:
        self.scans: list[tuple[int, int]] = []
        self.stops: list = []  # the stop check handed to each scan
        self.release = asyncio.Event()
        self.release.set()
        self._running: set[int] = set()
        self.on_message = AsyncMock()
        self.on_raw_message_delete = AsyncMock()
        self.fail = 0  # scans that fail (return None) before one works

    def scanning(self, channel_id: int) -> bool:
        return channel_id in self._running

    async def scan(self, guild_id: int, channel_id: int, stop) -> int | None:
        self.scans.append((guild_id, channel_id))
        self.stops.append(stop)
        self._running.add(channel_id)
        try:
            await self.release.wait()
        finally:
            self._running.discard(channel_id)
        if self.fail:
            self.fail -= 1
            return None
        return 1


def _channel(cid: int, readable: bool = True) -> SimpleNamespace:
    perms = SimpleNamespace(view_channel=readable, read_message_history=readable)
    return SimpleNamespace(
        id=cid, name="posters", mention=f"<#{cid}>", permissions_for=lambda me: perms
    )


class Env:
    def __init__(self, monkeypatch) -> None:
        self.enabled = False
        self.channel_id: int | None = CHANNEL
        self.missing: list[str] = []
        self.active = True
        self.channels = {CHANNEL: _channel(CHANNEL), OTHER: _channel(OTHER)}
        self.guild = SimpleNamespace(id=G, me=object(), get_channel=self.channels.get)

        async def load(db, guild_id, intent):
            assert guild_id == G
            return PosterSettings(self.enabled, self.channel_id, True, True, intent)

        async def set_enabled(db, guild_id, on):
            self.enabled = on

        async def set_channel(db, guild_id, channel_id):
            self.channel_id = channel_id

        async def missing_requirements(db, guild, settings):
            return list(self.missing)

        async def is_active(db, guild_id):
            return self.active

        monkeypatch.setattr(poster_settings, "load", load)
        monkeypatch.setattr(poster_settings, "set_enabled", set_enabled)
        monkeypatch.setattr(poster_settings, "set_channel", set_channel)
        monkeypatch.setattr(poster_settings, "missing_requirements", missing_requirements)
        monkeypatch.setattr(activation, "is_active", is_active)

        self.backgrounds = Backgrounds()
        self.service = SimpleNamespace(
            backgrounds=self.backgrounds, reconcile=AsyncMock(), notify_changed=MagicMock()
        )
        config = SimpleNamespace(admin_user_ids=frozenset({1}))
        self.ctx = BotContext(config=config, db=MagicMock())
        self.ctx.poster_intent = True
        self.ctx.poster_service = self.service

        from bot.cogs.poster_cog import PosterCog

        self.cog = PosterCog(self.ctx)
        self.cog.bot = SimpleNamespace(guilds=[self.guild])

    async def settle(self) -> None:
        for _ in range(5):
            await asyncio.sleep(0)

    async def run(self, name: str, *args) -> str:
        inter = MagicMock()
        inter.author.id = 1
        inter.guild_id = G
        inter.guild = self.guild
        inter.response = AsyncMock()
        inter.response.is_done = MagicMock(return_value=False)
        inter.followup.send = AsyncMock()
        await getattr(self.cog, name).callback(self.cog, inter, *args)
        call = inter.followup.send.call_args or inter.response.send_message.call_args
        assert call.kwargs["ephemeral"] is True
        await self.settle()
        return call.args[0]


@pytest.fixture
def env(monkeypatch):
    return Env(monkeypatch)


# --- commands ------------------------------------------------------------------------


async def test_commands_and_admin_gate(env):
    names = {c.qualified_name for c in env.cog.get_slash_commands()}
    assert names == {"poster"}
    group = env.cog.get_slash_commands()[0]
    assert set(group.children) == {"show", "enable", "disable", "channel"}
    stranger = MagicMock()
    stranger.author.id = 99
    stranger.guild_id = G
    stranger.response.send_message = AsyncMock()
    assert await env.cog.cog_slash_command_check(stranger) is False


async def test_channel_option_takes_text_and_announcement_channels(env):
    group = env.cog.get_slash_commands()[0]
    option = group.children["channel"].option.options[0]
    assert set(option.channel_types) == {disnake.ChannelType.text, disnake.ChannelType.news}
    assert option.required is False


async def test_enable_switches_on_and_reports_what_is_missing(env):
    env.missing = [texts.POSTER_MISSING_INTENT, texts.POSTER_MISSING_CHANNEL]
    text = await env.run("poster_enable")
    assert env.enabled is True
    assert texts.POSTER_MISSING_INTENT in text and texts.POSTER_MISSING_CHANNEL in text
    assert texts.POSTER_INACTIVE_UNTIL in text
    env.service.notify_changed.assert_called()


async def test_enable_without_missing_requirements(env):
    text = await env.run("poster_enable")
    assert text == texts.POSTER_ENABLED


async def test_disable_switches_off(env):
    env.enabled = True
    assert await env.run("poster_disable") == texts.POSTER_DISABLED
    assert env.enabled is False


async def test_show(env):
    env.missing = [texts.POSTER_MISSING_INTENT]
    text = await env.run("poster_show")
    assert "off" in text and f"<#{CHANNEL}>" in text and texts.POSTER_MISSING_INTENT in text
    env.enabled, env.channel_id, env.missing = True, None, []
    text = await env.run("poster_show")
    assert "on" in text and "not set" in text and texts.POSTER_ALL_MET in text


async def test_channel_sets_reports_missing_and_scans(env):
    env.channel_id = None
    env.missing = [texts.POSTER_MISSING_MANAGEMENT_CHANNEL]
    text = await env.run("poster_channel", env.channels[OTHER])
    assert env.channel_id == OTHER
    assert f"<#{OTHER}>" in text and texts.POSTER_MISSING_MANAGEMENT_CHANNEL in text
    assert env.backgrounds.scans == [(G, OTHER)]
    env.service.notify_changed.assert_called()


async def test_same_channel_again_scans_again(env):
    await env.run("poster_channel", env.channels[CHANNEL])
    await env.run("poster_channel", env.channels[CHANNEL])
    assert env.backgrounds.scans == [(G, CHANNEL)] * 2


async def test_channel_cleared(env):
    assert await env.run("poster_channel", None) == texts.POSTER_CHANNEL_CLEARED
    assert env.channel_id is None
    assert env.backgrounds.scans == []


async def test_channel_answers_while_the_scan_runs_and_scans_once_at_a_time(env):
    env.backgrounds.release.clear()
    await env.run("poster_channel", env.channels[CHANNEL])  # returns during the scan
    await env.run("poster_channel", env.channels[CHANNEL])
    await env.cog._poster_cycle()
    await env.settle()
    assert env.backgrounds.scans == [(G, CHANNEL)]
    env.service.reconcile.assert_awaited_once()  # the loop is not held up either
    env.backgrounds.release.set()
    await env.settle()


async def test_channel_command_survives_a_failing_scan_start(env, monkeypatch):
    monkeypatch.setattr(activation, "is_active", AsyncMock(side_effect=RuntimeError("db")))
    text = await env.run("poster_channel", env.channels[OTHER])
    assert f"<#{OTHER}>" in text


@pytest.mark.parametrize(
    "name,args",
    [("poster_show", ()), ("poster_enable", ()), ("poster_disable", ()),
     ("poster_channel", (None,))],
)
async def test_maintenance_refuses_every_command(env, name, args):
    env.ctx.maintenance = "busy"
    assert await env.run(name, *args) == texts.MAINTENANCE
    assert env.enabled is False and env.channel_id == CHANNEL


# --- loop and history scan -------------------------------------------------------------


async def test_startup_scan_runs_once_and_every_cycle_reconciles(env):
    for _ in range(3):
        await env.cog._poster_cycle()
        await env.settle()
    assert env.backgrounds.scans == [(G, CHANNEL)]
    assert env.service.reconcile.await_count == 3
    env.service.notify_changed.assert_called_once()  # after the scan


@pytest.mark.parametrize("case", ["idle", "no_channel", "no_intent"])
async def test_no_scan_when_not_due(env, case):
    if case == "idle":
        env.active = False
    elif case == "no_channel":
        env.channel_id = None
    else:
        env.ctx.poster_intent = False
    await env.cog._poster_cycle()
    await env.settle()
    assert env.backgrounds.scans == []


async def test_scan_follows_activation_and_a_channel_change(env):
    env.active = False
    await env.cog._poster_cycle()
    env.active = True
    await env.cog._poster_cycle()
    await env.settle()
    env.channel_id = OTHER  # changed outside the command (setup, admin page)
    await env.cog._poster_cycle()
    await env.settle()
    env.channel_id = None
    await env.cog._poster_cycle()
    env.channel_id = OTHER
    await env.cog._poster_cycle()
    await env.settle()
    assert env.backgrounds.scans == [(G, CHANNEL), (G, OTHER), (G, OTHER)]


async def test_scan_again_once_the_channel_becomes_readable(env):
    env.channels[CHANNEL] = _channel(CHANNEL, readable=False)
    for _ in range(2):
        await env.cog._poster_cycle()
        await env.settle()
    env.channels[CHANNEL] = _channel(CHANNEL)
    await env.cog._poster_cycle()
    await env.settle()
    assert env.backgrounds.scans == [(G, CHANNEL)] * 2


async def test_maintenance_skips_the_cycle(env):
    env.ctx.maintenance = "busy"
    await env.cog._poster_cycle()
    await env.settle()
    env.service.reconcile.assert_not_awaited()
    assert env.backgrounds.scans == []


async def test_a_failing_scan_check_does_not_stop_reconcile(env, monkeypatch):
    monkeypatch.setattr(activation, "is_active", AsyncMock(side_effect=RuntimeError("db")))
    await env.cog._poster_cycle()
    env.service.reconcile.assert_awaited_once()


async def test_unload_cancels_running_scans(env):
    env.backgrounds.release.clear()
    await env.cog._poster_cycle()
    await env.settle()
    env.cog.cog_unload()
    await env.settle()
    assert not env.backgrounds.scanning(CHANNEL)


# --- listeners ---------------------------------------------------------------------------


def _message(channel_id=CHANNEL, guild=True, attachments=(object(),)):
    return SimpleNamespace(
        guild=SimpleNamespace(id=G) if guild else None,
        channel=SimpleNamespace(id=channel_id),
        attachments=list(attachments),
    )


def test_listeners_are_registered(env):
    names = {name for name, _ in env.cog.get_listeners()}
    assert names == {"on_message", "on_raw_message_delete", "on_raw_bulk_message_delete"}


async def test_messages_of_the_poster_channel_are_forwarded(env):
    message = _message()
    await env.cog.on_message(message)
    env.backgrounds.on_message.assert_awaited_once_with(message)


@pytest.mark.parametrize(
    "message", [_message(OTHER), _message(guild=False), _message(attachments=())]
)
async def test_other_messages_are_ignored(env, message):
    await env.cog.on_message(message)
    env.backgrounds.on_message.assert_not_awaited()


@pytest.mark.parametrize("listener", ["on_raw_message_delete", "on_raw_bulk_message_delete"])
async def test_deletes_are_forwarded_for_the_poster_channel_only(env, listener):
    handler = getattr(env.cog, listener)
    await handler(SimpleNamespace(guild_id=G, channel_id=OTHER, message_id=1))
    await handler(SimpleNamespace(guild_id=None, channel_id=CHANNEL, message_id=1))
    env.backgrounds.on_raw_message_delete.assert_not_awaited()
    payload = SimpleNamespace(guild_id=G, channel_id=CHANNEL, message_id=1)
    await handler(payload)
    env.backgrounds.on_raw_message_delete.assert_awaited_once_with(payload)


@pytest.mark.parametrize("case", ["no_channel", "no_intent", "maintenance", "db_error"])
async def test_events_ignored_without_the_feature(env, monkeypatch, case):
    if case == "no_channel":
        env.channel_id = None
    elif case == "no_intent":
        env.ctx.poster_intent = False
    elif case == "maintenance":
        env.ctx.maintenance = "busy"
    else:
        monkeypatch.setattr(poster_settings, "load", AsyncMock(side_effect=RuntimeError))
    await env.cog.on_message(_message())
    await env.cog.on_raw_message_delete(
        SimpleNamespace(guild_id=G, channel_id=CHANNEL, message_id=1)
    )
    env.backgrounds.on_message.assert_not_awaited()
    env.backgrounds.on_raw_message_delete.assert_not_awaited()


# --- scans and maintenance ---------------------------------------------------------------


async def _running_scan(env) -> None:
    env.backgrounds.release.clear()
    await env.cog._poster_cycle()
    await env.settle()
    assert env.backgrounds.scanning(CHANNEL)


async def test_maintenance_cancels_the_scan_and_scans_again_afterwards(env):
    await _running_scan(env)
    env.ctx.maintenance = "busy"
    await env.cog._poster_cycle()
    await env.settle()
    assert not env.backgrounds.scanning(CHANNEL)
    env.service.notify_changed.assert_not_called()
    env.ctx.maintenance = None
    env.backgrounds.release.set()
    await env.cog._poster_cycle()
    await env.settle()
    assert env.backgrounds.scans == [(G, CHANNEL)] * 2


async def test_maintenance_between_scans_leads_to_a_rescan(env):
    await env.cog._poster_cycle()
    await env.settle()
    env.ctx.maintenance = "busy"
    await env.cog._poster_cycle()
    env.ctx.maintenance = None
    await env.cog._poster_cycle()
    await env.settle()
    assert env.backgrounds.scans == [(G, CHANNEL)] * 2


@pytest.mark.parametrize(
    "listener", ["on_message", "on_raw_message_delete", "on_raw_bulk_message_delete"]
)
async def test_an_event_dropped_in_maintenance_leads_to_a_rescan(env, listener):
    """The maintenance may be over before the loop sees it."""
    await env.cog._poster_cycle()
    await env.settle()
    env.ctx.maintenance = "busy"
    event = (
        _message()
        if listener == "on_message"
        else SimpleNamespace(guild_id=G, channel_id=CHANNEL, message_id=1)
    )
    await getattr(env.cog, listener)(event)
    env.ctx.maintenance = None
    await env.cog._poster_cycle()
    await env.settle()
    assert env.backgrounds.scans == [(G, CHANNEL)] * 2


@pytest.mark.parametrize("by_command", [True, False])
async def test_a_scan_of_another_channel_cancels_the_older_one(env, by_command):
    await _running_scan(env)
    if by_command:
        await env.run("poster_channel", env.channels[OTHER])
    else:
        env.channel_id = OTHER
        await env.cog._poster_cycle()
        await env.settle()
    assert not env.backgrounds.scanning(CHANNEL)
    assert env.backgrounds.scanning(OTHER)
    assert env.backgrounds.scans == [(G, CHANNEL), (G, OTHER)]
    env.backgrounds.release.set()
    await env.settle()


async def test_clearing_the_channel_cancels_the_scan(env):
    await _running_scan(env)
    await env.run("poster_channel", None)
    assert not env.backgrounds.scanning(CHANNEL)


async def test_a_slow_scan_start_does_not_replace_a_newer_channel(env, monkeypatch):
    """The loop read the old channel; the command changes it before the loop goes on."""
    env.backgrounds.release.clear()
    load = poster_settings.load
    gate = asyncio.Event()
    calls = 0

    async def slow_first(db, guild_id, intent):
        nonlocal calls
        calls += 1
        first = calls == 1
        settings = await load(db, guild_id, intent)
        if first:
            await gate.wait()
        return settings

    monkeypatch.setattr(poster_settings, "load", slow_first)
    cycle = asyncio.create_task(env.cog._poster_cycle())
    await env.settle()
    command = asyncio.create_task(env.run("poster_channel", env.channels[OTHER]))
    await env.settle()
    gate.set()
    await asyncio.gather(cycle, command)
    await env.settle()
    assert env.backgrounds.scanning(OTHER)
    assert not env.backgrounds.scanning(CHANNEL)
    env.backgrounds.release.set()
    await env.settle()


async def test_a_short_unobserved_maintenance_leads_to_a_rescan(env):
    await env.cog._poster_cycle()
    await env.settle()
    env.ctx.maintenance = "busy"
    env.ctx.maintenance = None  # over before any loop pass or event
    await env.cog._poster_cycle()
    await env.settle()
    await env.cog._poster_cycle()
    await env.settle()
    assert env.backgrounds.scans == [(G, CHANNEL)] * 2


@pytest.mark.parametrize("ended", [False, True])
async def test_a_running_scan_is_told_to_stop_when_maintenance_starts(env, ended):
    await _running_scan(env)
    stop = env.backgrounds.stops[0]
    assert stop() is False
    env.ctx.maintenance = "busy"
    if ended:
        env.ctx.maintenance = None
    assert stop() is True
    env.ctx.maintenance = None
    env.backgrounds.release.set()
    await env.settle()
    await env.cog._poster_cycle()
    await env.settle()
    assert env.backgrounds.scans == [(G, CHANNEL)] * 2
    assert env.backgrounds.stops[1]() is False


@pytest.mark.parametrize("ended", [False, True])
@pytest.mark.parametrize("awaited", ["is_active", "load"])
async def test_no_scan_starts_if_maintenance_began_while_preparing_it(
    env, monkeypatch, awaited, ended
):
    module = activation if awaited == "is_active" else poster_settings
    real = getattr(module, awaited)

    async def interrupted(*args):
        result = await real(*args)
        env.ctx.maintenance = "busy"
        if ended:
            env.ctx.maintenance = None
        return result

    monkeypatch.setattr(module, awaited, interrupted)
    await env.cog._poster_cycle()
    await env.settle()
    assert env.backgrounds.scans == []
    monkeypatch.setattr(module, awaited, real)
    env.ctx.maintenance = None
    await env.cog._poster_cycle()
    await env.settle()
    assert env.backgrounds.scans == [(G, CHANNEL)]


async def test_a_failed_scan_is_retried_on_the_next_pass(env):
    env.backgrounds.fail = 2
    for _ in range(4):
        await env.cog._poster_cycle()
        await env.settle()
    assert env.backgrounds.scans == [(G, CHANNEL)] * 3  # two failures, then it worked
