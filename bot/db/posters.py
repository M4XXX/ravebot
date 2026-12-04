"""Event posters: templates, assets, background images, poster versions and votes."""
import datetime
from collections.abc import Sequence
from dataclasses import dataclass

import asyncpg


@dataclass(frozen=True)
class Poster:
    """One poster version without its images (see get_image, get_background_copy)."""

    id: int
    event_id: str
    version: int
    digest: str
    background_id: int
    review_channel_id: int | None
    review_message_id: int | None
    review_closed: bool
    created_at: datetime.datetime
    votes: dict[int, str]  # admin id -> "accept" or "block", oldest vote first


@dataclass(frozen=True)
class Background:
    attachment_id: int
    guild_id: int
    channel_id: int
    message_id: int
    posted_at: datetime.datetime
    state: str  # ok, rejected, removed
    last_used_at: datetime.datetime | None


@dataclass(frozen=True)
class AssetInfo:
    """An asset without its file (see load_assets)."""

    id: int
    guild_id: int
    kind: str  # club_logo, qr, font, image
    name: str


@dataclass(frozen=True)
class Asset(AssetInfo):
    data: bytes


_COLS = (
    "id, event_id, version, digest, background_id, review_channel_id, "
    "review_message_id, review_closed, created_at"
)
# Two arrays in the same order, so one statement reads a poster with its votes.
_VOTES = ", ".join(
    f"ARRAY(SELECT v.{column} FROM poster_votes v WHERE v.poster_id = posters.id "
    f"ORDER BY v.voted_at, v.admin_id) AS {alias}"
    for column, alias in (("admin_id", "voters"), ("vote", "vote_values"))
)
_SELECT = f"SELECT {_COLS}, {_VOTES} FROM posters"
_ASSET_COLS = "id, guild_id, kind, name"
_BACKGROUND_COLS = (
    "attachment_id, guild_id, channel_id, message_id, posted_at, state, last_used_at"
)


def _optional_int(value) -> int | None:
    return None if value is None else int(value)


def _poster(row) -> Poster:
    return Poster(
        id=int(row["id"]),
        event_id=row["event_id"],
        version=int(row["version"]),
        digest=row["digest"],
        background_id=int(row["background_id"]),
        review_channel_id=_optional_int(row["review_channel_id"]),
        review_message_id=_optional_int(row["review_message_id"]),
        review_closed=row["review_closed"],
        created_at=row["created_at"],
        votes={int(a): v for a, v in zip(row["voters"], row["vote_values"], strict=True)},
    )


def _background(row) -> Background:
    return Background(
        attachment_id=int(row["attachment_id"]),
        guild_id=int(row["guild_id"]),
        channel_id=int(row["channel_id"]),
        message_id=int(row["message_id"]),
        posted_at=row["posted_at"],
        state=row["state"],
        last_used_at=row["last_used_at"],
    )


# --- poster versions and votes ---------------------------------------------------------------


async def latest_poster(pool: asyncpg.Pool, event_id: str) -> Poster | None:
    row = await pool.fetchrow(
        f"{_SELECT} WHERE event_id = $1 ORDER BY version DESC LIMIT 1", event_id
    )
    return None if row is None else _poster(row)


async def get_poster(pool: asyncpg.Pool, poster_id: int) -> Poster | None:
    row = await pool.fetchrow(f"{_SELECT} WHERE id = $1", poster_id)
    return None if row is None else _poster(row)


async def get_poster_by_message(pool: asyncpg.Pool, message_id: int) -> Poster | None:
    row = await pool.fetchrow(f"{_SELECT} WHERE review_message_id = $1", message_id)
    return None if row is None else _poster(row)


async def list_posters(pool: asyncpg.Pool, event_id: str) -> list[Poster]:
    """All versions of an event's poster, oldest first."""
    rows = await pool.fetch(f"{_SELECT} WHERE event_id = $1 ORDER BY version", event_id)
    return [_poster(r) for r in rows]


async def create_poster(
    pool: asyncpg.Pool,
    event_id: str,
    digest: str,
    background_id: int,
    background: bytes,
    image: bytes,
) -> Poster:
    """Store the next version of an event's poster (without votes)."""
    row = await pool.fetchrow(
        "INSERT INTO posters (event_id, version, digest, background_id, background, image) "
        "VALUES ($1, (SELECT COALESCE(MAX(version), 0) + 1 FROM posters WHERE event_id = $1), "
        f"$2, $3, $4, $5) RETURNING {_COLS}",
        event_id,
        digest,
        background_id,
        background,
        image,
    )
    return _poster({**dict(row), "voters": [], "vote_values": []})


async def get_image(pool: asyncpg.Pool, poster_id: int) -> bytes | None:
    return await pool.fetchval("SELECT image FROM posters WHERE id = $1", poster_id)


async def get_background_copy(pool: asyncpg.Pool, poster_id: int) -> bytes | None:
    return await pool.fetchval("SELECT background FROM posters WHERE id = $1", poster_id)


async def set_review_message(
    pool: asyncpg.Pool, poster_id: int, channel_id: int, message_id: int
) -> None:
    await pool.execute(
        "UPDATE posters SET review_channel_id = $2, review_message_id = $3 WHERE id = $1",
        poster_id,
        channel_id,
        message_id,
    )


async def clear_review_message(pool: asyncpg.Pool, poster_id: int, message_id: int) -> None:
    """Forget a deleted review message and its channel; a newer message stored
    meanwhile is kept."""
    await pool.execute(
        "UPDATE posters SET review_message_id = NULL, review_channel_id = NULL "
        "WHERE id = $1 AND review_message_id = $2",
        poster_id,
        message_id,
    )


async def clear_review_channel(pool: asyncpg.Pool, channel_id: int) -> None:
    """Forget every review message in a deleted channel."""
    await pool.execute(
        "UPDATE posters SET review_message_id = NULL, review_channel_id = NULL "
        "WHERE review_channel_id = $1",
        channel_id,
    )


async def close_review(pool: asyncpg.Pool, poster_id: int) -> None:
    await pool.execute("UPDATE posters SET review_closed = true WHERE id = $1", poster_id)


async def reopen_review(pool: asyncpg.Pool, poster_id: int) -> None:
    await pool.execute("UPDATE posters SET review_closed = false WHERE id = $1", poster_id)


async def set_vote(pool: asyncpg.Pool, poster_id: int, admin_id: int, vote: str) -> None:
    await pool.execute(
        "INSERT INTO poster_votes (poster_id, admin_id, vote) VALUES ($1, $2, $3) "
        "ON CONFLICT (poster_id, admin_id) DO UPDATE "
        "SET vote = EXCLUDED.vote, voted_at = now()",
        poster_id,
        admin_id,
        vote,
    )


async def purge_images(pool: asyncpg.Pool, event_ids: Sequence[str]) -> None:
    """Drop the stored images of these events; the versions and votes stay."""
    await pool.execute(
        "UPDATE posters SET image = NULL, background = NULL "
        "WHERE event_id = ANY($1::text[]) AND (image IS NOT NULL OR background IS NOT NULL)",
        list(event_ids),
    )


# --- background images -----------------------------------------------------------------------


async def upsert_background(pool: asyncpg.Pool, background: Background) -> None:
    """Add or update a found image. A known image keeps its state and last use."""
    await pool.execute(
        f"INSERT INTO poster_backgrounds ({_BACKGROUND_COLS}) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7) "
        "ON CONFLICT (attachment_id) DO UPDATE SET guild_id = EXCLUDED.guild_id, "
        "channel_id = EXCLUDED.channel_id, message_id = EXCLUDED.message_id, "
        "posted_at = EXCLUDED.posted_at",
        background.attachment_id,
        background.guild_id,
        background.channel_id,
        background.message_id,
        background.posted_at,
        background.state,
        background.last_used_at,
    )


async def list_backgrounds(pool: asyncpg.Pool, guild_id: int) -> list[Background]:
    """All known images of a guild in every state, newest first."""
    rows = await pool.fetch(
        f"SELECT {_BACKGROUND_COLS} FROM poster_backgrounds WHERE guild_id = $1 "
        "ORDER BY posted_at DESC, attachment_id DESC",
        guild_id,
    )
    return [_background(r) for r in rows]


async def set_background_state(pool: asyncpg.Pool, attachment_id: int, state: str) -> None:
    await pool.execute(
        "UPDATE poster_backgrounds SET state = $2 WHERE attachment_id = $1",
        attachment_id,
        state,
    )


async def mark_background_used(pool: asyncpg.Pool, attachment_id: int) -> None:
    await pool.execute(
        "UPDATE poster_backgrounds SET last_used_at = now() WHERE attachment_id = $1",
        attachment_id,
    )


# --- template and assets ---------------------------------------------------------------------


async def get_template(pool: asyncpg.Pool, guild_id: int) -> str | None:
    return await pool.fetchval(
        "SELECT template FROM poster_templates WHERE guild_id = $1", guild_id
    )


async def save_template(
    pool: asyncpg.Pool, guild_id: int, raw: str, preset_ref: str = "", preset_name: str = ""
) -> None:
    await pool.execute(
        "INSERT INTO poster_templates (guild_id, template, preset_ref, preset_name, updated_at) "
        "VALUES ($1, $2, $3, $4, now()) ON CONFLICT (guild_id) DO UPDATE "
        "SET template = EXCLUDED.template, preset_ref = EXCLUDED.preset_ref, "
        "preset_name = EXCLUDED.preset_name, updated_at = EXCLUDED.updated_at",
        guild_id,
        raw,
        preset_ref,
        preset_name,
    )


async def get_template_preset(pool: asyncpg.Pool, guild_id: int) -> tuple[str, str]:
    """The preset ref and name the saved template is based on; empty without a row."""
    row = await pool.fetchrow(
        "SELECT preset_ref, preset_name FROM poster_templates WHERE guild_id = $1", guild_id
    )
    if row is None:
        return "", ""
    return row["preset_ref"], row["preset_name"]


# --- custom presets --------------------------------------------------------------------------


@dataclass(frozen=True)
class PosterPreset:
    id: int
    guild_id: int
    name: str
    template: str


async def list_presets(pool: asyncpg.Pool, guild_id: int) -> list[PosterPreset]:
    rows = await pool.fetch(
        "SELECT id, guild_id, name, template FROM poster_presets WHERE guild_id = $1 "
        "ORDER BY lower(name), id",
        guild_id,
    )
    return [
        PosterPreset(int(r["id"]), int(r["guild_id"]), r["name"], r["template"]) for r in rows
    ]


async def create_preset(pool: asyncpg.Pool, guild_id: int, name: str, template: str) -> int:
    """Raises asyncpg.UniqueViolationError when the guild has the name already (any case)."""
    return int(
        await pool.fetchval(
            "INSERT INTO poster_presets (guild_id, name, template) VALUES ($1, $2, $3) "
            "RETURNING id",
            guild_id,
            name,
            template,
        )
    )


async def update_preset(pool: asyncpg.Pool, guild_id: int, preset_id: int, template: str) -> bool:
    status = await pool.execute(
        "UPDATE poster_presets SET template = $3, updated_at = now() "
        "WHERE guild_id = $1 AND id = $2",
        guild_id,
        preset_id,
        template,
    )
    return status.endswith(" 1")


async def delete_preset(pool: asyncpg.Pool, guild_id: int, preset_id: int) -> bool:
    status = await pool.execute(
        "DELETE FROM poster_presets WHERE guild_id = $1 AND id = $2", guild_id, preset_id
    )
    return status.endswith(" 1")


def _asset_info(row) -> AssetInfo:
    return AssetInfo(int(row["id"]), int(row["guild_id"]), row["kind"], row["name"])


async def list_assets(pool: asyncpg.Pool, guild_id: int) -> list[AssetInfo]:
    """The guild's assets without their files, for listings."""
    rows = await pool.fetch(
        f"SELECT {_ASSET_COLS} FROM poster_assets WHERE guild_id = $1 ORDER BY id",
        guild_id,
    )
    return [_asset_info(r) for r in rows]


async def load_assets(pool: asyncpg.Pool, guild_id: int) -> list[Asset]:
    """The guild's assets with their files, for the renderer."""
    rows = await pool.fetch(
        f"SELECT {_ASSET_COLS}, data FROM poster_assets WHERE guild_id = $1 ORDER BY id",
        guild_id,
    )
    return [Asset(**vars(_asset_info(r)), data=r["data"]) for r in rows]


async def put_asset(
    pool: asyncpg.Pool, guild_id: int, kind: str, name: str, data: bytes
) -> int:
    """Store an asset and return its id.

    A guild has one club logo and one QR code, which are replaced (same id); fonts
    are added.
    """
    return await pool.fetchval(
        "INSERT INTO poster_assets (guild_id, kind, name, data) VALUES ($1, $2, $3, $4) "
        "ON CONFLICT (guild_id, kind) WHERE kind IN ('club_logo', 'qr') DO UPDATE "
        "SET name = EXCLUDED.name, data = EXCLUDED.data RETURNING id",
        guild_id,
        kind,
        name,
        data,
    )


async def get_image_asset(pool: asyncpg.Pool, guild_id: int, asset_id: int) -> bytes | None:
    """The stored PNG of the guild's club logo, QR code or image with this id, never a font."""
    return await pool.fetchval(
        "SELECT data FROM poster_assets "
        "WHERE guild_id = $1 AND id = $2 AND kind IN ('club_logo', 'qr', 'image')",
        guild_id,
        asset_id,
    )


async def delete_asset(pool: asyncpg.Pool, guild_id: int, asset_id: int) -> None:
    await pool.execute(
        "DELETE FROM poster_assets WHERE guild_id = $1 AND id = $2", guild_id, asset_id
    )
