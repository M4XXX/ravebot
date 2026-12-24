"""Write admin page views with sample data to HTML files (for the README screenshots).

Run from the repository root:
    uv run python docs/assets/src/render_admin_page.py DASHBOARD.html SCHEDULE.html RIGHTS.html
"""
import datetime
import sys

from bot.db.outbox import OutboxStats
from bot.notion.models import EventInfo
from bot.policy import BookingRules
from bot.services.admin_rights import RIGHT_KEYS
from bot.services.schedule import ScheduleDate
from bot.services.schedule_rules import Rule
from bot.web.admin_rights_page import render_admin_rights
from bot.web.overview import (
    OverviewFacts,
    Permission,
    build_alerts,
    build_tiles,
    render_overview,
)
from bot.web.pages import render_schedule
from bot.web.schedule_page import RuleView, ScheduleOverview
from bot.web.service import ActionResult, AdminRow, ServerInfo, SyncStatus, UserInfo

NOW = datetime.datetime(2026, 11, 28, 18, 4, tzinfo=datetime.UTC)

rows = [
    AdminRow(UserInfo(123456789012345678, "M4XXX", None, True), True),
    AdminRow(UserInfo(234567890123456789, "Luna", None, True), False),
    AdminRow(UserInfo(345678901234567890, None, None, False), False),
]
sync = SyncStatus(
    enabled=True,
    last_run=NOW,
    last_error=None,
    outbox=OutboxStats(count=0, oldest=None, last_error=None),
    issues=[],
    problem=None,
    maintenance=None,
)
facts = OverviewFacts(
    djs=23,
    next_event=datetime.date(2026, 12, 5),
    rules=BookingRules(),
    general_announcements_on=True,
    start_announcements_on=True,
    poster_on=True,
    discord_events_on=True,
    history_count=33,
    dj_apply_on=True,
    permissions=[
        Permission("View channels", "see channels", True, ()),
        Permission("Send messages", "menus, lineups", True, ()),
        Permission("Embed links", "lineup cards", True, ()),
        Permission("Attach files", "posters", True, ()),
        Permission("Read history", "poster images", True, ()),
        Permission("Manage messages", "delete duplicated messages", False, ("#dj-booking",)),
        Permission("Members access", "find DJs", True, ()),
    ],
)
dashboard = render_overview(
    ServerInfo(987654321098765432, "Rave Galaxy", None),
    facts.permissions,
    build_tiles(len(rows), facts, sync),
    build_alerts(sync, None),
    "preview",
    ActionResult(True, "Added Luna."),
)


def event(day: int, month: int, genre: str, location: str, by_hand: bool = False) -> EventInfo:
    date = datetime.date(2026, month, day)
    return EventInfo(
        page_id=f"ev-{date.isoformat()}",
        event_id=f"{date.isoformat()} Rave Night",
        date=date,
        status=None,
        genre=genre,
        notes="Doors open 19:30." if day == 5 else None,
        slot_count=6,
        start=datetime.time(20, 0),
        slot_minutes=60,
        slots=(),
        location=location,
        location_by_hand=by_hand,
    )


events = [
    event(5, 12, "Techno", "Club Vortex"),
    event(12, 12, "Techno", "Warehouse 9"),
    event(19, 12, "Techno", "Club Vortex"),
    event(26, 12, "Techno", "Rooftop Stage", by_hand=True),
]
dates = [ScheduleDate(e.date, e) for e in events]
second = datetime.date(2026, 12, 12)
overview = ScheduleOverview(
    enabled=True,
    interval_days=7,
    first_date=datetime.date(2026, 12, 5),
    lookahead=4,
    defaults={"genre": "Techno", "location": "Club Vortex"},
    rules=[
        RuleView(
            Rule(1, "location", "Warehouse 9", 2, second),
            "Rave Night · 12.12.2026",
        )
    ],
    dates=dates,
    anchors=dates,
    pending=0,
)
schedule = render_schedule(
    overview,
    [(d.label, d.date.isoformat()) for d in dates],
    "preview",
    ActionResult(True, "The rule was added."),
)

defaults = dict.fromkeys(RIGHT_KEYS, True)
custom = dict(defaults)
for key in ("setup", "schedule default", "schedule apply", "cancel event", "dj remove"):
    custom[key] = False
rights = render_admin_rights(rows[1], custom, defaults, "preview")

for path, html in zip(sys.argv[1:4], (dashboard, schedule, rights), strict=True):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(html)
