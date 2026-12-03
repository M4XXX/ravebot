"""Discord scheduled events: pure field building (the service class follows)."""
import datetime
from dataclasses import dataclass

from bot.notion.models import EventInfo
from bot.services.announcement_template import (
    DISCORD_EVENT,
    event_end,
    fit_description,
    fit_text,
    render,
)
from bot.services.announcements import digest

NAME_LIMIT = 100
LOCATION_LIMIT = 100
NO_LOCATION = "To be announced"


@dataclass(frozen=True)
class EventFields:
    name: str
    start: datetime.datetime
    end: datetime.datetime
    location: str
    description: str


def build_fields(event: EventInfo, template: str, now: datetime.datetime) -> EventFields:
    """The Discord event fields for `event`, each within Discord's limits (UTF-16 units)."""
    return EventFields(
        name=fit_text(event.event_id, NAME_LIMIT),
        start=event.slot_start(0),
        end=event_end(event),
        location=fit_text(event.location or NO_LOCATION, LOCATION_LIMIT),
        description=fit_description(render(template, event, DISCORD_EVENT, now)),
    )


def fields_digest(fields: EventFields, poster_id: int | None) -> str:
    """A stable hash of everything that is pushed to Discord, to skip no-op edits."""
    parts = [
        fields.name,
        fields.start.isoformat(),
        fields.end.isoformat(),
        fields.location,
        fields.description,
        "" if poster_id is None else str(poster_id),
    ]
    return digest("\x1f".join(parts))
