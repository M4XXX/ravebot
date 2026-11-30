"""The landing page: server panel, the bot's permissions, warnings and the area tiles."""
from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass, field
from typing import Any

from bot.db import config
from bot.db import events as db_events
from bot.policy import BookingRules, current_rules
from bot.services import announcement_settings as ann_settings
from bot.services import poster_settings
from bot.services.lineup import future_events
from bot.services.management_lineup import MANAGEMENT_CHANNEL_KEY
from bot.timezone import local_today
from bot.web.pages import (
    _BRAND,
    _admin_row,
    _csrf_field,
    _e,
    _image,
    _message,
    _page,
    _sync_card,
    _time,
    labeled_input,
)
from bot.web.service import ActionResult, AdminRow, ServerInfo, SyncStatus

logger = logging.getLogger(__name__)

DJ_CHANNEL_KEY = "dj_channel"


@dataclass(frozen=True)
class Tile:
    title: str
    href: str
    status: str
    dot: str | None  # "on" | "off" | "warn" | None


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
    announcements_on: bool | None = None
    poster_on: bool | None = None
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


def _int(raw: str | None) -> int | None:
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


async def gather_facts(ctx: Any, bot: Any, dj_count: int | None) -> OverviewFacts:
    """Read the values of the tiles and the permission lines (empty without a server)."""
    db = ctx.db
    guilds = getattr(bot, "guilds", None)
    if db is None or not guilds:
        return OverviewFacts(djs=dj_count)
    guild = guilds[0]
    events = future_events(await db_events.list_events(db), local_today())
    announce = await ann_settings.load_settings(db, guild.id)
    poster = await poster_settings.load(db, guild.id, getattr(ctx, "poster_intent", False))
    dj_channel = _int(await config.get_value(db, guild.id, DJ_CHANNEL_KEY))
    management = _int(await config.get_value(db, guild.id, MANAGEMENT_CHANNEL_KEY))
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
        announcements_on=announce.general_enabled or announce.start_enabled,
        poster_on=poster.enabled,
        permissions=check_permissions(guild, settings),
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


def build_tiles(admin_count: int, facts: OverviewFacts, sync: SyncStatus | None) -> list[Tile]:
    djs = "" if facts.djs is None else _plural(facts.djs, "DJ", "DJs")
    if facts.next_event is None:
        schedule = "No upcoming event"
    else:
        schedule = f"Next event {facts.next_event.strftime('%a %d.%m.%Y')}"
    ann, ann_dot = _switch(facts.announcements_on)
    post, post_dot = _switch(facts.poster_on)
    tiles = [
        Tile("Admins", "/admins", f"{admin_count} with bot commands", None),
        Tile("DJs", "/djs", djs, None),
        Tile("Schedule", "/schedule", schedule, None),
        Tile("Booking rules", "/booking-rules", _rules_text(facts.rules), None),
        Tile("Announcements", "/announcements", ann, ann_dot),
        Tile("Poster", "/poster", post, post_dot),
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
    extra = "" if tile.dot in (None, "on") else f" {tile.dot}"
    dot = f'<span class="dot{extra}"></span>' if tile.dot else ""
    return (
        f'<a class="tile" href="{_e(tile.href)}"><div class="t">{_e(tile.title)} <i>→</i></div>'
        f'<div class="s">{dot}{_e(tile.status)}</div></a>'
    )


def _alert_html(alert: Alert) -> str:
    return (
        f'<a class="msg err" href="{_e(alert.href)}">{_e(alert.text)} '
        f'<span class="go">{_e(alert.link_text)} →</span></a>'
    )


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
        f'<div class="top"><div class="brand">{_BRAND}</div>'
        f'<form method="post" action="/logout">{_csrf_field(csrf)}'
        '<button class="btn g" type="submit">Log out</button></form></div>'
        f"{_message(message)}"
        f"{''.join(_alert_html(a) for a in alerts)}"
        f'<section class="card"><h3>Server</h3>{server_html}</section>'
        f'<div class="tiles">{"".join(_tile_html(t) for t in tiles)}</div>'
    )


_BACK = '<a class="back" href="/">\u2190 Back to the overview</a>'


def _sub_page(csrf: str, message: ActionResult | None, *cards: str) -> str:
    """A sub page: brand and log out, back link, an optional message, then the cards."""
    return _page(
        f'<div class="top"><div class="brand">{_BRAND}</div>'
        f'<form method="post" action="/logout">{_csrf_field(csrf)}'
        '<button class="btn g" type="submit">Log out</button></form></div>'
        f"{_BACK}{_message(message)}{''.join(cards)}"
    )


def render_admins(rows: list[AdminRow], csrf: str, message: ActionResult | None = None) -> str:
    items = "".join(_admin_row(row, i) for i, row in enumerate(rows))
    if not rows:
        items = '<p class="muted">No admins yet.</p>'
    add = (
        '<section class="card"><h3>Add an admin</h3>'
        f'<form method="post" action="/admins/add">{_csrf_field(csrf)}'
        + labeled_input(
            "id", "Discord user ID", "", helper="Only digits, 17 to 20 long", required=True,
            maxlength=25, check="digits:17-20", clear=True, extra=' inputmode="numeric"',
        )
        + '<div class="actions"><button class="btn" type="submit">Add</button></div></form>'
        '<p class="muted">Admins can use the admin commands and log in here. Owners are set '
        "with ADMIN_USER_IDS in the environment and cannot be changed on this page. Name and "
        "picture are shown when the person is on the server.</p></section>"
    )
    return _sub_page(
        csrf,
        message,
        add,
        f'<section class="card"><h3>Admins with bot commands ({len(rows)})</h3>{items}</section>',
    )


def render_data(sync: SyncStatus | None, csrf: str, message: ActionResult | None = None) -> str:
    holds = (
        '<section class="card"><h3>What a backup holds</h3>'
        "<p>Events, slots, DJs with their logos, settings, announcement and poster setup, "
        "and the admins added here.</p>"
        '<p class="muted">It does not hold the environment keys (tokens, passwords, '
        "ADMIN_USER_IDS) or anything that lives in Discord itself: messages, channels, "
        "roles and members.</p></section>"
    )
    download = (
        '<section class="card"><h3>Download a backup</h3>'
        "<p>Saves the whole database as one file. Nothing changes on the server.</p>"
        '<div class="actions"><a class="btn" href="/backup/export">Download a backup</a>'
        "</div></section>"
    )
    busy = sync.maintenance if sync is not None else None
    busy_html = f'<p class="msg err">{_e(busy)}</p>' if busy else ""
    restore = (
        '<section class="card"><h3>Restore a backup</h3>'
        f"{busy_html}"
        "<p>A restore replaces the whole database with the file. Changes made since the "
        "backup are lost.</p>"
        '<p class="muted">The bot saves a safety backup of the current data first. You '
        "confirm on the next page before anything is replaced.</p>"
        '<div class="actions"><a class="btn red" href="/backup/import">Restore a backup</a>'
        "</div></section>"
    )
    return _sub_page(csrf, message, holds, download, restore)


_SYNC_EXPLAIN = (
    '<section class="card"><h3>How the sync works</h3>'
    "<p>PostgreSQL is the bot's own database. For bookings it always wins. Notion is an "
    "optional mirror of it.</p>"
    "<p>Hand edits in Notion are picked up on the next sync. A slow Notion never delays a "
    "booking.</p>"
    '<p class="muted"><b>A conflict</b> is something changed in both places: choose which '
    "side to keep. <b>A warning</b> means Notion holds something the bot cannot use, for "
    "example a deleted row: fix it in Notion or resync.</p></section>"
)


def render_sync(sync: SyncStatus | None, csrf: str, message: ActionResult | None = None) -> str:
    card = _sync_card(sync)
    if not card:
        # Notion is off (or its status is unreadable): say so, and show the problem the
        # warning bar pointed here for.
        problem = (
            f'<p class="msg err">{_e(sync.problem)}</p>' if sync is not None and sync.problem
            else ""
        )
        card = (
            '<section class="card"><h3>Notion sync</h3>'
            f'{problem}<p class="muted">Notion sync is not set up, so there is nothing to '
            "sync or resolve.</p></section>"
        )
    return _sub_page(csrf, message, _SYNC_EXPLAIN, card)
