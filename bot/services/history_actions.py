"""Registry of the actions the admin history knows: every admin right, every owner-only
command and every state-changing admin page route.

Each key is either recorded (``exempt`` is None) under an area, or exempt with the reason
(read-only, a check, a preview, sign in or out). Discord actions use the right key
(``"dj add"``, ``"button:poster-review"``, ``"admins add"``); admin page actions use
``"web:<METHOD> <canonical route path>"`` exactly as aiohttp reports ``resource.canonical``.

Kept free of heavy imports (no web app, no disnake, no asyncpg): the coverage tests compare
these literals with the admin rights list and with the registered routes.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Action:
    key: str
    area: str
    exempt: str | None = None  # the reason it is not recorded; None means recorded


SETUP = "Setup"
SCHEDULE = "Schedule"
EVENTS = "Events"
DJS = "DJs"
POSTERS = "Posters"
ANNOUNCEMENTS = "Announcements"
ADMINS = "Admins"
BOOKING_RULES = "Booking rules"
DISCORD_EVENTS = "Discord events"
DJ_APPLICATIONS = "DJ applications"
DATA = "Data and backup"

AREAS: tuple[str, ...] = (
    SETUP,
    SCHEDULE,
    EVENTS,
    DJS,
    POSTERS,
    ANNOUNCEMENTS,
    ADMINS,
    BOOKING_RULES,
    DISCORD_EVENTS,
    DJ_APPLICATIONS,
    DATA,
)

READ_ONLY = "read-only"
CHECK_ONLY = "check only, nothing is saved"
PREVIEW_ONLY = "preview only, nothing is saved"
SIGN_IN_OUT = "sign in or out, not a change"

_ENTRIES: tuple[Action, ...] = (
    # Discord: setup
    Action("setup", SETUP),
    Action("config show", SETUP, READ_ONLY),
    # Discord: schedule
    Action("schedule show", SCHEDULE, READ_ONLY),
    Action("schedule default", SCHEDULE),
    Action("schedule apply", SCHEDULE),
    Action("schedule rule add", SCHEDULE),
    Action("schedule rule edit", SCHEDULE),
    Action("schedule rule remove", SCHEDULE),
    # Discord: events
    Action("create event", EVENTS),
    Action("edit event", EVENTS),
    Action("cancel event", EVENTS),
    Action("post lineup update", EVENTS),
    # Sends the lineup details to the admin by DM; changes nothing.
    Action("button:lineup-info", EVENTS, READ_ONLY),
    Action("button:log-reply", EVENTS),
    # Discord: DJs
    Action("book dj slot", DJS),
    Action("cancel dj slot", DJS),
    Action("invite dj", DJS),
    Action("automatic dj booking", DJS),
    Action("list all djs", DJS, READ_ONLY),
    Action("dj add", DJS),
    Action("dj edit", DJS),
    Action("dj remove", DJS),
    # Discord: DJ applications
    Action("button:dj-application-review", DJ_APPLICATIONS),
    Action("button:dj-application-clear", DJ_APPLICATIONS),
    # Discord: posters
    Action("poster show", POSTERS, READ_ONLY),
    Action("poster enable", POSTERS),
    Action("poster disable", POSTERS),
    Action("poster channel", POSTERS),
    Action("button:poster-review", POSTERS),
    # Discord: announcements
    Action("announcements show", ANNOUNCEMENTS, READ_ONLY),
    Action("announcements channel", ANNOUNCEMENTS),
    Action("announcements general", ANNOUNCEMENTS),
    Action("announcements start", ANNOUNCEMENTS),
    Action("announcements publish", ANNOUNCEMENTS),
    Action("announcements poster", ANNOUNCEMENTS),
    Action("announcements rule add", ANNOUNCEMENTS),
    Action("announcements rule edit", ANNOUNCEMENTS),
    Action("announcements rule remove", ANNOUNCEMENTS),
    # Discord: owner-only commands
    Action("admins add", ADMINS),
    Action("admins remove", ADMINS),
    Action("admins list", ADMINS, READ_ONLY),
    # Admin page: sign in and out
    Action("web:POST /login", ADMINS, SIGN_IN_OUT),
    Action("web:POST /logout", ADMINS, SIGN_IN_OUT),
    # Admin page: admins and rights
    Action("web:POST /admins/add", ADMINS),
    Action("web:POST /admins/remove", ADMINS),
    Action("web:POST /admins/rights", ADMINS),
    Action("web:POST /admins/rights/reset", ADMINS),
    Action("web:POST /admins/rights/defaults", ADMINS),
    # Admin page: DJs
    Action("web:POST /djs/add", DJS),
    Action("web:POST /djs/edit", DJS),
    Action("web:POST /djs/delete", DJS),
    Action("web:POST /djs/check", DJS, CHECK_ONLY),
    Action("web:POST /djs/preview/poster", DJS, PREVIEW_ONLY),
    Action("web:POST /djs/export", DJS, READ_ONLY),
    Action("web:POST /djs/import", DJS, PREVIEW_ONLY),
    Action("web:POST /djs/import/apply", DJS),
    # Admin page: booking rules
    Action("web:POST /booking-rules", BOOKING_RULES),
    # Admin page: announcements
    Action("web:POST /announcements", ANNOUNCEMENTS),
    Action("web:POST /announcements/settings", ANNOUNCEMENTS),
    Action("web:POST /announcements/rules/add", ANNOUNCEMENTS),
    Action("web:POST /announcements/rules/{id}/edit", ANNOUNCEMENTS),
    Action("web:POST /announcements/rules/{id}/remove", ANNOUNCEMENTS),
    Action("web:POST /announcements/templates/{kind}/check", ANNOUNCEMENTS, CHECK_ONLY),
    Action("web:POST /announcements/templates/{kind}/save", ANNOUNCEMENTS),
    # Admin page: Discord events
    Action("web:POST /discord-events/settings", DISCORD_EVENTS),
    Action("web:POST /discord-events/template/check", DISCORD_EVENTS, CHECK_ONLY),
    Action("web:POST /discord-events/template/save", DISCORD_EVENTS),
    Action("web:POST /discord-events/font", DISCORD_EVENTS),
    Action("web:POST /discord-events/preview", DISCORD_EVENTS, PREVIEW_ONLY),
    # Admin page: DJ applications
    Action("web:POST /dj-applications/settings", DJ_APPLICATIONS),
    Action("web:POST /dj-applications/clear", DJ_APPLICATIONS),
    # Admin page: posters
    Action("web:POST /poster/preview", POSTERS, PREVIEW_ONLY),
    Action("web:POST /poster/template/save", POSTERS),
    Action("web:POST /poster/template/reset", POSTERS),
    Action("web:POST /poster/presets/save", POSTERS),
    Action("web:POST /poster/presets/update", POSTERS),
    Action("web:POST /poster/presets/delete", POSTERS),
    Action("web:POST /poster/settings", POSTERS),
    Action("web:POST /poster/assets/add", POSTERS),
    Action("web:POST /poster/assets/remove", POSTERS),
    # Admin page: events
    Action("web:POST /events/cancel-event", EVENTS),
    Action("web:POST /events/book", EVENTS),
    Action("web:POST /events/cancel", EVENTS),
    # Admin page: schedule
    Action("web:POST /schedule/defaults", SCHEDULE),
    Action("web:POST /schedule/rules/add", SCHEDULE),
    Action("web:POST /schedule/rules/{id}/edit", SCHEDULE),
    Action("web:POST /schedule/rules/{id}/remove", SCHEDULE),
    Action("web:POST /schedule/events/{uid}", SCHEDULE),
    Action("web:POST /schedule/apply", SCHEDULE),
    # Saves directly when the grid is unchanged, otherwise shows the confirmation page.
    Action("web:POST /schedule/settings", SCHEDULE),
    Action("web:POST /schedule/settings/confirm", SCHEDULE),
    Action("web:POST /schedule/lineup", SCHEDULE),
    # Admin page: data, backup and Notion sync
    Action("web:POST /backup/import", DATA),
    Action("web:POST /notion/recreate", DATA),
    Action("web:POST /sync/rebuild", DATA),
    Action("web:POST /sync/resync", DATA),
    Action("web:POST /sync/retry-import", DATA),
    Action("web:POST /sync/issues/{id}", DATA),
)

ACTIONS: dict[str, Action] = {a.key: a for a in _ENTRIES}
if len(ACTIONS) != len(_ENTRIES):  # pragma: no cover - guards a copy and paste slip
    raise RuntimeError("history_actions: duplicate action key")
