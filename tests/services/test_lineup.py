"""Tests for bot/services/lineup.py — upcoming event, snapshot and LineupService."""
import asyncio
import datetime
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import disnake
import pytest

from bot.services.lineup import (
    LINEUP_DEBOUNCE_SECONDS,
    LineupService,
    event_snapshot,
    future_events,
    upcoming_event,
)
from bot.ui.embeds import LineupUpdateEmbed
from tests.fake_events import fake_events
from tests.notion.factories import make_event, make_slot

TODAY = datetime.date(2026, 11, 6)
GUILD = 123456789


def _ev(page_id: str, date: datetime.date, **kw: object):
    return make_event(event_id=page_id, page_id=page_id, date=date, **kw)


class FakeConfig:
    def __init__(self, **values: str) -> None:
        self.values: dict[str, str | None] = {"dj_channel": "111", **values}

    async def get(self, db, guild_id, key):
        return self.values.get(key)

    async def set(self, db, guild_id, key, value):
        self.values[key] = value

    async def delete(self, db, guild_id, key):
        self.values.pop(key, None)


def _service(
    cfg: FakeConfig | None = None,
    channel: MagicMock | None = None,
    events: list | None = None,
):
    cfg = cfg or FakeConfig()
    channel = channel if channel is not None else MagicMock(send=AsyncMock())
    bot = MagicMock()
    bot.guilds = [MagicMock(id=GUILD)]
    bot.get_channel = MagicMock(return_value=channel)
    log = MagicMock(post_error=AsyncMock(), log_attention=AsyncMock())
    fake_events.list_events = AsyncMock(return_value=events or [])
    notion = MagicMock()
    service = LineupService(bot=bot, db=MagicMock(), log_service=log)
    return service, cfg, channel, log, notion


def _patched(cfg: FakeConfig):
    return (
        patch("bot.services.lineup.get_value", new=cfg.get),
        patch("bot.services.lineup.set_value", new=cfg.set),
        patch("bot.services.lineup._today", return_value=TODAY),
    )


class _Ctx:
    def __init__(self, cfg: FakeConfig) -> None:
        self.ps = _patched(cfg)

    def __enter__(self):
        for p in self.ps:
            p.start()

    def __exit__(self, *a):
        for p in self.ps:
            p.stop()


def test_debounce_constant() -> None:
    assert LINEUP_DEBOUNCE_SECONDS == 45


def test_upcoming_event_skips_done_canceled_and_past() -> None:
    events = [
        _ev("past", datetime.date(2026, 11, 5)),
        _ev("done", datetime.date(2026, 11, 6), status="Done"),
        _ev("canc", datetime.date(2026, 11, 7), status="Canceled"),
        _ev("later", datetime.date(2026, 11, 20)),
        _ev("next", datetime.date(2026, 11, 14)),
    ]
    assert upcoming_event(events, TODAY).page_id == "next"


def test_upcoming_event_includes_today_and_none() -> None:
    assert upcoming_event([_ev("t", TODAY)], TODAY).page_id == "t"
    assert upcoming_event([_ev("p", datetime.date(2026, 1, 1))], TODAY) is None


def test_future_events_sorted_and_filtered() -> None:
    events = [
        _ev("b", datetime.date(2026, 11, 20)),
        _ev("x", datetime.date(2026, 11, 14), status="Done"),
        _ev("a", datetime.date(2026, 11, 14), start=datetime.time(18, 0)),
        _ev("c", datetime.date(2026, 11, 14), start=datetime.time(21, 0)),
    ]
    assert [e.page_id for e in future_events(events, TODAY)] == ["a", "c", "b"]


def test_event_snapshot_none() -> None:
    assert event_snapshot(None) == "none"


def test_event_snapshot_sensitivity() -> None:
    d = datetime.date(2026, 11, 14)
    base = _ev("e", d, slot_count=2, slots=[make_slot(1), make_slot(2)])
    snap = event_snapshot(base)
    booked = _ev("e", d, slot_count=2, slots=[make_slot(1, dj_page_id="dj"), make_slot(2)])
    assert event_snapshot(booked) != snap
    assert event_snapshot(_ev("e", d, slot_count=2, slots=[make_slot(1)])) != snap
    assert event_snapshot(_ev("e", d, slot_count=3, slots=[make_slot(1), make_slot(2)])) != snap
    assert event_snapshot(
        _ev("e", d, slot_count=2, slots=[make_slot(1), make_slot(2)], start=datetime.time(21, 0))
    ) != snap
    assert event_snapshot(
        _ev("e", d, slot_count=2, slots=[make_slot(1), make_slot(2)], slot_minutes=30)
    ) != snap
    assert event_snapshot(
        _ev("e", d, slot_count=2, slots=[make_slot(1), make_slot(2)], status="Done")
    ) == snap


@pytest.mark.asyncio
async def test_refresh_posts_once_for_changed_snapshot() -> None:
    event = _ev("e", datetime.date(2026, 11, 14), slots=[make_slot(1, dj_page_id="d", dj_name="A")])
    service, cfg, channel, _log, _n = _service()
    with _Ctx(cfg):
        assert await service.refresh([event]) is True
        assert await service.refresh([event]) is False
    channel.send.assert_awaited_once()
    embed = channel.send.call_args.kwargs["embed"]
    assert isinstance(embed, LineupUpdateEmbed)
    assert cfg.values["lineup_post_snapshot"] == event_snapshot(event)


@pytest.mark.asyncio
async def test_refresh_posts_new_upcoming_when_first_becomes_done() -> None:
    first = _ev("a", datetime.date(2026, 11, 14))
    second = _ev("b", datetime.date(2026, 11, 21))
    service, cfg, channel, _log, _n = _service()
    with _Ctx(cfg):
        await service.refresh([first, second])
        first_done = _ev("a", datetime.date(2026, 11, 14), status="Done")
        assert await service.refresh([first_done, second]) is True
    assert channel.send.await_count == 2
    assert channel.send.call_args.kwargs["embed"].footer.text == "b"


@pytest.mark.asyncio
async def test_refresh_without_upcoming_posts_nothing() -> None:
    service, cfg, channel, _log, _n = _service()
    with _Ctx(cfg):
        assert await service.refresh([_ev("p", datetime.date(2026, 1, 1))]) is False
    channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_refresh_loads_events_when_none() -> None:
    event = _ev("e", datetime.date(2026, 11, 14))
    service, cfg, channel, _log, notion = _service(events=[event])
    with _Ctx(cfg):
        assert await service.refresh() is True
    fake_events.list_events.assert_awaited_once()


@pytest.mark.asyncio
async def test_notify_changed_merges_burst_into_one_refresh() -> None:
    service, cfg, _c, _l, _n = _service()
    service.refresh = AsyncMock(return_value=False)  # type: ignore[method-assign]
    with patch("bot.services.lineup.asyncio.sleep", new=AsyncMock()) as sleep:
        for _ in range(5):
            service.notify_changed()
        assert service._task is not None
        await service._task
    service.refresh.assert_awaited_once_with()
    sleep.assert_awaited_once_with(LINEUP_DEBOUNCE_SECONDS)


@pytest.mark.asyncio
async def test_notify_changed_after_completion_schedules_again() -> None:
    service, cfg, _c, _l, _n = _service()
    service.refresh = AsyncMock(return_value=False)  # type: ignore[method-assign]
    with patch("bot.services.lineup.asyncio.sleep", new=AsyncMock()):
        service.notify_changed()
        await service._task
        service.notify_changed()
        await service._task
    assert service.refresh.await_count == 2


@pytest.mark.asyncio
async def test_notify_changed_swallows_refresh_errors() -> None:
    service, cfg, _c, _l, _n = _service()
    service.refresh = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
    with patch("bot.services.lineup.asyncio.sleep", new=AsyncMock()):
        service.notify_changed()
        await service._task


@pytest.mark.asyncio
async def test_concurrent_refresh_posts_once() -> None:
    event = _ev("e", datetime.date(2026, 11, 14))
    service, cfg, channel, _log, _n = _service()

    async def slow_send(**_kw: object) -> None:
        await asyncio.sleep(0)

    channel.send = AsyncMock(side_effect=slow_send)
    with _Ctx(cfg):
        results = await asyncio.gather(*(service.refresh([event]) for _ in range(5)))
    assert results.count(True) == 1
    channel.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_unset_channel_stores_snapshot_and_posts_admin_error_once() -> None:
    event = _ev("e", datetime.date(2026, 11, 14))
    cfg = FakeConfig()
    cfg.values["dj_channel"] = None
    service, cfg, channel, log, _n = _service(cfg=cfg)
    with _Ctx(cfg):
        assert await service.refresh([event]) is False
        assert await service.refresh([event]) is False
    channel.send.assert_not_awaited()
    assert cfg.values["lineup_post_snapshot"] == event_snapshot(event)
    log.log_attention.assert_awaited_once_with(
        "Something failed",
        "The lineup could not be posted because no DJ channel is set.",
        "Run /setup again to set the DJ channel.",
    )


@pytest.mark.asyncio
async def test_http_exception_keeps_snapshot_and_retries() -> None:
    event = _ev("e", datetime.date(2026, 11, 14))
    service, cfg, channel, _log, _n = _service()
    channel.send = AsyncMock(side_effect=disnake.HTTPException(MagicMock(status=500), "x"))
    with _Ctx(cfg):
        assert await service.refresh([event]) is False
        assert "lineup_post_snapshot" not in cfg.values
        channel.send = AsyncMock()
        assert await service.refresh([event]) is True
    assert cfg.values["lineup_post_snapshot"] == event_snapshot(event)


@pytest.mark.asyncio
async def test_missing_channel_returns_false_without_storing() -> None:
    event = _ev("e", datetime.date(2026, 11, 14))
    service, cfg, _c, _l, _n = _service()
    service.bot.get_channel = MagicMock(return_value=None)
    with _Ctx(cfg):
        assert await service.refresh([event]) is False
    assert "lineup_post_snapshot" not in cfg.values


@pytest.mark.asyncio
async def test_post_event_posts_with_view_and_stores_snapshot_for_upcoming() -> None:
    event = _ev("e", datetime.date(2026, 11, 14))
    later = _ev("l", datetime.date(2026, 11, 21))
    service, cfg, channel, _log, _n = _service(events=[event, later])
    service.view = MagicMock()
    with _Ctx(cfg):
        assert await service.post_event(event) is True
        assert cfg.values["lineup_post_snapshot"] == event_snapshot(event)
        cfg.values.pop("lineup_post_snapshot")
        assert await service.post_event(later) is True
        assert "lineup_post_snapshot" not in cfg.values
    assert channel.send.call_args_list[0].kwargs["view"] is service.view


@pytest.mark.asyncio
async def test_post_event_false_when_channel_unset() -> None:
    cfg = FakeConfig()
    cfg.values["dj_channel"] = None
    service, cfg, channel, _l, _n = _service(cfg=cfg)
    with _Ctx(cfg):
        assert await service.post_event(_ev("e", datetime.date(2026, 11, 14))) is False
    channel.send.assert_not_awaited()


def test_event_snapshot_duplicate_rows_do_not_raise_and_use_lowest_page_id() -> None:
    d = datetime.date(2026, 11, 14)
    a = _ev("e", d, slot_count=1, slots=[
        make_slot(1, dj_page_id="dj", page_id="p2"), make_slot(1, page_id="p1")])
    b = _ev("e", d, slot_count=1, slots=[
        make_slot(1, page_id="p1"), make_slot(1, dj_page_id="dj", page_id="p2")])
    c = _ev("e", d, slot_count=1, slots=[
        make_slot(1, dj_page_id="dj", page_id="p1"), make_slot(1, page_id="p2")])
    assert event_snapshot(a) == event_snapshot(b)
    assert event_snapshot(c) != event_snapshot(a)


def test_snapshot_changes_with_location_genre_and_notes() -> None:
    assert event_snapshot(make_event(location="A")) != event_snapshot(make_event(location="B"))
    assert event_snapshot(make_event(genre="A")) != event_snapshot(make_event(genre="B"))
    assert event_snapshot(make_event(notes="A")) != event_snapshot(make_event(notes="B"))


# --- replacing the previous lineup post in the DJ channel -------------------

from bot.db.dj_channel_posts import LineupPost  # noqa: E402

_CHANNEL_ID = 111


class FakeDjChannel:
    """Behaves like a real channel: last_message_id follows every send."""

    def __init__(self, log: list, last_message_id: int | None = 500) -> None:
        self.id = _CHANNEL_ID
        self.log = log
        self.last_message_id = last_message_id
        self.next_id = 1000
        self.send_error: Exception | None = None
        self.delete_error: Exception | None = None
        self.deleted: list[int] = []
        self.edit_error: Exception | None = None
        self.edits: list[tuple[int, dict]] = []
        self.messages: list = []  # the history, for the search
        self.history_error: Exception | None = None

    async def send(self, **kwargs):
        if self.send_error is not None:
            raise self.send_error
        self.log.append("send")
        self.next_id += 1
        self.last_message_id = self.next_id
        return MagicMock(id=self.next_id)

    def get_partial_message(self, message_id: int):
        async def _delete():
            self.log.append("delete")
            if self.delete_error is not None:
                raise self.delete_error
            self.deleted.append(message_id)

        async def _edit(**kwargs):
            self.log.append("edit")
            if self.edit_error is not None:
                raise self.edit_error
            self.edits.append((message_id, kwargs))

        return MagicMock(id=message_id, delete=_delete, edit=_edit)

    async def history(self, limit=100):
        assert limit is None
        if self.history_error is not None:
            raise self.history_error
        for message in self.messages:
            yield message


class FakeStore:
    """The recorded lineup posts; `record` is the newest one."""

    def __init__(self, log: list, record: LineupPost | None = None) -> None:
        self.log = log
        self.posts: dict[int, LineupPost] = {} if record is None else {record.message_id: record}
        self.get_error: Exception | None = None
        self.set_error: Exception | None = None

    @property
    def record(self) -> LineupPost | None:
        return self.posts[max(self.posts)] if self.posts else None

    async def list(self, db, channel_id):
        if self.get_error is not None:
            raise self.get_error
        found = [p for p in self.posts.values() if p.channel_id == channel_id]
        return sorted(found, key=lambda p: -p.message_id)

    async def add(self, db, channel_id, event_id, message_id, snapshot):
        if self.set_error is not None:
            raise self.set_error
        self.log.append("set")
        self.posts[message_id] = LineupPost(channel_id, event_id, message_id, snapshot)

    async def set_snapshot(self, db, message_id, snapshot):
        self.posts[message_id] = replace(self.posts[message_id], snapshot=snapshot)

    async def forget(self, db, message_ids):
        for message_id in message_ids:
            self.posts.pop(message_id, None)


def _tidy(record: LineupPost | None = None, last_message_id: int | None = 500):
    log: list = []
    channel = FakeDjChannel(log, last_message_id)
    store = FakeStore(log, record)
    service, cfg, _c, _l, _n = _service(channel=channel)
    return service, cfg, channel, store, log


class _Tidy(_Ctx):
    def __init__(self, cfg: FakeConfig, store: FakeStore) -> None:
        super().__init__(cfg)
        self.ps = (
            *self.ps,
            patch("bot.services.lineup.list_posts", new=store.list),
            patch("bot.services.lineup.add_post", new=store.add),
            patch("bot.services.lineup.set_snapshot", new=store.set_snapshot),
            patch("bot.services.lineup.forget_posts", new=store.forget),
            patch("bot.services.lineup.delete_value", new=cfg.delete),
        )


_EV = _ev("e", datetime.date(2026, 11, 14))
_OLD = LineupPost(_CHANNEL_ID, "e", 500, "")


@pytest.mark.asyncio
async def test_first_post_stores_record_without_delete() -> None:
    service, cfg, channel, store, log = _tidy(None)
    with _Tidy(cfg, store):
        assert await service.refresh([_EV]) is True
    assert store.record == LineupPost(_CHANNEL_ID, "e", 1001, event_snapshot(_EV))
    assert channel.deleted == []
    assert log == ["send", "set"]


@pytest.mark.asyncio
async def test_same_event_replaces_old_post_after_send() -> None:
    service, cfg, channel, store, log = _tidy(_OLD)
    with _Tidy(cfg, store):
        assert await service.post_event(_EV) is True
    assert log == ["send", "set", "delete"]
    assert channel.deleted == [500]
    assert store.record == LineupPost(_CHANNEL_ID, "e", 1001, event_snapshot(_EV))


@pytest.mark.asyncio
async def test_person_wrote_after_keeps_old_post() -> None:
    service, cfg, channel, store, log = _tidy(_OLD, last_message_id=777)
    with _Tidy(cfg, store):
        assert await service.post_event(_EV) is True
    assert channel.deleted == [] and "delete" not in log
    assert store.record.message_id == 1001


@pytest.mark.asyncio
async def test_record_of_another_event_is_replaced_without_delete() -> None:
    service, cfg, channel, store, log = _tidy(LineupPost(_CHANNEL_ID, "other", 500, ""))
    with _Tidy(cfg, store):
        assert await service.post_event(_EV) is True
    assert "delete" not in log
    assert store.record == LineupPost(_CHANNEL_ID, "e", 1001, event_snapshot(_EV))


@pytest.mark.asyncio
async def test_send_failure_keeps_record_and_deletes_nothing() -> None:
    service, cfg, channel, store, log = _tidy(_OLD)
    channel.send_error = disnake.HTTPException(MagicMock(status=500), "x")
    with _Tidy(cfg, store):
        assert await service._send(GUILD, _EV) == "failed"
    assert store.record == _OLD
    assert log == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error", [disnake.NotFound(MagicMock(status=404), "gone"), RuntimeError("boom")]
)
async def test_delete_failure_is_swallowed(error: Exception) -> None:
    service, cfg, channel, store, log = _tidy(_OLD)
    channel.delete_error = error
    with _Tidy(cfg, store):
        assert await service._send(GUILD, _EV) == "sent"
    assert log == ["send", "set", "delete"]
    assert store.record.message_id == 1001


@pytest.mark.asyncio
async def test_unknown_last_message_id_does_not_delete() -> None:
    service, cfg, channel, store, log = _tidy(_OLD, last_message_id=None)
    with _Tidy(cfg, store):
        assert await service._send(GUILD, _EV) == "sent"
    assert "delete" not in log


@pytest.mark.asyncio
async def test_new_service_instance_replaces_after_restart() -> None:
    service, cfg, channel, store, log = _tidy(_OLD)
    with _Tidy(cfg, store):
        assert await service._send(GUILD, _EV) == "sent"
        assert channel.deleted == [500]
        fresh = LineupService(bot=service.bot, db=MagicMock(), log_service=service.log_service)
        assert await fresh._send(GUILD, _EV) == "sent"
    assert channel.deleted == [500, 1001]


@pytest.mark.asyncio
async def test_refresh_replaces_too() -> None:
    service, cfg, channel, store, log = _tidy(_OLD)
    with _Tidy(cfg, store):
        assert await service.refresh([_EV]) is True
    assert log == ["send", "set", "delete"]


@pytest.mark.asyncio
async def test_record_read_failure_counts_as_no_record() -> None:
    service, cfg, channel, store, log = _tidy(_OLD)
    store.get_error = RuntimeError("db down")
    with _Tidy(cfg, store):
        assert await service._send(GUILD, _EV) == "sent"
    assert log == ["send", "set"]


@pytest.mark.asyncio
async def test_record_write_failure_keeps_result_and_deletes_nothing() -> None:
    service, cfg, channel, store, log = _tidy(_OLD)
    store.set_error = RuntimeError("db down")
    with _Tidy(cfg, store):
        assert await service._send(GUILD, _EV) == "sent"
    assert log == ["send"]
    assert store.record == _OLD


@pytest.mark.asyncio
async def test_delete_not_found_is_not_a_warning_but_other_errors_are(caplog) -> None:
    service, cfg, channel, store, log = _tidy(_OLD)
    channel.delete_error = disnake.NotFound(MagicMock(status=404), "gone")
    with _Tidy(cfg, store), caplog.at_level("DEBUG", logger="bot.services.lineup"):
        assert await service._send(GUILD, _EV) == "sent"
    assert store.record.message_id == 1001
    assert [r for r in caplog.records if r.levelname == "WARNING"] == []

    caplog.clear()
    channel.last_message_id = 1001
    channel.delete_error = RuntimeError("boom")
    with _Tidy(cfg, store), caplog.at_level("DEBUG", logger="bot.services.lineup"):
        assert await service._send(GUILD, _EV) == "sent"
    assert [r.levelname for r in caplog.records if r.levelname == "WARNING"] == ["WARNING"]


def _full(page_id: str, date: datetime.date):
    return _ev(page_id, date, slot_count=1, slots=[make_slot(1, dj_page_id="d", dj_name="A")])


@pytest.mark.asyncio
async def test_refresh_skips_fully_booked_events() -> None:
    full = _full("full", datetime.date(2026, 11, 7))
    free = _ev("free", datetime.date(2026, 11, 14))
    service, cfg, channel, _log, _n = _service()
    with _Ctx(cfg):
        assert await service.refresh([full, free]) is True
    assert cfg.values["lineup_post_snapshot"] == event_snapshot(free)
    channel.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_refresh_posts_nothing_when_all_are_full() -> None:
    service, cfg, channel, _log, _n = _service()
    with _Ctx(cfg):
        assert await service.refresh([_full("full", datetime.date(2026, 11, 7))]) is False
    channel.send.assert_not_awaited()


# --- the last booked slot and other events without a new post ------------------------

_A = datetime.date(2026, 11, 14)
_B = datetime.date(2026, 11, 21)


def _a(dj: str | None):
    return _ev("a", _A, slot_count=1, slots=[make_slot(1, dj_page_id=dj, dj_name=dj)])


def _rows(kwargs: dict) -> str:
    return " ".join(f.value for f in kwargs["embed"].fields)


@pytest.mark.asyncio
async def test_last_booked_slot_updates_the_old_post_before_the_next_event_is_posted() -> None:
    service, cfg, channel, store, log = _tidy()
    free = _ev("b", _B)
    with _Tidy(cfg, store):
        assert await service.refresh([_a(None), free]) is True
        old = store.record.message_id
        log.clear()
        assert await service.refresh([_a("Mara"), free]) is True
        assert log == ["edit", "send", "set"]
        ((edited, kwargs),) = channel.edits
        assert edited == old and "Mara" in _rows(kwargs) and "open slot" not in _rows(kwargs)
        assert kwargs.keys() == {"embed"}  # the button under the post stays
        assert store.record.event_id == "b" and channel.deleted == []
        assert await service.refresh([_a("Mara"), free]) is False
    assert len(channel.edits) == 1


@pytest.mark.asyncio
async def test_old_post_is_updated_when_every_event_is_full() -> None:
    service, cfg, channel, store, _log = _tidy()
    with _Tidy(cfg, store):
        await service.refresh([_a(None)])
        assert await service.refresh([_a("Mara")]) is False
        await service.refresh([_a("Nova")])  # a swap in a full event
    assert [_rows(k).count("Nova") for _, k in channel.edits] == [0, 1]


@pytest.mark.asyncio
async def test_only_the_latest_post_of_an_event_is_updated_and_a_reopened_one_is_posted() -> None:
    service, cfg, channel, store, _log = _tidy()
    store.posts = {i: LineupPost(_CHANNEL_ID, "a", i, "") for i in (10, 20)}
    free = _ev("b", _B)
    with _Tidy(cfg, store):
        await service.refresh([_a("Mara"), free])
        assert [m for m, _ in channel.edits] == [20]
        assert await service.refresh([_a(None), free]) is True
    assert store.record.event_id == "a" and len(channel.edits) == 1


@pytest.mark.asyncio
async def test_past_and_canceled_events_are_not_updated() -> None:
    service, cfg, channel, store, _log = _tidy()
    store.posts = {
        10: LineupPost(_CHANNEL_ID, "past", 10, ""), 20: LineupPost(_CHANNEL_ID, "gone", 20, "")
    }
    events = [
        _ev("past", datetime.date(2026, 11, 5)), _ev("gone", _A, status="Canceled"), _ev("b", _B)
    ]
    with _Tidy(cfg, store):
        await service.refresh(events)
    assert channel.edits == []


@pytest.mark.asyncio
async def test_a_failed_edit_is_retried_and_never_stops_the_new_post() -> None:
    service, cfg, channel, store, _log = _tidy()
    free = _ev("b", _B)
    with _Tidy(cfg, store):
        await service.refresh([_a(None), free])
        channel.edit_error = disnake.HTTPException(MagicMock(status=500), "x")
        assert await service.refresh([_a("Mara"), free]) is True
        channel.edit_error = None
        assert await service.refresh([_a("Mara"), free]) is False
        assert len(channel.edits) == 1


@pytest.mark.asyncio
async def test_a_post_deleted_by_hand_is_forgotten() -> None:
    service, cfg, channel, store, _log = _tidy()
    with _Tidy(cfg, store):
        await service.refresh([_a(None)])
        channel.edit_error = disnake.NotFound(MagicMock(status=404), "gone")
        await service.refresh([_a("Mara")])
    assert store.posts == {}


# --- clean old messages ----------------------------------------------------------------

from bot.services.lineup import (  # noqa: E402
    BOOK_BUTTON_ID,
    CLEAN_KEY,
    SEARCHED_KEY,
    clean_old_enabled,
    is_lineup_post,
    set_clean_old,
)

BOT = 42


def _message(message_id: int, author: int = BOT, button: str | None = BOOK_BUTTON_ID):
    rows = [SimpleNamespace(children=[SimpleNamespace(custom_id=button)])] if button else []
    return SimpleNamespace(id=message_id, author=SimpleNamespace(id=author), components=rows)


def _cleaner(*recorded: int, last_message_id: int | None = 777):
    service, cfg, channel, store, log = _tidy(last_message_id=last_message_id)
    service.bot.user = SimpleNamespace(id=BOT)
    cfg.values |= {CLEAN_KEY: "true", SEARCHED_KEY: str(_CHANNEL_ID), "bot_active": "true"}
    store.posts = {i: LineupPost(_CHANNEL_ID, f"old{i}", i, "") for i in recorded}
    return service, cfg, channel, store, log


def test_is_lineup_post() -> None:
    assert is_lineup_post(_message(1), BOT)
    assert not is_lineup_post(_message(1, author=7), BOT)
    assert not is_lineup_post(_message(1, button="other"), BOT)
    assert not is_lineup_post(_message(1, button=None), BOT)  # e.g. a cancel notice


def test_the_real_lineup_view_has_the_button_the_search_looks_for() -> None:
    from bot.ui.views import LineupPostView

    loop = asyncio.new_event_loop()
    try:
        async def ids() -> list:
            return [c.custom_id for c in LineupPostView(MagicMock()).children]

        assert loop.run_until_complete(ids()) == [BOOK_BUTTON_ID]
    finally:
        loop.close()


@pytest.mark.asyncio
async def test_clean_is_off_by_default_and_keeps_old_posts() -> None:
    service, cfg, channel, store, _log = _cleaner(10, 20)
    del cfg.values[CLEAN_KEY]
    with _Tidy(cfg, store):
        assert await clean_old_enabled(None, GUILD) is False
        assert await service.refresh([_EV]) is True
    assert service._clean_task is None and channel.deleted == []
    assert set(store.posts) == {10, 20, 1001}


@pytest.mark.asyncio
async def test_clean_keeps_only_the_new_post_although_people_wrote() -> None:
    service, cfg, channel, store, log = _cleaner(10, 20)
    with _Tidy(cfg, store):
        assert await service.refresh([_EV]) is True
        await service._clean_task
        assert channel.deleted == [10, 20] and set(store.posts) == {1001}
        assert log.index("send") < log.index("delete")
        assert await service.post_event(_ev("later", _B)) is True  # /post lineup update
        channel.messages = [_message(1002), _message(1001)]
        await service._clean_task
    assert set(store.posts) == {1002}


@pytest.mark.asyncio
async def test_failed_send_cleans_nothing() -> None:
    service, cfg, channel, store, _log = _cleaner(10, 20)
    channel.send_error = disnake.HTTPException(MagicMock(status=500), "x")
    with _Tidy(cfg, store):
        assert await service.refresh([_EV]) is False
    assert service._clean_task is None and channel.deleted == []


@pytest.mark.asyncio
async def test_switching_on_searches_the_history_and_spares_other_messages() -> None:
    service, cfg, channel, store, _log = _cleaner(30)
    channel.messages = [
        _message(40, author=7, button=None), _message(30), _message(25, button=None),
        _message(20), _message(15, button="other"), _message(10),
    ]
    with _Tidy(cfg, store):
        await set_clean_old(None, GUILD, True)
        assert SEARCHED_KEY not in cfg.values
        service.schedule_clean()
        await service._clean_task
    assert channel.deleted == [10, 20] and set(store.posts) == {30}
    assert cfg.values[SEARCHED_KEY] == str(_CHANNEL_ID)


@pytest.mark.asyncio
async def test_newest_record_deleted_by_hand_keeps_the_newest_existing_post() -> None:
    service, cfg, channel, store, _log = _cleaner(10, 20, 30)
    del cfg.values[SEARCHED_KEY]
    channel.messages = [_message(20), _message(10)]
    with _Tidy(cfg, store):
        service.schedule_clean()
        await service._clean_task
    assert channel.deleted == [10]


@pytest.mark.asyncio
async def test_unreadable_history_deletes_the_recorded_posts_and_searches_again_later() -> None:
    service, cfg, channel, store, _log = _cleaner(10, 20)
    del cfg.values[SEARCHED_KEY]
    channel.history_error = disnake.Forbidden(MagicMock(status=403), "no")
    with _Tidy(cfg, store):
        service.schedule_clean()
        await service._clean_task
    assert channel.deleted == [10] and SEARCHED_KEY not in cfg.values


@pytest.mark.asyncio
async def test_switching_off_stops_a_running_clean() -> None:
    service, cfg, channel, store, _log = _cleaner(10, 20, 30, 40)
    real = channel.get_partial_message

    def partial(message_id):
        cfg.values[CLEAN_KEY] = "false"
        return real(message_id)

    channel.get_partial_message = partial
    with _Tidy(cfg, store):
        service.schedule_clean()
        await service._clean_task
    assert channel.deleted == [10]


@pytest.mark.asyncio
async def test_a_failed_delete_is_tried_again_at_the_next_post() -> None:
    service, cfg, channel, store, _log = _cleaner(10)
    channel.delete_error = disnake.HTTPException(MagicMock(status=500), "x")
    with _Tidy(cfg, store):
        await service.refresh([_EV])
        await service._clean_task
        assert set(store.posts) == {10, 1001}
        channel.delete_error = None
        await service.refresh([_ev("e", _A, location="New")])
        await service._clean_task
    assert channel.deleted == [10, 1001] and set(store.posts) == {1002}


@pytest.mark.asyncio
async def test_a_clean_asked_for_during_a_run_runs_again() -> None:
    service, cfg, _channel, store, _log = _cleaner()
    runs = 0

    async def clean() -> None:
        nonlocal runs
        runs += 1
        if runs == 1:
            service.schedule_clean()

    service._clean = clean  # type: ignore[method-assign]
    service.schedule_clean()
    await service._clean_task
    assert runs == 2


@pytest.mark.asyncio
async def test_clean_does_nothing_while_the_bot_is_idle() -> None:
    service, cfg, channel, store, _log = _cleaner(10, 20)
    with _Tidy(cfg, store), patch(
        "bot.services.lineup.activation.is_active", new=AsyncMock(return_value=False)
    ):
        service.schedule_clean()
        await service._clean_task
    assert channel.deleted == []
