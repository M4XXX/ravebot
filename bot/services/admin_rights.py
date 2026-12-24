"""Registry of per-admin command rights and the pure rule that resolves them.

Every admin-only slash command leaf is one right, keyed by its qualified name. The owner-only
commands are not rights. Buttons follow the right of the command they belong to.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Right:
    key: str
    label: str
    group: str
    kind: Literal["command", "button"]
    sensitive: bool = False
    includes: str = ""


def _c(key: str, label: str, group: str, *, sensitive: bool = False, includes: str = "") -> Right:
    return Right(key, label, group, "command", sensitive, includes)


def _b(key: str, label: str, group: str) -> Right:
    return Right(key, label, group, "button")


_SETUP = "Setup"
_SCHEDULE = "Schedule"
_EVENTS = "Events"
_DJS = "DJs"
_POSTERS = "Posters"
_ANNOUNCEMENTS = "Announcements"

_SETUP_RIGHTS = (
    _c(
        "setup",
        "Run the setup wizard",
        _SETUP,
        sensitive=True,
        includes="also changes channels, schedule rules, posters, announcements and applies "
        "changes to events",
    ),
    _c("config show", "Show the bot configuration", _SETUP),
)
_SCHEDULE_RIGHTS = (
    _c("schedule show", "Show the schedule", _SCHEDULE),
    _c("schedule default", "Change the default schedule", _SCHEDULE, sensitive=True),
    _c("schedule apply", "Apply schedule changes to events", _SCHEDULE, sensitive=True),
    _c("schedule rule add", "Add a schedule rule", _SCHEDULE, sensitive=True),
    _c("schedule rule edit", "Edit a schedule rule", _SCHEDULE, sensitive=True),
    _c("schedule rule remove", "Remove a schedule rule", _SCHEDULE, sensitive=True),
)
_EVENT_RIGHTS = (
    _c("create event", "Create an event", _EVENTS),
    _c("edit event", "Change an event: genre, location, note", _EVENTS),
    _c(
        "cancel event",
        "Cancel an event",
        _EVENTS,
        sensitive=True,
        includes="also cancels its bookings",
    ),
    _c("post lineup update", "Post a lineup update", _EVENTS),
    _b("button:lineup-info", "Use the lineup info buttons", _EVENTS),
    _b("button:log-reply", "Reply to DJs from the log", _EVENTS),
)
_DJ_RIGHTS = (
    _c("book dj slot", "Book a DJ into a slot", _DJS),
    _c("cancel dj slot", "Cancel a DJ slot", _DJS),
    _c("invite dj", "Invite a DJ to an event", _DJS),
    _c("automatic dj booking", "Switch automatic DJ booking", _DJS),
    _c("list all djs", "List all DJs", _DJS),
    _c("dj add", "Add a DJ", _DJS),
    _c("dj edit", "Edit a DJ", _DJS),
    _b("button:dj-application-review", "Review DJ applications: accept, decline", _DJS),
    _b("button:dj-application-clear", "Clear a declined DJ application", _DJS),
    _c(
        "dj remove",
        "Remove a DJ",
        _DJS,
        sensitive=True,
        includes="also cancels the DJ's bookings",
    ),
)
_POSTER_RIGHTS = (
    _c("poster show", "Show the poster settings", _POSTERS),
    _c("poster enable", "Enable posters", _POSTERS),
    _c("poster disable", "Disable posters", _POSTERS),
    _c("poster channel", "Set the poster channel", _POSTERS, sensitive=True),
    _b("button:poster-review", "Review posters: accept, block, new background", _POSTERS),
)
_ANNOUNCEMENT_RIGHTS = (
    _c("announcements show", "Show the announcement settings", _ANNOUNCEMENTS),
    _c("announcements channel", "Set the announcement channel", _ANNOUNCEMENTS, sensitive=True),
    _c("announcements general", "Change the general announcement", _ANNOUNCEMENTS),
    _c("announcements start", "Start announcements", _ANNOUNCEMENTS),
    _c("announcements publish", "Publish an announcement", _ANNOUNCEMENTS, sensitive=True),
    _c("announcements poster", "Change the announcement poster", _ANNOUNCEMENTS),
    _c("announcements rule add", "Add an announcement rule", _ANNOUNCEMENTS),
    _c("announcements rule edit", "Edit an announcement rule", _ANNOUNCEMENTS),
    _c("announcements rule remove", "Remove an announcement rule", _ANNOUNCEMENTS),
)

GROUPS: tuple[tuple[str, tuple[Right, ...]], ...] = (
    (_SETUP, _SETUP_RIGHTS),
    (_SCHEDULE, _SCHEDULE_RIGHTS),
    (_EVENTS, _EVENT_RIGHTS),
    (_DJS, _DJ_RIGHTS),
    (_POSTERS, _POSTER_RIGHTS),
    (_ANNOUNCEMENTS, _ANNOUNCEMENT_RIGHTS),
)
RIGHTS: tuple[Right, ...] = tuple(r for _, rights in GROUPS for r in rights)
RIGHT_KEYS: frozenset[str] = frozenset(r.key for r in RIGHTS)

# Commands only owners may run; they are not rights and are not shown on the admin page.
OWNER_ONLY_COMMANDS: frozenset[str] = frozenset({"admins add", "admins remove", "admins list"})

# "module.Class" of every admin-gated view or modal -> the right it needs, checked with
# require_right at click or submit time. ApplyChangesView is the one exception to "one right":
# it also needs the right of the command that opened it (schedule default, schedule rule
# add/edit/remove); a view opened by the setup wizard needs only "setup", which includes
# applying.
BUTTON_RIGHTS: dict[str, str] = {
    "bot.ui.poster_review.PosterReviewView": "button:poster-review",
    "bot.ui.dj_apply.ApplicationReviewView": "button:dj-application-review",
    "bot.ui.dj_apply.ClearDeclineView": "button:dj-application-clear",
    "bot.ui.management_lineup.ManagementInfoView": "button:lineup-info",
    "bot.ui.log_reply.ReplyModal": "button:log-reply",
    "bot.ui.log_reply.LogReplyView": "button:log-reply",
    "bot.ui.setup_wizard.SetupWizardView": "setup",
    "bot.ui.setup_wizard.ValuesModal": "setup",
    "bot.ui.setup_rules.RuleModal": "setup",
    "bot.cogs.admin._ConfirmDelete": "dj remove",
    "bot.cogs.admin._ConfirmCancelEvent": "cancel event",
    "bot.ui.schedule_views.ApplyChangesView": "schedule apply",
}


def rights_version() -> str:
    """Hash of the ordered right keys; a form built from another list is stale."""
    return hashlib.sha256("\n".join(r.key for r in RIGHTS).encode()).hexdigest()[:16]


def resolve(
    *,
    is_owner: bool,
    is_admin: bool,
    custom: Mapping[str, bool] | None,
    defaults: Mapping[str, bool],
    key: str,
) -> bool:
    """Owner always; non-admin never; an admin with a custom set uses it, else the defaults.

    A key without a stored value is off for admins.
    """
    if is_owner:
        return True
    if not is_admin:
        return False
    source = custom if custom is not None else defaults
    return source.get(key, False)
