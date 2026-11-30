"""Tests for bot/services/poster_backgrounds.py (fake channel, in-memory repository)."""
import asyncio
import datetime
import io
import threading
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import disnake
import httpx
import pytest
from PIL import Image

from bot.db import posters
from bot.db.posters import Background
from bot.services import logo
from bot.services import poster_backgrounds as pb
from bot.services.poster_backgrounds import (
    BackgroundError,
    BackgroundService,
    prepare_background,
)

G = 1
C = 20
BOT_ID = 999
MB = 1024 * 1024
T0 = datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC)


def image_bytes(fmt="PNG", size=(64, 48), color=(200, 30, 30), **kwargs) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt, **kwargs)
    return buf.getvalue()


GOOD = image_bytes()


def url(attachment_id: int) -> str:
    return f"https://cdn.discordapp.com/attachments/{C}/{attachment_id}/bg.png"


def attachment(attachment_id, content_type="image/png", size=1000, link=None):
    return SimpleNamespace(
        id=attachment_id,
        content_type=content_type,
        size=size,
        url=link or url(attachment_id),
    )


def message(message_id, *attachments, minutes=0, guild_id=G, author_id=1):
    return SimpleNamespace(
        id=message_id,
        guild=None if guild_id is None else SimpleNamespace(id=guild_id),
        channel=SimpleNamespace(id=C),
        created_at=T0 + datetime.timedelta(minutes=minutes),
        attachments=list(attachments),
        author=SimpleNamespace(id=author_id),
    )


def http_error(cls, status):
    return cls(SimpleNamespace(status=status, reason="x"), "x")


class Channel:
    id = C

    def __init__(self, *messages):
        self.messages = {m.id: m for m in messages}
        self.errors: dict[int, Exception] = {}
        self.history_error: Exception | None = None
        self.history_limits: list = []
        self.fetched: list[int] = []

    def history(self, *, limit=100):
        self.history_limits.append(limit)

        async def walk():
            for item in list(self.messages.values()):
                yield item
            if self.history_error is not None:
                raise self.history_error

        return walk()

    async def fetch_message(self, message_id):
        self.fetched.append(message_id)
        if message_id in self.errors:
            raise self.errors[message_id]
        if message_id not in self.messages:
            raise http_error(disnake.NotFound, 404)
        return self.messages[message_id]


class Bot:
    user = SimpleNamespace(id=BOT_ID)

    def __init__(self, channel):
        self.channel = channel
        self.fetch_channel = AsyncMock(side_effect=http_error(disnake.NotFound, 404))

    def get_channel(self, channel_id):
        if self.channel is not None and channel_id == self.channel.id:
            return self.channel
        return None


@pytest.fixture
def repo(monkeypatch):
    rows: dict[int, Background] = {}

    async def upsert_background(db, background):
        old = rows.get(background.attachment_id)
        if old is not None:
            background = replace(background, state=old.state, last_used_at=old.last_used_at)
        rows[background.attachment_id] = background

    async def list_backgrounds(db, guild_id):
        found = [b for b in rows.values() if b.guild_id == guild_id]
        return sorted(found, key=lambda b: (b.posted_at, b.attachment_id), reverse=True)

    async def set_background_state(db, attachment_id, state):
        rows[attachment_id] = replace(rows[attachment_id], state=state)

    async def mark_background_used(db, attachment_id):
        raise AssertionError("take must not mark an image used")

    for func in (upsert_background, list_backgrounds, set_background_state, mark_background_used):
        monkeypatch.setattr(posters, func.__name__, func)
    return rows


@pytest.fixture
def web(monkeypatch):
    """Serve downloads from a dict url -> bytes, status code or exception."""
    files: dict = {}
    requests: list[str] = []
    real = logo.download_attachment

    def handler(request):
        requests.append(str(request.url))
        answer = files.get(str(request.url), 404)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            return httpx.Response(answer)
        return httpx.Response(200, content=answer)

    async def download(item, **kwargs):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await real(item, client=client, **kwargs)

    monkeypatch.setattr(logo, "download_attachment", download)
    return SimpleNamespace(files=files, requests=requests)


def service(channel):
    log = SimpleNamespace(log_attention=AsyncMock())
    return BackgroundService(Bot(channel), object(), log), log


def known(rows, attachment_id, message_id=None, minutes=0, channel_id=C, state="ok"):
    rows[attachment_id] = Background(
        attachment_id, G, channel_id, message_id or attachment_id * 10,
        T0 + datetime.timedelta(minutes=minutes), state, None,
    )


# --- prepare_background ----------------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
@pytest.mark.parametrize("size", [(64, 48), (3000, 2000), (500, 4000)])
def test_prepare_output_is_canvas_jpeg(fmt, size):
    out = Image.open(io.BytesIO(prepare_background(image_bytes(fmt, size))))
    assert out.format == "JPEG"
    assert out.size == (1080, 1920)
    assert out.mode == "RGB"


def test_prepare_accepts_mpo():
    first = Image.new("RGB", (40, 30), (250, 0, 0))
    buf = io.BytesIO()
    first.save(buf, format="MPO", save_all=True, append_images=[first.copy()])
    assert Image.open(io.BytesIO(prepare_background(buf.getvalue()))).size == (1080, 1920)


@pytest.mark.parametrize("size", [(1080, 1920), (2250, 4000)])
def test_prepare_applies_exif_orientation_before_cropping(size):
    # Stored landscape, shown portrait (orientation 6: rotate 90 degrees clockwise).
    stored = Image.new("RGB", (size[1], size[0]), (250, 0, 0))
    stored.paste((0, 0, 250), (size[1] // 2, 0, size[1], size[0]))
    exif = Image.Exif()
    exif[0x0112] = 6
    buf = io.BytesIO()
    stored.save(buf, format="JPEG", exif=exif.tobytes())
    out = Image.open(io.BytesIO(prepare_background(buf.getvalue())))
    assert out.size == (1080, 1920)
    top, bottom = out.getpixel((540, 100)), out.getpixel((540, 1820))
    assert top[0] > 200 and top[2] < 60
    assert bottom[2] > 200 and bottom[0] < 60
    assert not out.getexif()


def test_prepare_rejects_37_megapixels_without_decoding(monkeypatch):
    data = image_bytes("PNG", (6100, 6100))
    monkeypatch.setattr(
        "PIL.ImageFile.ImageFile.load", lambda self: pytest.fail("decoded")
    )
    with pytest.raises(BackgroundError):
        prepare_background(data)


@pytest.mark.parametrize("size", [(1, 12001), (12001, 1)])
def test_prepare_rejects_a_side_above_12000_px_without_decoding(monkeypatch, size):
    data = image_bytes("PNG", size)
    monkeypatch.setattr(
        "PIL.ImageFile.ImageFile.load", lambda self: pytest.fail("decoded")
    )
    with pytest.raises(BackgroundError):
        prepare_background(data)


@pytest.mark.parametrize("size", [(1, 12000), (12000, 1)])
def test_prepare_accepts_a_side_of_12000_px(size):
    assert Image.open(io.BytesIO(prepare_background(image_bytes("PNG", size)))).size == (
        1080,
        1920,
    )


def test_prepare_pixel_limit_is_36_megapixels():
    assert pb.MAX_BACKGROUND_SIDE == 12_000
    assert pb.MAX_BACKGROUND_PIXELS == 36_000_000
    assert pb.MAX_BACKGROUND_BYTES == 20 * MB


def test_prepare_rejects_too_many_bytes():
    with pytest.raises(BackgroundError):
        prepare_background(GOOD + b"\x00" * (20 * MB))


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"garbage" * 100,
        image_bytes("GIF"),
        image_bytes("WEBP"),
        image_bytes("PNG", (400, 400))[:200],
    ],
    ids=["empty", "garbage", "gif", "webp", "truncated"],
)
def test_prepare_rejects_bad_files(data):
    with pytest.raises(BackgroundError):
        prepare_background(data)


# --- collection ------------------------------------------------------------------------------


def mixed_message():
    return message(
        100,
        attachment(1),
        attachment(2, "image/jpeg", size=20 * MB),
        attachment(3, "image/gif"),
        attachment(4, "video/mp4"),
        attachment(5, size=21 * MB),
        attachment(6, None),
    )


async def test_scan_collects_all_images_of_the_full_history(repo):
    channel = Channel(mixed_message(), message(101, attachment(7), minutes=5))
    svc, _ = service(channel)
    assert await svc.scan(G, C) == 3
    assert channel.history_limits == [None]
    assert sorted(repo) == [1, 2, 5, 7]
    assert repo[2] == Background(2, G, C, 100, T0, "ok", None)
    assert repo[5] == Background(5, G, C, 100, T0, "rejected", None)


async def test_oversized_image_is_logged_once_across_rescans_and_restarts(repo, web):
    channel = Channel(message(100, attachment(5, "image/jpeg", size=20 * MB + 1)))
    svc, log = service(channel)
    assert await svc.scan(G, C) == 0
    log.log_attention.assert_awaited_once()
    assert f"{G}/{C}/100" in log.log_attention.await_args.args[1]
    assert await svc.scan(G, C) == 0
    await svc.on_message(channel.messages[100])
    log.log_attention.assert_awaited_once()

    restarted, new_log = service(channel)
    assert await restarted.scan(G, C) == 0
    await restarted.on_message(channel.messages[100])
    new_log.log_attention.assert_not_awaited()
    assert await restarted.take(G, C, set(), set()) is None
    assert channel.fetched == []


async def test_live_oversized_image_is_logged_once(repo):
    posted = message(100, attachment(5, size=21 * MB))
    svc, log = service(Channel(posted))
    await svc.on_message(posted)
    await svc.on_message(posted)
    assert await svc.scan(G, C) == 0
    assert repo[5].state == "rejected"
    log.log_attention.assert_awaited_once()
    assert f"{G}/{C}/100" in log.log_attention.await_args.args[1]


async def test_oversized_image_seen_concurrently_is_logged_once(repo, monkeypatch):
    posted = message(100, attachment(5, size=21 * MB))
    svc, log = service(Channel(posted))
    listing = posters.list_backgrounds

    async def slow_list(db, guild_id):
        found = await listing(db, guild_id)
        await asyncio.sleep(0.01)
        return found

    monkeypatch.setattr(posters, "list_backgrounds", slow_list)
    await asyncio.gather(svc.scan(G, C), svc.on_message(posted))
    log.log_attention.assert_awaited_once()


async def test_ignored_files_are_neither_stored_nor_logged(repo):
    posted = message(
        100, attachment(3, "image/gif", size=21 * MB), attachment(4, "video/mp4")
    )
    svc, log = service(Channel(posted))
    assert await svc.scan(G, C) == 0
    await svc.on_message(posted)
    assert repo == {}
    log.log_attention.assert_not_awaited()


async def test_scan_counts_new_images_only_and_keeps_state(repo):
    channel = Channel(message(100, attachment(1), attachment(2)))
    known(repo, 1, message_id=100, state="rejected")
    svc, _ = service(channel)
    assert await svc.scan(G, C) == 1
    assert repo[1].state == "rejected"
    assert await svc.scan(G, C) == 0


async def test_scan_fetches_an_uncached_channel(repo):
    channel = Channel(message(100, attachment(1)))
    bot = Bot(None)
    bot.fetch_channel = AsyncMock(return_value=channel)
    svc = BackgroundService(bot, object(), SimpleNamespace(log_attention=AsyncMock()))
    assert await svc.scan(G, C) == 1


async def test_scan_without_permission_reports_once(repo):
    channel = Channel(message(100, attachment(1)))
    channel.history_error = http_error(disnake.Forbidden, 403)
    svc, log = service(channel)
    assert await svc.scan(G, C) == 1
    assert await svc.scan(G, C) == 0
    log.log_attention.assert_awaited_once()


async def test_scan_never_raises(repo):
    channel = Channel()
    channel.history_error = OSError("down")
    svc, _ = service(channel)
    assert await svc.scan(G, C) is None  # failed: the caller tries again
    missing, log = service(None)
    assert await missing.scan(G, C) == 0
    log.log_attention.assert_awaited_once()


async def test_on_message_takes_the_guild_of_the_message(repo):
    svc, _ = service(Channel())
    await svc.on_message(mixed_message())
    assert sorted(repo) == [1, 2, 5]
    assert [repo[i].state for i in (1, 2, 5)] == ["ok", "ok", "rejected"]
    assert {b.guild_id for b in repo.values()} == {G}


async def test_on_message_ignores_direct_messages(repo):
    svc, _ = service(Channel())
    await svc.on_message(message(100, attachment(1), guild_id=None))
    assert repo == {}


async def test_listeners_never_raise(repo, monkeypatch):
    broken = AsyncMock(side_effect=OSError("db"))
    monkeypatch.setattr(posters, "upsert_background", broken)
    monkeypatch.setattr(posters, "list_backgrounds", broken)
    svc, _ = service(Channel())
    await svc.on_message(message(100, attachment(1)))
    await svc.on_raw_message_delete(SimpleNamespace(guild_id=G, message_id=100))
    assert broken.await_count == 2


async def test_delete_marks_all_attachments_of_the_message(repo):
    known(repo, 1, message_id=100)
    known(repo, 2, message_id=100)
    known(repo, 3, message_id=101)
    svc, _ = service(Channel())
    await svc.on_raw_message_delete(SimpleNamespace(guild_id=G, message_id=100))
    assert [repo[i].state for i in (1, 2, 3)] == ["removed", "removed", "ok"]


async def test_bulk_delete_marks_every_message(repo):
    known(repo, 1, message_id=100)
    known(repo, 2, message_id=101)
    known(repo, 3, message_id=102)
    svc, _ = service(Channel())
    await svc.on_raw_message_delete(SimpleNamespace(guild_id=G, message_ids={100, 101}))
    assert [repo[i].state for i in (1, 2, 3)] == ["removed", "removed", "ok"]


async def test_delete_without_guild_is_ignored(repo):
    known(repo, 1, message_id=100)
    svc, _ = service(Channel())
    await svc.on_raw_message_delete(SimpleNamespace(guild_id=None, message_id=100))
    assert repo[1].state == "ok"


# --- take ------------------------------------------------------------------------------------


async def test_take_falls_through_deleted_then_corrupt_to_good(repo, web):
    known(repo, 1, message_id=100, minutes=3)  # deleted
    known(repo, 2, message_id=101, minutes=2)  # corrupt
    known(repo, 3, message_id=102, minutes=1)  # good
    channel = Channel(message(101, attachment(2)), message(102, attachment(3)))
    web.files[url(2)] = b"corrupt"
    web.files[url(3)] = GOOD
    svc, log = service(channel)
    tried: set[int] = set()

    attachment_id, data = await svc.take(G, C, tried, set())

    assert attachment_id == 3
    assert Image.open(io.BytesIO(data)).size == (1080, 1920)
    assert [repo[i].state for i in (1, 2, 3)] == ["removed", "rejected", "ok"]
    assert repo[3].last_used_at is None
    assert tried == set()
    log.log_attention.assert_awaited_once()
    assert f"{G}/{C}/101" in log.log_attention.await_args.args[1]

    assert (await svc.take(G, C, set(), set()))[0] == 3
    log.log_attention.assert_awaited_once()


async def test_take_uses_the_fresh_attachment_of_that_id(repo, web):
    known(repo, 2, message_id=100)
    fresh = "https://cdn.discordapp.com/attachments/20/2/bg.png?ex=new"
    channel = Channel(message(100, attachment(1), attachment(2, link=fresh)))
    web.files[fresh] = GOOD
    svc, _ = service(channel)
    assert (await svc.take(G, C, set(), set()))[0] == 2
    assert web.requests == [fresh]


async def test_take_marks_an_attachment_edited_away_removed(repo, web):
    known(repo, 1, message_id=100)
    svc, _ = service(Channel(message(100)))
    assert await svc.take(G, C, set(), set()) is None
    assert repo[1].state == "removed"


async def test_take_respects_tried_assigned_and_channel(repo, web):
    known(repo, 1, minutes=1)
    known(repo, 2, minutes=2)
    known(repo, 3, minutes=3)
    known(repo, 4, minutes=4, channel_id=C + 1)
    channel = Channel(*(message(i * 10, attachment(i)) for i in (1, 2, 3)))
    web.files.update({url(i): GOOD for i in (1, 2, 3)})
    svc, _ = service(channel)
    assert (await svc.take(G, C, {3}, {2}))[0] == 1
    assert (await svc.take(G, C, {3, 1}, {2}))[0] == 2
    assert await svc.take(G, C, {1, 2, 3}, set()) is None


async def test_newest_picks_the_newest_ok_image_even_if_used_and_marks_nothing(repo, web):
    known(repo, 1, minutes=1)  # never used, but older
    known(repo, 2, minutes=2)
    known(repo, 3, minutes=3, state="removed")
    known(repo, 4, minutes=4, state="rejected")
    known(repo, 5, minutes=5, channel_id=C + 1)
    used = T0 + datetime.timedelta(days=1)
    repo[2] = replace(repo[2], last_used_at=used)
    channel = Channel(*(message(i * 10, attachment(i)) for i in (1, 2, 3, 4)))
    web.files.update({url(i): GOOD for i in (1, 2, 3, 4)})
    svc, _ = service(channel)

    data = await svc.newest(G, C)

    assert data is not None and Image.open(io.BytesIO(data)).size == (1080, 1920)
    assert channel.fetched == [20]  # only the newest ok image was loaded
    assert repo[2].last_used_at == used and repo[1].last_used_at is None
    assert [repo[i].state for i in (1, 2, 3, 4)] == ["ok", "ok", "removed", "rejected"]


async def test_newest_without_a_usable_image_is_none(repo, web):
    known(repo, 1, state="removed")
    known(repo, 2, state="rejected")
    svc, _ = service(Channel())
    assert await svc.newest(G, C) is None


async def test_take_download_limit_is_20_mb(repo, web):
    known(repo, 1)
    channel = Channel(message(10, attachment(1)))
    web.files[url(1)] = GOOD + b"\x00" * (6 * MB)
    svc, _ = service(channel)
    assert (await svc.take(G, C, set(), set()))[0] == 1


async def test_take_rejects_an_oversized_download(repo, web):
    known(repo, 1)
    channel = Channel(message(10, attachment(1)))
    web.files[url(1)] = b"\x00" * (20 * MB + 1)
    svc, log = service(channel)
    assert await svc.take(G, C, set(), set()) is None
    assert repo[1].state == "rejected"
    log.log_attention.assert_awaited_once()


@pytest.mark.parametrize(
    "failure", [500, httpx.ConnectError("down")], ids=["status", "network"]
)
async def test_take_network_error_skips_for_this_call_only(repo, web, failure):
    known(repo, 1, minutes=1)
    known(repo, 2, minutes=2)
    channel = Channel(message(10, attachment(1)), message(20, attachment(2)))
    web.files[url(1)] = GOOD
    web.files[url(2)] = failure
    svc, log = service(channel)
    assert (await svc.take(G, C, set(), set()))[0] == 1
    assert repo[2].state == "ok"
    log.log_attention.assert_not_awaited()
    web.files[url(2)] = GOOD
    assert (await svc.take(G, C, set(), set()))[0] == 2


async def test_take_unknown_host_is_not_requested_or_rejected(repo, web):
    known(repo, 1)
    channel = Channel(message(10, attachment(1, link="https://evil.example/a.png")))
    svc, _ = service(channel)
    assert await svc.take(G, C, set(), set()) is None
    assert web.requests == []
    assert repo[1].state == "ok"


async def test_take_missing_permission_is_transient_and_reported_once(repo, web):
    known(repo, 1, minutes=1)
    known(repo, 2, minutes=2)
    channel = Channel()
    channel.errors = {i: http_error(disnake.Forbidden, 403) for i in (10, 20)}
    svc, log = service(channel)
    assert await svc.take(G, C, set(), set()) is None
    assert await svc.take(G, C, set(), set()) is None
    assert [repo[i].state for i in (1, 2)] == ["ok", "ok"]
    log.log_attention.assert_awaited_once()


async def test_take_missing_channel_changes_nothing(repo, web):
    known(repo, 1)
    svc, log = service(None)
    assert await svc.take(G, C, set(), set()) is None
    assert repo[1].state == "ok"
    log.log_attention.assert_awaited_once()


async def test_take_without_images_does_not_touch_discord(repo, web):
    svc, log = service(None)
    assert await svc.take(G, C, set(), set()) is None
    log.log_attention.assert_not_awaited()


async def test_take_gives_up_after_consecutive_network_failures(repo, web):
    for i in range(1, 21):
        known(repo, i, minutes=i)
    channel = Channel()
    channel.errors = {i * 10: OSError("down") for i in range(1, 21)}
    svc, _ = service(channel)
    assert await svc.take(G, C, set(), set()) is None
    assert len(channel.fetched) == pb.MAX_FAILURES_IN_A_ROW


async def test_take_bad_files_do_not_count_as_network_failures(repo, web):
    for i in range(1, 11):
        known(repo, i, minutes=i)
    channel = Channel(*(message(i * 10, attachment(i)) for i in range(1, 11)))
    web.files.update({url(i): b"bad" for i in range(2, 11)})
    web.files[url(1)] = GOOD
    svc, _ = service(channel)
    assert (await svc.take(G, C, set(), set()))[0] == 1


async def test_take_terminates_when_every_image_fails(repo, web):
    for i in range(1, 8):
        known(repo, i, minutes=i)
    channel = Channel(*(message(i * 10, attachment(i)) for i in range(1, 8)))
    web.files.update({url(i): b"bad" for i in range(1, 8)})
    svc, log = service(channel)
    assert await svc.take(G, C, set(), set()) is None
    assert {b.state for b in repo.values()} == {"rejected"}
    assert log.log_attention.await_count == 7


async def test_take_hanging_refetch_times_out(repo, web, monkeypatch):
    monkeypatch.setattr(pb, "FETCH_TIMEOUT_SECONDS", 0.01)
    known(repo, 1)

    class Hanging(Channel):
        async def fetch_message(self, message_id):
            await asyncio.sleep(10)

    svc, _ = service(Hanging())
    assert await svc.take(G, C, set(), set()) is None
    assert repo[1].state == "ok"


async def test_images_are_decoded_one_at_a_time_off_the_loop(repo, web, monkeypatch):
    known(repo, 1)
    channel = Channel(message(10, attachment(1)))
    web.files[url(1)] = GOOD
    lock = threading.Lock()
    state = {"now": 0, "max": 0, "threads": set()}

    def slow(data):
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
            state["threads"].add(threading.get_ident())
        time.sleep(0.05)
        with lock:
            state["now"] -= 1
        return b"jpeg"

    monkeypatch.setattr(pb, "prepare_background", slow)
    svc, _ = service(channel)
    other, _ = service(channel)
    results = await asyncio.gather(
        *(s.take(G, C, set(), set()) for s in (svc, svc, other))
    )
    assert results == [(1, b"jpeg")] * 3
    assert state["max"] == 1
    assert threading.get_ident() not in state["threads"]


async def test_two_scans_of_a_channel_do_not_run_at_once(repo):
    channel = Channel(message(100, attachment(1)))
    release = asyncio.Event()
    history = channel.history

    def slow(**kwargs):
        walk = history(**kwargs)

        async def waiting():
            await release.wait()
            async for item in walk:
                yield item

        return waiting()

    channel.history = slow
    svc, _ = service(channel)
    assert not svc.scanning(C)
    first = asyncio.create_task(svc.scan(G, C))
    await asyncio.sleep(0)
    assert svc.scanning(C)
    assert await svc.scan(G, C) == 0
    release.set()
    assert await first == 1
    assert channel.history_limits == [None]
    assert not svc.scanning(C)


async def test_a_failed_scan_is_no_longer_running(repo):
    channel = Channel()
    channel.history_error = RuntimeError("boom")
    svc, _ = service(channel)
    await svc.scan(G, C)
    assert not svc.scanning(C)


async def test_scan_skips_the_bots_own_messages(repo):
    channel = Channel(
        message(100, attachment(1), author_id=BOT_ID),
        message(101, attachment(2), attachment(3, size=21 * MB), author_id=BOT_ID),
        message(102, attachment(4)),
    )
    svc, log = service(channel)
    assert await svc.scan(G, C) == 1
    assert sorted(repo) == [4]
    log.log_attention.assert_not_awaited()


async def test_on_message_skips_the_bots_own_messages(repo):
    svc, log = service(Channel())
    own = message(100, attachment(1), attachment(2, size=21 * MB), author_id=BOT_ID)
    await svc.on_message(own)
    assert repo == {}
    log.log_attention.assert_not_awaited()
    await svc.on_message(message(101, attachment(3)))
    assert sorted(repo) == [3]


async def test_scan_writes_nothing_more_once_told_to_stop(repo):
    channel = Channel(
        message(100, attachment(1), attachment(2)), message(101, attachment(3))
    )
    svc, _ = service(channel)
    assert await svc.scan(G, C, lambda: bool(repo)) == 1  # stop after the first write
    assert sorted(repo) == [1]
    assert not svc.scanning(C)


async def test_scan_told_to_stop_at_once_writes_nothing(repo):
    svc, log = service(Channel(message(100, attachment(5, size=21 * MB))))
    assert await svc.scan(G, C, lambda: True) == 0
    assert repo == {}
    log.log_attention.assert_not_awaited()


async def test_a_failed_scan_returns_none_and_is_logged_once(repo, caplog) -> None:
    channel = Channel(message(100, attachment(1)))
    channel.history_error = RuntimeError("network")
    svc, _ = service(channel)
    with caplog.at_level("WARNING", logger="bot.services.poster_backgrounds"):
        assert await svc.scan(G, C) is None
        assert await svc.scan(G, C) is None
        channel.history_error = None
        assert await svc.scan(G, C) == 0  # image 1 is stored already
        channel.history_error = RuntimeError("network")
        assert await svc.scan(G, C) is None
    failed = [r for r in caplog.records if "failed" in r.getMessage()]
    assert len(failed) == 2  # once, and again after a scan worked in between
