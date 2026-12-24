"""The landing page: server panel, the bot's permissions, warnings and the area tiles."""
from __future__ import annotations

import datetime
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from bot.db import config
from bot.db import dj_applications as db_dj_apps
from bot.db import events as db_events
from bot.db import history as db_history
from bot.guild import home_guild
from bot.policy import BookingRules, current_rules
from bot.services import announcement_settings as ann_settings
from bot.services import discord_event_settings as de_settings
from bot.services import dj_apply_settings, poster_settings
from bot.services.lineup import future_events
from bot.services.management_lineup import MANAGEMENT_CHANNEL_KEY
from bot.timezone import local_today
from bot.version import VERSION
from bot.web.admin_rights_page import render_defaults_tile, render_rights_unreadable
from bot.web.pages import (
    _BRAND,
    _admin_row,
    _csrf_field,
    _e,
    _image,
    _message,
    _page,
    _sub_head,
    _sync_card,
    _time,
    id_row,
    labeled_input_parts,
)
from bot.web.service import ActionResult, AdminRow, ServerInfo, SyncStatus, dj_apply_missing

logger = logging.getLogger(__name__)

DJ_CHANNEL_KEY = "dj_channel"


@dataclass(frozen=True)
class Tile:
    title: str
    href: str
    status: str
    dot: str | None  # "on" | "off" | "warn" | None
    more: tuple[tuple[str, str | None], ...] = ()  # further (status, dot) rows
    wide: bool = False  # spans the whole row


@dataclass(frozen=True)
class Alert:
    text: str
    href: str
    link_text: str


@dataclass(frozen=True)
class Permission:
    name: str
    purpose: str
    ok: bool
    missing_in: tuple[str, ...]


@dataclass(frozen=True)
class ChannelSettings:
    """The configured channel ids (None: not set) and what depends on switches."""

    dj_channel: int | None = None
    management_channel: int | None = None
    announcement_channel: int | None = None
    poster_channel: int | None = None
    posters_on: bool = False
    members_intent: bool = False


@dataclass(frozen=True)
class OverviewFacts:
    """What the tiles show beyond the admin count and the sync status (None: unknown)."""

    djs: int | None = None
    next_event: datetime.date | None = None
    rules: BookingRules | None = None
    general_announcements_on: bool | None = None
    start_announcements_on: bool | None = None
    poster_on: bool | None = None
    discord_events_on: bool | None = None
    history_count: int | None = None
    dj_apply_on: bool | None = None
    dj_apply_review: bool = True
    dj_apply_open: int = 0
    dj_apply_missing: list[str] = field(default_factory=list)
    permissions: list[Permission] = field(default_factory=list)


# (name, purpose, channel kinds that need it)
_LINES: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("view_channel", "View channels", "see channels",
     ("dj", "management", "announcement", "poster")),
    ("send_messages", "Send messages", "menus, lineups", ("dj", "management", "announcement")),
    ("embed_links", "Embed links", "lineup cards", ("dj", "management", "announcement")),
    ("attach_files", "Attach files", "posters", ("announcement",)),
    ("read_message_history", "Read history", "poster images", ("poster",)),
    ("manage_messages", "Manage messages", "delete duplicated messages", ("management",)),
)


def _channel_label(channel: Any, channel_id: int) -> str:
    name = getattr(channel, "name", None)
    return f"#{name}" if isinstance(name, str) and name else f"channel {channel_id}"


def check_permissions(guild: Any, settings: ChannelSettings) -> list[Permission]:
    """The permission lines for the configured channels, plus the members access line.

    A line whose channels are not set is left out (nothing to check); a channel that no
    longer exists counts as missing for every line that uses it.
    """
    me = getattr(guild, "me", None)
    channels: dict[str, tuple[int, Any]] = {}
    ids = {
        "dj": settings.dj_channel,
        "management": settings.management_channel,
        "announcement": settings.announcement_channel,
        "poster": settings.poster_channel,
    }
    for kind, channel_id in ids.items():
        if channel_id is not None:
            channels[kind] = (channel_id, guild.get_channel(channel_id))
    lines: list[Permission] = []
    for attr, name, purpose, kinds in _LINES:
        if attr == "attach_files" and not settings.posters_on:
            continue
        missing: list[str] = []
        checked = False
        for kind in kinds:
            if kind not in channels:
                continue
            checked = True
            channel_id, channel = channels[kind]
            label = _channel_label(channel, channel_id)
            if channel is None or me is None:
                allowed = False
            else:
                allowed = bool(getattr(channel.permissions_for(me), attr, False))
            if not allowed and label not in missing:
                missing.append(label)
        if checked:
            lines.append(Permission(name, purpose, not missing, tuple(missing)))
    lines.append(Permission("Members access", "find DJs", settings.members_intent, ()))
    return lines


def discord_events_permission(guild: Any) -> Permission:
    """The server-wide permission line for Discord events, listed whether they are on or off."""
    return Permission("Create Events", "Discord events", de_settings.can_manage_events(guild), ())


def _int(raw: str | None) -> int | None:
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


async def gather_facts(ctx: Any, bot: Any, dj_count: int | None) -> OverviewFacts:
    """Read the values of the tiles and the permission lines (empty without a server)."""
    db = ctx.db
    guild = home_guild(bot)
    if db is None or guild is None:
        return OverviewFacts(djs=dj_count)
    events = future_events(await db_events.list_events(db), local_today())
    announce = await ann_settings.load_settings(db, guild.id)
    poster = await poster_settings.load(db, guild.id, getattr(ctx, "poster_intent", False))
    dj_channel = _int(await config.get_value(db, guild.id, DJ_CHANNEL_KEY))
    management = _int(await config.get_value(db, guild.id, MANAGEMENT_CHANNEL_KEY))
    discord_events = await de_settings.load(db, guild.id)
    dj_apply = await dj_apply_settings.load(db, guild.id)
    try:
        dj_apply_open = await db_dj_apps.count_open(db, guild.id)
    except Exception:
        logger.warning("Could not count the open DJ applications", exc_info=True)
        dj_apply_open = 0
    dj_apply_lacks: list[str] = []
    if dj_apply.enabled:
        try:
            dj_apply_lacks = await dj_apply_missing(
                db, guild, dj_apply.channel_id, dj_apply.review
            )
        except Exception:
            logger.warning("Could not check the DJ application settings", exc_info=True)
    try:
        history_count: int | None = await db_history.count(db, guild.id)
    except Exception:
        logger.warning("Could not count the history entries", exc_info=True)
        history_count = None
    intents = getattr(bot, "intents", None)
    settings = ChannelSettings(
        dj_channel=dj_channel,
        management_channel=management,
        announcement_channel=announce.channel_id,
        poster_channel=poster.channel_id,
        posters_on=poster.enabled,
        members_intent=bool(getattr(intents, "members", False)),
    )
    return OverviewFacts(
        djs=dj_count,
        next_event=events[0].date if events else None,
        rules=await current_rules(db, bot),
        general_announcements_on=announce.general_enabled,
        start_announcements_on=announce.start_enabled,
        poster_on=poster.enabled,
        discord_events_on=discord_events.enabled,
        history_count=history_count,
        dj_apply_on=dj_apply.enabled,
        dj_apply_review=dj_apply.review,
        dj_apply_open=dj_apply_open,
        dj_apply_missing=dj_apply_lacks,
        permissions=[*check_permissions(guild, settings), discord_events_permission(guild)],
    )


def build_alerts(
    sync: SyncStatus | None, notion_problem: str | None, notion_paused: bool = False
) -> list[Alert]:
    alerts: list[Alert] = []
    if notion_problem:
        effect = (
            "Booking and edits are paused."
            if notion_paused
            else "Booking and the lineup keep working."
        )
        alerts.append(
            Alert(
                f"Notion databases not found: {notion_problem} {effect}",
                "/notion/recreate",
                "Create new databases",
            )
        )
    if sync is None:
        return alerts
    if sync.can_retry and sync.problem:
        effect = " Booking and edits are paused." if notion_paused else ""
        alerts.append(
            Alert(
                f"The one-time Notion import has not run.{effect} {sync.problem}",
                "/sync",
                "Open Notion sync",
            )
        )
    if sync.enabled:
        count = len(sync.issues)
        if count:
            noun = "conflict or warning" if count == 1 else "conflicts and warnings"
            alerts.append(Alert(f"{count} open sync {noun}.", "/sync", "Resolve them"))
        if sync.last_error:
            alerts.append(
                Alert(f"Last sync error: {sync.last_error}", "/sync", "Open Notion sync")
            )
    return alerts


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _rules_text(rules: BookingRules | None) -> str:
    if rules is None:
        return "Slot limit and cancel cutoff"
    slots = f"max. {rules.slot_limit_max} slots" if rules.slot_limit_enabled else "no slot limit"
    cutoff = (
        f"cancel until {rules.cancel_cutoff_minutes} min before"
        if rules.cancel_cutoff_enabled
        else "no cancel cutoff"
    )
    return f"{slots.capitalize()} · {cutoff}"


def _switch(on: bool | None) -> tuple[str, str | None]:
    if on is None:
        return "", None
    return ("On", "on") if on else ("Off", "off")


def _announcements_tile(facts: OverviewFacts) -> Tile:
    """One row per announcement kind, each with its own dot."""
    rows = []
    for label, on in (
        ("General announcements", facts.general_announcements_on),
        ("Start announcements", facts.start_announcements_on),
    ):
        status, dot = _switch(on)
        rows.append((f"{label}: {status.lower()}" if status else "", dot))
    return Tile("Announcements", "/announcements", *rows[0], more=(rows[1],))


def _dj_apply_tile(facts: OverviewFacts) -> Tile:
    on = facts.dj_apply_on
    if on is None:
        return Tile("DJ applications", "/dj-applications", "", None)
    dot = "on" if on else "off"
    if not on:
        status = "off"
    elif facts.dj_apply_missing:
        status, dot = "on, missing: " + ", ".join(facts.dj_apply_missing), "warn"
    else:
        status = "on, review required" if facts.dj_apply_review else "on, instant"
    if facts.dj_apply_open > 0:
        status += f", {facts.dj_apply_open} open"
    return Tile("DJ applications", "/dj-applications", status, dot)


def _history_tile(facts: OverviewFacts) -> Tile:
    n = facts.history_count
    if n is None:  # the count could not be read: unknown, not empty
        status = ""
    else:
        status = "no entries yet" if n == 0 else _plural(n, "entry", "entries")
    return Tile("History", "/history", status, None)


def build_tiles(admin_count: int, facts: OverviewFacts, sync: SyncStatus | None) -> list[Tile]:
    djs = "" if facts.djs is None else _plural(facts.djs, "DJ", "DJs")
    if facts.next_event is None:
        schedule = "No upcoming event"
    else:
        schedule = f"Next event {facts.next_event.strftime('%a %d.%m.%Y')}"
    post, post_dot = _switch(facts.poster_on)
    de, de_dot = _switch(facts.discord_events_on)
    tiles = [
        Tile("Event overview", "/events", schedule, None, wide=True),
        Tile("Admins", "/admins", f"{admin_count} with bot commands", None),
        Tile("DJs", "/djs", djs, None),
        Tile("Schedule", "/schedule", schedule, None),
        Tile("Booking rules", "/booking-rules", _rules_text(facts.rules), None),
        _announcements_tile(facts),
        Tile("Discord events", "/discord-events", de, de_dot),
        Tile("Poster", "/poster", post, post_dot),
        _dj_apply_tile(facts),
        _history_tile(facts),
    ]
    if sync is not None and sync.enabled:
        open_issues = len(sync.issues)
        status = f"Last sync {_time(sync.last_run)} · " + _plural(
            open_issues, "open conflict", "open conflicts"
        )
        tiles.append(Tile("Notion sync", "/sync", status, "warn" if open_issues else "on"))
    tiles.append(Tile("Data & backup", "/data", "Download or restore", None))
    return tiles


def _permission_html(perm: Permission) -> str:
    mark = '<span class="y">✓</span>' if perm.ok else '<span class="n">✗</span>'
    title = ""
    if perm.missing_in:
        title = f' title="Missing in {_e(", ".join(perm.missing_in))}"'
    return (
        f"{mark}<span{title}>{_e(perm.name)} <small>· {_e(perm.purpose)}</small></span>"
    )


def _tile_html(tile: Tile) -> str:
    rows = ""
    for status, dot in ((tile.status, tile.dot), *tile.more):
        extra = "" if dot in (None, "on") else f" {dot}"
        mark = f'<span class="dot{extra}"></span>' if dot else ""
        rows += f'<div class="s">{mark}{_e(status)}</div>'
    wide = " wide" if tile.wide else ""
    return (
        f'<a class="tile{wide}" href="{_e(tile.href)}">'
        f'<div class="t">{_e(tile.title)} <i>→</i></div>'
        f"{rows}</a>"
    )


def _alert_html(alert: Alert) -> str:
    return (
        f'<a class="msg err" href="{_e(alert.href)}">{_e(alert.text)} '
        f'<span class="go">{_e(alert.link_text)} →</span></a>'
    )


def _version_html() -> str:
    return f' <small class="ver">v{_e(VERSION)}</small>' if VERSION else ""


def render_overview(
    server: ServerInfo | None,
    permissions: list[Permission],
    tiles: list[Tile],
    alerts: list[Alert],
    csrf: str,
    message: ActionResult | None = None,
) -> str:
    if server is None:
        server_html = '<p class="muted">The bot is not on a server yet.</p>'
    else:
        perms = "".join(_permission_html(p) for p in permissions)
        server_html = (
            f'<div class="srv">{_image(server.icon_url, "planet")}'
            f'<div class="who"><b>{_e(server.name)}</b><small>Server ID {_e(server.guild_id)} '
            "&middot; the server the bot works on</small></div></div>"
            + (f'<div class="perm">{perms}</div>' if permissions else "")
        )
    return _page(
        f'<div class="top"><div class="brand">{_BRAND}{_version_html()}</div>'
        f'<form method="post" action="/logout">{_csrf_field(csrf)}'
        '<button class="btn g" type="submit">Log out</button></form></div>'
        f"{_message(message)}"
        f"{''.join(_alert_html(a) for a in alerts)}"
        f'<section class="card"><h3>Server</h3>{server_html}</section>'
        f'<div class="tiles">{"".join(_tile_html(t) for t in tiles)}</div>'
    )


def _sub_page(csrf: str, message: ActionResult | None, *cards: str) -> str:
    """A sub page: brand, Log out and back link, an optional message, then the cards."""
    return _page(f"{_sub_head(csrf)}{_message(message)}{''.join(cards)}")


def render_admins(
    rows: list[AdminRow],
    csrf: str,
    message: ActionResult | None = None,
    defaults: Mapping[str, bool] | None = None,
    rights_unreadable: bool = False,
) -> str:
    """The Admins page; the default rights tile at the bottom when ``defaults`` is given."""
    items = "".join(_admin_row(row, i) for i, row in enumerate(rows))
    if not rows:
        items = '<p class="muted">No admins yet.</p>'
    add = (
        '<section class="card"><h3>Add an admin</h3>'
        '<p class="muted">Admins can use the bot\'s admin commands switched on for them in '
        "Discord. The admin page password gives full control of this page, including "
        "changing rights, and belongs to owners only. Owners are set with ADMIN_USER_IDS "
        "and cannot be removed here.</p>"
        f'<form method="post" action="/admins/add">{_csrf_field(csrf)}'
        + id_row(
            [
                labeled_input_parts(
                    "id", "Discord user ID", "", helper="Only digits, 17 to 20 long",
                    required=True, maxlength=25, check="digits:17-20", clear=True,
                    extra=' inputmode="numeric"',
                )
            ],
            '<button class="btn" type="submit">Add admin</button>',
        )
        + "</form></section>"
    )
    return _sub_page(
        csrf,
        message,
        add,
        f'<section class="card"><h3>Admins with bot commands ({len(rows)})</h3>{items}</section>',
        render_defaults_tile(defaults, csrf) if defaults is not None else "",
        render_rights_unreadable() if defaults is None and rights_unreadable else "",
    )


def render_data(sync: SyncStatus | None, csrf: str, message: ActionResult | None = None) -> str:
    holds = (
        '<section class="card"><h3>What a backup holds</h3>'
        "<p>One file with the whole database: events, slots, DJs with their logos, all "
        "settings, announcement rules and texts, the poster template with its uploads, and "
        "the admins added here.</p>"
        '<p class="muted">Not in the file: the bot token and other environment keys, and '
        "Discord itself (channels, messages).</p></section>"
    )
    download = (
        '<section class="card"><h3>Download a backup</h3>'
        "<p>Saves the current state as a .gz file on your computer. Nothing changes on the "
        "server.</p>"
        '<div class="actions"><a class="btn" href="/backup/export">Download a backup</a>'
        "</div></section>"
    )
    busy = sync.maintenance if sync is not None else None
    busy_html = f'<p class="msg err">{_e(busy)}</p>' if busy else ""
    restore = (
        '<section class="card"><h3>Restore a backup</h3>'
        f"{busy_html}"
        "<p>Replaces the whole database with the file, in one step. Changes made since the "
        "backup are lost.</p>"
        '<p class="muted">The bot first saves a safety backup of the current data. Bookings '
        "and edits are refused while the restore runs. A file from a newer bot version is "
        "refused. With Notion set up, everything is written to Notion again afterwards.</p>"
        '<div class="actions"><a class="btn red" href="/backup/import">Restore a backup'
        "\u2026</a></div></section>"
    )
    transfer = (
        '<section class="card"><h3>Transfer DJs</h3>'
        "<p>Export chosen DJs (profile and logo) to a file, or import such a file from "
        "another RaveBot. An import adds to the existing DJs and never replaces anything "
        "like a restore does: for each DJ that matches an existing one you choose to keep "
        "the old or use the new data.</p>"
        '<div class="actions"><a class="btn g" href="/djs/export">Export DJs</a>'
        '<a class="btn" href="/djs/import">Import DJs</a></div></section>'
    )
    return _sub_page(csrf, message, holds, download, restore, transfer)


_SYNC_EXPLAIN = (
    '<section class="card"><h3>What the sync does</h3>'
    "<p>PostgreSQL is the bot's own database and always wins for bookings. Notion is an "
    "optional mirror: every change the bot makes is written to Notion in the background, "
    "and edits you make by hand in Notion are picked up on the next sync.</p>"
    '<p class="muted">A <b>conflict</b> means the same entry was changed in both places '
    "since the last sync; choose which side to keep. A <b>warning</b> means Notion holds "
    "something the bot could not use (for example a deleted row); resync writes the bot's "
    "data to Notion again. A slow or unreachable Notion never delays a booking.</p></section>"
)


def render_sync(
    sync: SyncStatus | None,
    csrf: str,
    message: ActionResult | None = None,
    unreadable: bool = False,
) -> str:
    """``unreadable``: the status read failed (sync is None), not that Notion is off."""
    card = _sync_card(sync)
    if not card:
        problem = (
            f'<p class="msg err">{_e(sync.problem)}</p>' if sync is not None and sync.problem
            else ""
        )
        note = (
            "The sync status could not be read. Try again in a moment."
            if unreadable
            else "Notion sync is not set up, so there is nothing to sync or resolve."
        )
        card = (
            '<section class="card"><h3>Notion sync</h3>'
            f'{problem}<p class="muted">{note}</p></section>'
        )
    return _sub_page(csrf, message, _SYNC_EXPLAIN, card)
