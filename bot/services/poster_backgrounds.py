"""Poster background images: collected from a Discord channel, prepared on demand.

Only the position of an image (message and attachment id) is stored; the file is
fetched again when it is taken, because Discord attachment URLs expire.
"""
import asyncio
import io
import logging
from collections.abc import Callable
from typing import Any

import disnake
from PIL import Image, ImageOps

from bot.db import posters
from bot.db.posters import Background
from bot.poster.render import JPEG_QUALITY, MAX_IMAGE_SIDE
from bot.poster.rules import choose_background
from bot.poster.template import CANVAS
from bot.services import logo
from bot.ui import texts

logger = logging.getLogger(__name__)

MAX_BACKGROUND_BYTES = 20 * 1024 * 1024
MAX_BACKGROUND_PIXELS = 36_000_000
MAX_BACKGROUND_SIDE = MAX_IMAGE_SIDE
CONTENT_TYPES = ("image/png", "image/jpeg")
FETCH_TIMEOUT_SECONDS = 30.0
DOWNLOAD_TIMEOUT_SECONDS = 60.0
# One take() gives up after this many images in a row could not be fetched (network
# down, no permission), so a large channel cannot keep the caller busy for hours.
MAX_FAILURES_IN_A_ROW = 5
# Decoding a large image needs a lot of memory: one at a time.
_PROCESS_LIMIT = asyncio.Semaphore(1)


class BackgroundError(ValueError):
    """The file cannot be used as a poster background."""


def prepare_background(data: bytes) -> bytes:
    """Validate PNG/JPEG bytes and return them cover-cropped to CANVAS as JPEG.

    Pixel count and side lengths are checked from the header before any pixel is
    decoded.
    """
    if len(data) > MAX_BACKGROUND_BYTES:
        raise BackgroundError("file too large")
    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG")) as image:
            if image.width * image.height > MAX_BACKGROUND_PIXELS:
                raise BackgroundError("too many pixels")
            if max(image.size) > MAX_BACKGROUND_SIDE:
                raise BackgroundError("side too long")
            if image.format != "PNG":  # JPEG or MPO: decode at a reduced scale
                # EXIF orientations 5 to 8 swap width and height.
                turned = image.getexif().get(0x0112) in (5, 6, 7, 8)
                image.draft("RGB", (CANVAS[1], CANVAS[0]) if turned else CANVAS)
            image.load()
            upright = ImageOps.exif_transpose(image).convert("RGB")
            fitted = ImageOps.fit(upright, CANVAS, Image.Resampling.LANCZOS)
            out = io.BytesIO()
            # A new image carries no metadata of the source file into the copy.
            Image.frombytes("RGB", CANVAS, fitted.tobytes()).save(
                out, "JPEG", quality=JPEG_QUALITY
            )
            return out.getvalue()
    except (BackgroundError, MemoryError):
        raise
    except Exception as exc:
        raise BackgroundError("not a readable PNG or JPEG image") from exc


class _Gone(Exception):
    """The attachment was edited out of its message."""


def _images(message: Any) -> list[Any]:
    """The PNG and JPEG attachments of a message, of any size."""
    return [
        a
        for a in message.attachments
        if (a.content_type or "").split(";")[0].strip().lower() in CONTENT_TYPES
    ]


class BackgroundService:
    def __init__(self, bot: Any, db: Any, log_service: Any) -> None:
        self._bot = bot
        self._db = db
        self._log = log_service
        self._unreadable: set[int] = set()  # channels already reported
        # Oversized images reported by this process: a scan and on_message can both
        # see an image as unknown. Across restarts the stored row prevents a repeat.
        self._oversized: set[int] = set()
        self._scanning: set[int] = set()  # channels whose history is being read
        self._scan_failed: set[int] = set()  # channels whose failed scan was logged

    def scanning(self, channel_id: int) -> bool:
        """True while the history of this channel is being read."""
        return channel_id in self._scanning

    async def scan(
        self, guild_id: int, channel_id: int, stop: Callable[[], bool] | None = None
    ) -> int | None:
        """Read the whole channel history; return the number of new usable images.

        `stop` is asked before each image is stored; once True, the scan ends without
        writing. Returns 0 at once if the channel is already being scanned. A channel
        the bot may not read is reported once. Any other failure returns None, so the
        caller scans again; it is logged once until a scan works. Never raises.
        """
        if channel_id in self._scanning:
            return 0
        self._scanning.add(channel_id)
        new = 0
        try:
            known = {
                b.attachment_id for b in await posters.list_backgrounds(self._db, guild_id)
            }
            channel = await self._channel(channel_id)
            async for message in channel.history(limit=None):
                if self._own(message):
                    continue
                for attachment in _images(message):
                    if stop is not None and stop():
                        return new
                    new += await self._store(guild_id, channel_id, message, attachment, known)
        except (disnake.Forbidden, disnake.NotFound):
            await self._report_channel(channel_id)
        except Exception:
            if channel_id not in self._scan_failed:
                self._scan_failed.add(channel_id)
                logger.warning("Scan of poster channel %s failed", channel_id, exc_info=True)
            return None
        finally:
            self._scanning.discard(channel_id)
        self._scan_failed.discard(channel_id)
        return new

    async def on_message(self, message: Any) -> None:
        """Collect the images of a new message in the poster channel. Never raises."""
        images = _images(message)
        if message.guild is None or not images or self._own(message):
            return
        try:
            guild_id = message.guild.id
            known = {
                b.attachment_id for b in await posters.list_backgrounds(self._db, guild_id)
            }
            for attachment in images:
                await self._store(guild_id, message.channel.id, message, attachment, known)
        except Exception:
            logger.warning("Could not store images of message %s", message.id, exc_info=True)

    async def on_raw_message_delete(self, payload: Any) -> None:
        """Mark the images of deleted messages removed. Never raises.

        Takes the payload of a single delete or of a bulk delete.
        """
        if payload.guild_id is None:
            return
        deleted = getattr(payload, "message_ids", None) or {payload.message_id}
        try:
            for background in await posters.list_backgrounds(self._db, payload.guild_id):
                if background.message_id in deleted:
                    await self._set_state(background, "removed")
        except Exception:
            logger.warning("Could not mark images of %s removed", deleted, exc_info=True)

    async def take(
        self, guild_id: int, channel_id: int, tried: set[int], assigned: set[int]
    ) -> tuple[int, bytes] | None:
        """The next usable background as (attachment id, prepared JPEG), or None.

        Does not mark the image used. Deleted images are marked removed and bad
        files rejected; images that cannot be fetched right now are only skipped.
        Database errors are raised.
        """
        backgrounds = [
            b
            for b in await posters.list_backgrounds(self._db, guild_id)
            if b.channel_id == channel_id
        ]
        skipped = set(tried)
        channel = None
        failures = 0
        # Every pass adds one image to `skipped`, so the loop ends.
        while failures < MAX_FAILURES_IN_A_ROW:
            choice = choose_background(backgrounds, skipped, assigned)
            if choice is None:
                break
            skipped.add(choice.attachment_id)
            if channel is None:
                try:
                    channel = await self._channel(channel_id)
                except (disnake.Forbidden, disnake.NotFound):
                    await self._report_channel(channel_id)
                    break
                except Exception:
                    logger.warning("Poster channel %s unavailable", channel_id, exc_info=True)
                    break
            try:
                data = await self._load(channel, choice)
            except (disnake.NotFound, _Gone):
                await self._set_state(choice, "removed")
                failures = 0
            except BackgroundError as exc:
                logger.info("Poster image %s rejected: %s", choice.attachment_id, exc)
                await self._set_state(choice, "rejected")
                await self._report_image(guild_id, channel_id, choice.message_id)
                failures = 0
            except disnake.Forbidden:
                await self._report_channel(channel_id)
                failures += 1
            except Exception:
                logger.warning(
                    "Poster image %s could not be fetched", choice.attachment_id, exc_info=True
                )
                failures += 1
            else:
                return choice.attachment_id, data
        return None

    async def newest(self, guild_id: int, channel_id: int) -> bytes | None:
        """The newest usable image of the channel as a prepared JPEG, for previews.

        Does not mark it used; None if there is none or it cannot be loaded now.
        Database errors are raised.
        """
        ok = [
            b
            for b in await posters.list_backgrounds(self._db, guild_id)
            if b.channel_id == channel_id and b.state == "ok"
        ]
        if not ok:
            return None
        newest = max(ok, key=lambda b: b.posted_at)
        skip = {b.attachment_id for b in ok if b is not newest}
        taken = await self.take(guild_id, channel_id, skip, set())
        return None if taken is None else taken[1]

    async def _load(self, channel: Any, background: Background) -> bytes:
        """Fetch, download and prepare one image.

        Raises disnake.NotFound or _Gone if it is gone and BackgroundError if the
        file is bad; anything else may work on a later try.
        """
        async with asyncio.timeout(FETCH_TIMEOUT_SECONDS):
            message = await channel.fetch_message(background.message_id)
        attachment = next(
            (a for a in message.attachments if a.id == background.attachment_id), None
        )
        if attachment is None:
            raise _Gone
        try:
            data = await logo.download_attachment(
                attachment, max_bytes=MAX_BACKGROUND_BYTES, timeout=DOWNLOAD_TIMEOUT_SECONDS
            )
        except logo.LogoError as exc:
            if exc.reason == "too_big":
                raise BackgroundError("file too large") from exc
            raise
        async with _PROCESS_LIMIT:
            return await asyncio.to_thread(prepare_background, data)

    def _own(self, message: Any) -> bool:
        """The bot's own messages (posters, if channels are shared) are no source."""
        user = self._bot.user
        return user is not None and message.author.id == user.id

    async def _channel(self, channel_id: int) -> Any:
        channel = self._bot.get_channel(channel_id)
        if channel is None:
            async with asyncio.timeout(FETCH_TIMEOUT_SECONDS):
                channel = await self._bot.fetch_channel(channel_id)
        return channel

    async def _store(
        self,
        guild_id: int,
        channel_id: int,
        message: Any,
        attachment: Any,
        known: set[int],
    ) -> bool:
        """Store one image; True if it is new (not in `known`) and usable.

        A file above the byte limit is stored rejected and reported when new.
        """
        oversized = attachment.size > MAX_BACKGROUND_BYTES
        await posters.upsert_background(
            self._db,
            Background(
                attachment.id,
                guild_id,
                channel_id,
                message.id,
                message.created_at,
                "rejected" if oversized else "ok",
                None,
            ),
        )
        if attachment.id in known:
            return False
        known.add(attachment.id)
        if not oversized:
            return True
        if attachment.id not in self._oversized:
            self._oversized.add(attachment.id)
            await self._report_image(guild_id, channel_id, message.id)
        return False

    async def _set_state(self, background: Background, state: str) -> None:
        await posters.set_background_state(self._db, background.attachment_id, state)

    async def _report_image(self, guild_id: int, channel_id: int, message_id: int) -> None:
        await self._log.log_attention(
            texts.LOG_POSTER_IMAGE_TITLE,
            texts.log_poster_image_text(guild_id, channel_id, message_id),
            texts.LOG_POSTER_IMAGE_TODO,
        )

    async def _report_channel(self, channel_id: int) -> None:
        if channel_id in self._unreadable:
            return
        self._unreadable.add(channel_id)
        await self._log.log_attention(
            texts.LOG_POSTER_CHANNEL_TITLE,
            texts.log_poster_channel_text(channel_id),
            texts.LOG_POSTER_CHANNEL_TODO,
        )
