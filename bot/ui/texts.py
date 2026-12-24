"""Central catalog of user-facing strings and small formatters (no em dash allowed)."""
import datetime
import re
from collections.abc import Sequence

import disnake

from bot.notion.models import EventInfo
from bot.policy import BookingRules, rules_summary

_DATED_ID = re.compile(r"^\d{4}-\d{2}-\d{2}\s+(?P<name>.+)$")

# Shown for a schedule date that has no event yet.
PROJECTED_EVENT_NAME = "Rave Night"


def name_of_id(event_id: str) -> str:
    """The event ID without its leading date (`2026-11-14 Rave Night` becomes `Rave Night`)."""
    match = _DATED_ID.match(event_id)
    return match.group("name") if match else event_id


def event_name(event: EventInfo) -> str:
    """The name people see; admin lists show the event ID with its date."""
    return name_of_id(event.event_id)


def schedule_date_label(name: str, day: datetime.date) -> str:
    """`Rave Night \u00b7 05.12.2026`."""
    return f"{name} \u00b7 {day.strftime('%d.%m.%Y')}"


NAME_TOO_LONG = "The event name can be at most 60 characters long."
NAME_ONE_LINE = "The event name must be on one line."
NAME_TAKEN = "Another event on this day already has this name. Choose a different one."
# Schedule values and rules (genre <= 40, location <= 80 single line, note <= 300).
GENRE_TOO_LONG = "The genre can be at most 40 characters long."
LOCATION_TOO_LONG = "The location can be at most 80 characters long."
NOTE_TOO_LONG = "The note can be at most 300 characters long."
GENRE_ONE_LINE = "The genre must fit on one line."
LOCATION_ONE_LINE = "The location must fit on one line."
RULE_VALUE_EMPTY = "A rule needs a value."
RULE_EVERY_RANGE = "A rule repeats every 1 to 52 events."
RULE_ANCHOR_NOT_UPCOMING = "Pick the first event of the rule from the upcoming schedule."


def fmt_date(event: EventInfo) -> str:
    """`Saturday 14.11.2026`."""
    return event.date.strftime("%A %d.%m.%Y")


def ts(moment: datetime.datetime, style: str) -> str:
    """A Discord timestamp token; every reader sees it in their own time zone."""
    return f"<t:{int(moment.timestamp())}:{style}>"


def slot_time(event: EventInfo, slot_index: int) -> str:
    """Short time of the zero-based slot_index, in the reader's time zone."""
    return ts(event.slot_start(slot_index), "t")


def slot_when(event: EventInfo, slot_index: int) -> str:
    """Full date and time of the slot, in the reader's time zone."""
    return ts(event.slot_start(slot_index), "F")


def plain_time(event: EventInfo, slot_index: int) -> str:
    """Local HH:MM in the bot time zone, for places Discord does not render (web, Notion, logs)."""
    return event.slot_start(slot_index).strftime("%H:%M")


def slot_phrase(event: EventInfo, slot_index: int) -> str:
    """`slot 2 at <t:...:t>` for the zero-based slot_index."""
    return f"slot {slot_index + 1} at {slot_time(event, slot_index)}"


def _dj_slot(event: EventInfo, slot_index: int) -> str:
    """`slot 2, <t:...:F>`: full date and time in the DJ's zone (a slot after the DJ's
    midnight must not sit next to the bot-zone date)."""
    return f"slot {slot_index + 1}, {slot_when(event, slot_index)}"


def slot_button(slot_index: int) -> str:
    """Button label for a slot; never contains a time."""
    return f"Slot {slot_index + 1}"


def event_button(position: int) -> str:
    """Button label for the event at the zero-based position; never contains a date."""
    return f"Event {position + 1}"


EVENTS_FIELD = "Events"


def event_pick_line(position: int, event: EventInfo, current: bool) -> str:
    """`Event 2 \u00b7 Rave Night \u00b7 <t:..:D>`, bold for the displayed event."""
    day = ts(event.slot_start(0), "D")
    line = f"{event_button(position)} \u00b7 {escape_text(event_name(event))} \u00b7 {day}"
    return f"**{line}**" if current else line


NOTES_HEADING = "Notes"
_NAME_ICON = "\U0001f3f7"
_GENRE_ICON = "\U0001f3b5"
_LOCATION_ICON = "\U0001f4cd"


def event_meta(event: EventInfo) -> str | None:
    """`🎵 Techno · 📍 Club Vortex`, only the parts that are set; None when neither."""
    parts = []
    if event.genre:
        parts.append(f"{_GENRE_ICON} {escape_text(event.genre)}")
    if event.location:
        parts.append(f"{_LOCATION_ICON} {escape_text(event.location)}")
    return " \u00b7 ".join(parts) if parts else None


FLOW_STALE = "This menu is out of date. Open the menu again to start over."
FLOW_BUSY = "I'm already working on it. One moment, please."
FLOW_EXPIRED = "This menu has expired. Open the menu again to start over."


BTN_BOOK_POST = "Book a slot"


def flow_expired(content: str | None, in_channel: bool = False) -> str:
    """The text of an expired flow message: its old text plus the expiry note."""
    note = FLOW_EXPIRED_CHANNEL if in_channel else FLOW_EXPIRED
    return f"{content}\n\n{note}" if content else note


# Booking in the lineup channel (the DJ's DMs are closed): there is no menu to open
CHANNEL_BOOKING_INTRO = (
    "I can't send you a DM, so you can book here. Only you can see this."
)
_PRESS_AGAIN = f"Press **{BTN_BOOK_POST}** on the lineup post"
FLOW_STALE_CHANNEL = f"This menu is out of date. {_PRESS_AGAIN} to start over."
FLOW_EXPIRED_CHANNEL = f"This menu has expired. {_PRESS_AGAIN} to start over."
BOOKED_CHANNEL_NOTE = (
    "I can't send you a DM, so you will get no reminder. "
    "To cancel, contact a staff member."
)
EVENT_FULL_CHANNEL = "All slots of this event are now booked."
EVENT_WAS_CANCELED_CHANNEL = f"This event was canceled. {_PRESS_AGAIN} of another event."
SLOT_NO_LONGER_EXISTS_CHANNEL = (
    "This slot no longer exists: the event was deleted or has fewer slots now. Nothing "
    f"was booked. {_PRESS_AGAIN} to pick another slot."
)


def slot_limit_channel_text(limit: int) -> str:
    slots = "1 slot" if limit == 1 else f"{limit} slots"
    return (
        f"You can book at most {slots} per event, and you have reached that limit in "
        "this one. To cancel one, contact a staff member."
    )


GENERIC_ERROR = (
    "Something went wrong. Please try again in a moment. "
    "If it keeps happening, tell an organizer."
)
FLOW_OPEN = (
    "You already have a booking open. Finish it or press Never mind. "
    "It closes by itself after 15 minutes."
)
NO_PROFILE = (
    "You haven't set up your DJ profile yet. Ask an organizer to give you the DJ role again."
)
ONBOARD_BEFORE_BOOKING = (
    "You need a DJ profile before you can book a slot. Let's set it up now. "
    "When it is saved, press **Book a slot** again."
)
WELCOME = (
    "**Welcome to the DJ team**\n"
    "I'm RaveBot and I handle DJ bookings on this server.\n\n"
    "Join the **Active DJ Booking Group** and I will contact you automatically "
    "when a slot is open. If you don't join, you can still book and cancel slots "
    "yourself at any time."
)
BTN_JOIN_POOL = "Yes, I want to be booked"
BTN_NOT_NOW = "Not now"
BTN_SKIP = "Skip"
BTN_CANCEL_SETUP = "Cancel"
BTN_USE_AS_IS = "Use it as it is"
BTN_LOOKS_GOOD = "Looks good"
BTN_START_OVER = "Start over"
BTN_REMOVE = "Remove"
BTN_MY_PROFILE = "My DJ profile"
BTN_CHANGE_NAME = "Change DJ name"
BTN_CHANGE_VRCHAT = "Change VRChat name"
BTN_CHANGE_LOGO = "Change logo"
BTN_CHANGE_LINK = "Change stream link"
BTN_CHANGE_ALT_LINK = "Change backup link"
ONBOARD_DECLINED = "No problem. Write me any message to open the menu and join later."
ONBOARD_DONE = (
    "**You're in the Active DJ Booking Group**\n"
    "I will message you when a slot opens. You can book any time from the menu, "
    "and change your profile under **My DJ profile**."
)
ONBOARD_CANCELLED = "Setup cancelled. Write me any message to open the menu."
STALE_BUTTON = (
    "This message is out of date. Use the latest message from me, or press Cancel there."
)

Q_NAME = (
    "**Step 1 of 5: DJ name**\n"
    "Which DJ name should be shown on posters and in the lineup? "
    "Just write it as a message."
)
Q_VRCHAT = "**Step 2 of 5: VRChat name**\nWhat is your VRChat username?"
Q_LOGO = (
    "**Step 3 of 5: Logo**\n"
    "Send me one image (PNG or JPEG, up to 5 MB). It will be used to advertise you."
)
Q_LINK = (
    "**Step 4 of 5: Stream link**\n"
    "Where do you stream? Send the link (Twitch, YouTube or stream.vrcdn)."
)
Q_ALT_LINK = (
    "**Step 5 of 5: Backup stream link**\n"
    "Do you have a second link in case the first one fails?"
)
NAME_EMPTY = "Please send a name."
NAME_TOO_LONG = "That is too long. Please send a name with at most 80 characters."
LOGO_MANY = "Please send just one image, the one you want used to advertise you."
LOGO_NEEDS_FILE = "Please send the image as a file, not as a link."
LOGO_BAD = "That file isn't a usable image. Please send a PNG or JPEG under 5 MB."
VRCHAT_EMPTY_OPTIONAL = "Please send a name, or press Skip."
LINK_EMPTY = "Please send a link."
LINK_TOO_LONG = "That link is too long. Please send a shorter link."
_LINK_ECHO_MAX = 200
LINK_EMPTY_OPTIONAL = "Please send a link, or press Skip."
ALREADY_DJ = "You already have a DJ profile. Open it from the menu under My DJ profile."
EDIT_CANCELLED = "Nothing changed."
SUMMARY_TITLE = "**Your DJ profile**"
OVERVIEW_TITLE = "**My DJ profile**"
EDIT_LOGO_PROMPT = "Send me the new logo as one image (PNG or JPEG, up to 5 MB)."
FIELD_LABELS = {
    "name": "Name",
    "vrchat": "VRChat name",
    "logo": "Logo",
    "link": "Stream link",
    "alt_link": "Backup link",
}
_EDIT_SOURCES = {
    "name": Q_NAME,
    "vrchat": Q_VRCHAT,
    "link": Q_LINK,
    "alt_link": Q_ALT_LINK,
}


def name_taken(name: str) -> str:
    return f'There is already a DJ called "{name}". Please send a different name.'


def link_check_failed(link: str) -> str:
    if len(link) > _LINK_ECHO_MAX:
        link = link[:_LINK_ECHO_MAX] + "..."
    return (
        f"That link doesn't look like a Twitch, YouTube or stream.vrcdn link: {link}\n"
        "Send a corrected link, or keep it if it is right."
    )


def edit_saved(field_label: str) -> str:
    return f"{field_label} updated."


def edit_prompt(field: str) -> str:
    """Question for editing one field: the Q_* text without its step prefix."""
    if field == "logo":
        return EDIT_LOGO_PROMPT
    return "**" + _EDIT_SOURCES[field].split(": ", 1)[1]


def profile_text(
    *,
    dj_name: str,
    vrchat_name: str | None,
    logo: str | None,
    logo_attached: bool,
    stream_link: str | None,
    alt_link: str | None,
    show_group: bool | None = None,
) -> str:
    if logo_attached:
        logo_line = "shown below"
    else:
        logo_line = logo or "none"
    lines = [
        f"DJ name: {dj_name}",
        f"VRChat name: {vrchat_name or 'none'}",
        f"Logo: {logo_line}",
        f"Stream link: {stream_link or 'none'}",
        f"Backup link: {alt_link or 'none'}",
    ]
    if show_group is not None:
        lines.append(f"Active DJ Booking Group: {'yes' if show_group else 'no'}")
    return "\n".join(lines)


def invite_opener(name: str) -> str:
    return f"Hi! There are open slots at **{escape_text(name)}**. Want one?"


BTN_PICK_SLOT = "Pick a Slot"
BTN_NOT_THIS_TIME = "Not this time"
INVITE_DECLINED = "No problem. I'll ask again when another slot opens."
# /invite dj (replies to the organizer and the log entry of the DJ's answer)
INVITE_NO_EVENT = "I do not know an upcoming event with that name."
LOG_INVITE_TITLE = "Invite answered"


def invite_sent(dj: str, event: str) -> str:
    return (
        f"Invite for **{escape_text(event)}** sent to {escape_text(dj)}. "
        "Their answer is posted in the log channel."
    )


def invite_not_delivered(dj: str) -> str:
    return (
        f"I could not send {escape_text(dj)} a DM, their DMs may be closed. "
        "Please ask them yourself."
    )


def invite_not_a_dj(name: str) -> str:
    return f"{escape_text(name)} is not in the DJ list. Add them with `/dj add` first."


def invite_event_full(event: str) -> str:
    return f"**{escape_text(event)}** has no open slot."


def invite_already_playing(dj: str, event: str) -> str:
    return f"{escape_text(dj)} already plays at **{escape_text(event)}**."


def invite_at_limit(dj: str) -> str:
    return f"{escape_text(dj)} is at the slot limit for this event."


def invite_already_asked(dj: str, event: str) -> str:
    return (
        f"{escape_text(dj)} was already asked about **{escape_text(event)}**, "
        "so I sent nothing."
    )


def log_invite_answer(dj: str, event: str, invited_by: str, answer: str) -> str:
    outcome = "did not answer" if answer == "no answer" else answer
    return (
        f"{escape_text(dj)} {outcome} the invite for **{escape_text(event)}** "
        f"sent by {escape_text(invited_by)}."
    )


INVITE_FILLED = "Those slots were just taken. Nothing is open right now."
PICK_SLOT = "Which slot do you want?"
PICK_SLOT_TRUNCATED = "Showing the first 24 open slots."
BTN_NEVER_MIND = "Never mind"


PICK_EVENT = "Which event do you want to play?"


CONFIRM_TITLE = "Confirm your booking"
BTN_CONFIRM = "Confirm"
BTN_BACK = "Back"
BOOKING_ABORTED = "No problem. Nothing was booked."
BOOKED_TITLE = "You're booked"


def booking_body(event: EventInfo, slot_index: int) -> str:
    return f"{event_name(event)}\nSlot {slot_index + 1}, {slot_when(event, slot_index)}"


BOOKED_REMINDER_NOTE = "I'll remind you the day before."
SLOT_TAKEN = "That slot was just taken by someone else. These slots are still open:"
EVENT_FULL = "All slots of this event are now booked. I'll message you if one opens up."
ALL_BOOKED = "All slots are booked. I'll message you if one opens up."
NO_EVENTS = "There are no upcoming events yet."
CANCEL_WHICH = "Which booking do you want to cancel?"


def booking_button(number: int) -> str:
    """Button label of the cancel list; never contains a time."""
    return f"Booking {number}"


def cancel_list_line(number: int, event: EventInfo, slot_index: int) -> str:
    return (
        f"{booking_button(number)} \u00b7 {escape_text(event_name(event))} \u00b7 "
        f"Slot {slot_index + 1} \u00b7 {slot_when(event, slot_index)}"
    )


def cancel_more(total: int) -> str:
    return (
        f"You have {total} bookings; your next 4 are shown. "
        "Cancel one of them to see the others, or ask an organizer."
    )


def cancel_confirm(event: EventInfo, slot_index: int) -> str:
    return (
        f"Cancel slot {slot_index + 1} ({slot_when(event, slot_index)}) at {event_name(event)}?"
    )


BTN_CANCEL_YES = "Yes, cancel"
BTN_CANCEL_KEEP = "Keep booking"
CANCELLED = "Your booking is cancelled. The slot is open again."
CANCEL_KEPT = "Nothing changed. You're still booked."
NO_BOOKINGS = "You have no upcoming bookings."
MENU = "I work with buttons. What do you want to do?"
CONFIG_SHOW_HINT = "To change a setting, run /setup again."
SETUP_NOT_FINISHED = "The setup is not finished yet. Run /setup to finish it."
BTN_BOOK = "Book a slot"
BTN_CANCEL = "Cancel a slot"
BTN_LINEUP = "Show lineup"
BTN_INVITES_ON = "Contact me for Booking"
BTN_INVITES_OFF = "Don't automatically ask for booking"
# Group button of the "My DJ profile" overview.
BTN_LEAVE_GROUP = "Leave the booking group"
BTN_JOIN_GROUP = "Join the Active DJ Booking Group"
INVITES_ON_DONE = "You're in the Active DJ Booking Group. I'll contact you when a slot opens."
INVITES_OFF_DONE = (
    "You left the Active DJ Booking Group. I won't ask you for bookings "
    "automatically anymore. You can still book any time."
)


def reminder(event: EventInfo, slot_index: int) -> str:
    return (
        "**You're on tomorrow!** \U0001f3a7\n"
        f"{event_name(event)}\n"
        f"Slot {slot_index + 1}, {slot_when(event, slot_index)}\n"
        "Check your gear and your stream link. Have a great set!"
    )


def dm_booked(event: EventInfo, slot_index: int) -> str:
    return f"An organizer booked you: {event_name(event)}, {_dj_slot(event, slot_index)}."


def dm_cancelled(event: EventInfo, slot_index: int) -> str:
    return (
        f"An organizer cancelled your booking: "
        f"{event_name(event)}, {_dj_slot(event, slot_index)}."
    )


def dm_added(event: EventInfo, slot_index: int) -> str:
    return (
        f"You are in the lineup: {event_name(event)}, "
        f"{_dj_slot(event, slot_index)} (added by an organizer)."
    )


def dm_removed(event: EventInfo, slot_index: int) -> str:
    return (
        f"You were removed from {event_name(event)}, "
        f"{_dj_slot(event, slot_index)} (by an organizer)."
    )


POST_DM_SENT = "I sent you a DM."
POST_DM_BLOCKED = (
    "I can't send you a DM. Please allow DMs from server members "
    "(Discord Settings, Privacy & Safety) and press the button again."
)
NO_LINEUP = "There is no upcoming event yet."
NO_OPEN_LINEUP = "All upcoming events are fully booked. Choose an event to post it."


# --- Log channel entries (names passed in are already escaped by the caller) ---

LOG_BOOKED_TITLE = "Booked"
LOG_CANCELLED_TITLE = "Cancelled"
LOG_ORGANIZER_TITLE = "Changed by an organizer"
LOG_NOTION_TITLE = "Changed in Notion"
LOG_NOTION_APPLIED_TITLE = "Applied from Notion"
LOG_FULLY_BOOKED_TITLE = "Event fully booked"
LOG_NEW_DJ_TITLE = "New DJ"
LOG_ADMIN_ADDED_TITLE = "Admin added"
LOG_ADMIN_REMOVED_TITLE = "Admin removed"
LOG_DJ_LIST_TITLE = "DJ list changed"
LOG_ADMIN_RIGHTS_TITLE = "Admin rights changed"
LOG_DEFAULT_RIGHTS_TITLE = "Default admin rights changed"
LOG_NEW_RIGHTS_TITLE = "New admin commands are off"
LOG_NEW_RIGHTS_TODO = (
    "Switch them on in the default rights on the admin page (Admins), or for single admins "
    "with Edit, if admins should use them."
)
LOG_RIGHTS_RESET_TITLE = "Admin rights reset by the restore"
LOG_RIGHTS_RESET_TEXT = (
    "The restored backup was made with an older version of the bot, so the admin rights "
    "were reset to all on: every admin can use every admin command again and the custom "
    "rights of single admins were removed."
)
LOG_RIGHTS_RESET_TODO = "Review the admin rights on the admin page (Admins)."
LOG_TODO_FIELD = "What to do"
LOG_NO_MANUAL_ACTION = "No manual action required."
LOG_FAILED_TITLE = "Something failed"
LOG_NOTION_MISSING_TITLE = "Notion databases not found"
LOG_NOTION_MISSING_TODO = (
    "If the integration lost access, share the Notion page with it again and restart the "
    "bot. If the databases were deleted on purpose, open the admin page and press "
    "Create new databases."
)
LOG_NEW_DATABASES_TITLE = "New Notion databases created"
MAINTENANCE = "The bot is restoring its data. Please try again in a few minutes."
UPGRADE_WAITS_FOR_NOTION = (
    "The Notion databases could not be read, so the one-time import from Notion has not "
    "run. Booking and edits are paused until it is done. Share the Notion page with the "
    "integration again and retry the import, or create new databases."
)
LOG_UPGRADE_DONE_TITLE = "Data imported from Notion"
LOG_UPGRADE_FAILED_TITLE = "Import from Notion failed"
LOG_UPGRADE_FAILED_TODO = (
    "Fix these rows in Notion, then restart the bot. The import runs again on the next "
    "start. Until then booking and edits stay paused."
)
NOTION_RETRY_TODO = "Check the Slots rows in Notion. The next sync retries."
DJ_CHANNEL_TODO = "Run /setup again to set the DJ channel."


def dm_failed_todo(name: str) -> str:
    """Todo line for every blocked-DM entry; the name is escaped."""
    return (
        f"Tell {escape_text(name)} yourself. They need to allow DMs from server members "
        "(Discord Settings, Privacy & Safety)."
    )


def escape_text(text: str) -> str:
    """Literal rendering of foreign text: markdown, mentions and <...> tokens neutralised."""
    escaped = disnake.utils.escape_mentions(disnake.utils.escape_markdown(text))
    return escaped.replace("<", "<\u200b")


def _ev(event: EventInfo) -> str:
    return f"**{escape_text(event.event_id)}**"


def log_booked_text(dj: str, event: EventInfo, slot_index: int, via: str) -> str:
    where = {"DM": "via DM", "channel": "via lineup channel"}.get(via, "added in Notion")
    return f"{dj} booked {_ev(event)}, {slot_phrase(event, slot_index)} ({where})"


def log_cancelled_text(dj: str, event: EventInfo, slot_index: int) -> str:
    return f"{dj} cancelled {_ev(event)}, {slot_phrase(event, slot_index)} (via DM)"


def log_organizer_text(
    organizer: str, action: str, dj: str, event: EventInfo, slot_index: int
) -> str:
    when = slot_phrase(event, slot_index)
    if action == "booked":
        return f"{organizer} booked {dj} into {_ev(event)}, {when}"
    return f"{organizer} removed {dj} from {_ev(event)}, {when}"


def log_notion_text(dj: str, event: EventInfo, slot_index: int) -> str:
    return f"{dj} was removed from {_ev(event)}, {slot_phrase(event, slot_index)}"


def log_fully_booked_text(event: EventInfo) -> str:
    return f"{_ev(event)}: all {event.slot_count} slots are booked."


def log_new_dj_text(name: str, vrchat_name: str | None) -> str:
    if vrchat_name:
        return f"{name} (VRChat: {vrchat_name}) joined the DJ pool."
    return f"{name} joined the DJ pool."


def log_admin_added_text(name: str, user_id: int, actor: str | None = None) -> str:
    by = f" by {actor}" if actor else ""
    return f"{name} (ID {user_id}) was added as an admin{by}."


def log_admin_removed_text(name: str, user_id: int, actor: str | None = None) -> str:
    by = f" by {actor}" if actor else ""
    return f"{name} (ID {user_id}) was removed as an admin{by}."


def log_admin_rights_text(
    name: str, user_id: int, on: int, total: int, actor: str | None = None
) -> str:
    by = f" by {actor}" if actor else ""
    return (
        f"{name} (ID {user_id}) now has custom rights{by}: {on} of {total} admin commands on."
    )


def log_admin_rights_reset_text(name: str, user_id: int, actor: str | None = None) -> str:
    by = f" by {actor}" if actor else ""
    return f"{name} (ID {user_id}) was set back to the default rights{by}."


def log_default_rights_text(on: int, total: int, actor: str | None = None) -> str:
    by = f" by {actor}" if actor else ""
    return (
        f"The default rights were changed{by}: {on} of {total} admin commands on. Admins "
        "without custom rights follow them at once."
    )


def log_new_rights_text(labels: list[str]) -> str:
    """Rights without a stored default (a newer version added them): off for admins."""
    return "New commands are off for admins until switched on: " + ", ".join(labels) + "."


def log_dj_list_text(admin: str, action: str, dj_name: str) -> str:
    return f"{admin} {action} the DJ {dj_name}."


def log_notion_applied_text(lines: list[str]) -> str:
    """Hand edits from Notion the bot applied: up to 10 lines, then "and N more"."""
    text = "\n".join(lines[:10])
    if len(lines) > 10:
        text += f"\nand {len(lines) - 10} more"
    return text[:3500]


# --- Notion sync cycle (summaries are plain text; the sync cycle escapes before posting) ---

LOG_SYNC_CONFLICT_TITLE = "Changed in the bot and in Notion"
LOG_SYNC_WARNING_TITLE = "Notion edit not applied"
LOG_SYNC_EXPIRED_TITLE = "Postgres kept after 24 h"
LOG_SYNC_READ_FAILED_TITLE = "Notion could not be read"
SYNC_CONFLICT_TODO = (
    "Keep the bot's version or Notion's: choose on the admin page. Until then this record "
    "is not synced. Without a decision the bot's version wins after 24 h."
)
SYNC_RESYNC_TODO = (
    "Fix it in Notion (the next poll tries again), or choose resync on the admin page to "
    "write the bot's version to Notion."
)
SYNC_DELETED_TODO = (
    "To bring the Notion page back, choose resync on the admin page. To remove the record "
    "for good, remove it in the bot."
)
SYNC_DUPLICATE_TODO = "Delete the extra page in Notion."
SYNC_MASS_TODO = (
    "Check that the integration still has access to the Notion page, then choose resync "
    "on the admin page to write everything to Notion again."
)
SYNC_READ_FAILED_TODO = (
    "Check that Notion is reachable and the integration still has access. The next poll "
    "tries again."
)
SYNC_ISSUE_NOT_OPEN = "This conflict or warning is no longer open."
SYNC_WRONG_CHOICE = "This choice does not fit this entry."
SYNC_KEPT_POSTGRES = "The bot's version is kept and written to Notion."
SYNC_KEPT_NOTION = "Notion's version is applied."
SYNC_RESYNCED = "The bot's version is written to Notion again."

IMPORT_UNREADABLE = "The file could not be read as a backup. Nothing was changed."
IMPORT_NOT_A_BACKUP = "This file is not a bot backup. Nothing was changed."
IMPORT_IS_DJ_FILE = (
    "This is a DJ export, not a database backup. Use Import DJs on the Data and backup "
    "page. Nothing was changed."
)
IMPORT_TOO_LARGE = (
    "This file unpacks to more than the bot reads from a backup. Nothing was changed."
)
IMPORT_BAD_VERSION = "This backup file has an unsupported version ({version}). Nothing was changed."
IMPORT_REVISION_MISMATCH = (
    "This backup was made with database revision {file_revision}, but the bot runs "
    "revision {running_revision}. Nothing was changed."
)
IMPORT_DONE_MIGRATED = (
    "The backup was restored. It was made with an older version of the bot; its data was "
    "migrated to the current version."
)
IMPORT_MIGRATE_FAILED = (
    "The backup was made with an older version and could not be migrated. The data from "
    "before the import was restored. Nothing was changed."
)
IMPORT_MIGRATE_STUCK = (
    "The backup was loaded, but migrating it to the current version failed. The bot stays "
    "paused. The safety backup is in the backup folder; restart the bot to retry the migration."
)
IMPORT_SCHEMA_MISMATCH = (
    "This backup does not match the database tables ({detail}). Nothing was changed."
)
IMPORT_SAFETY_FAILED = "The safety backup could not be written, so the import was not started."
IMPORT_DB_ERROR = "The import failed in the database and was rolled back. Nothing was changed."
IMPORT_DONE = "The backup was restored."

DJ_FILE_UNREADABLE = "The file could not be read as a DJ export. Nothing was changed."
DJ_FILE_IS_BACKUP = (
    "This is a database backup, not a DJ export. Use Restore a backup on the Data and "
    "backup page."
)
DJ_FILE_NOT_DJ_EXPORT = "This file is not a DJ export. Nothing was changed."
DJ_FILE_BAD_VERSION = (
    "This DJ export has an unsupported version ({version}). Nothing was changed."
)
DJ_FILE_TOO_MANY = (
    "This file has more DJs than the bot imports at once (at most {max_djs}). "
    "Nothing was changed."
)
DJ_FILE_LOGOS_TOO_LARGE = "The logos in this file are too large together."
DJ_FILE_TOO_LARGE = (
    "This file is larger than the bot reads from a DJ export. Nothing was changed."
)
DJ_IMPORT_EXPIRED = (
    "This import preview has expired or was already used. Upload the file again. "
    "Nothing was changed."
)
DJ_IMPORT_SAFETY_FAILED = (
    "The safety backup could not be written, so the DJ import was not started. "
    "Nothing was changed."
)
DJ_IMPORT_NOTHING = (
    "There was nothing to import: no new DJs and no collision set to Use new. "
    "Nothing was changed."
)
DJ_IMPORT_FAILED = "The DJ import failed before any DJ was written. Nothing was changed."
DJ_IMPORT_DJ_FAILED = "The database could not be updated for this DJ."
LOG_DJ_IMPORT_TITLE = "DJs imported"


def _dj_import_counts(added: int, overwritten: int, skipped: int, failed: int, changed: int) -> str:
    text = f"{added} added, {overwritten} overwritten, {skipped} skipped"
    if failed:
        text += f", {failed} failed"
    if changed:
        text += f", {changed} changed since the preview"
    return text


DJ_IMPORT_DONE = "The DJ import is done: {counts}."


def dj_import_done(added: int, overwritten: int, skipped: int, failed: int, changed: int) -> str:
    """The result message of a DJ import (DJ_IMPORT_DONE with the counts)."""
    counts = _dj_import_counts(added, overwritten, skipped, failed, changed)
    return DJ_IMPORT_DONE.format(counts=counts)


def log_dj_import_text(
    admin: str, added: int, overwritten: int, skipped: int, failed: int, changed: int
) -> str:
    """The one admin log note of a DJ import (admin already escaped)."""
    counts = _dj_import_counts(added, overwritten, skipped, failed, changed)
    return f"{admin} imported DJs from a file: {counts}."


IMPORT_RIGHTS_RESET = (
    "The admin rights were reset to all on by the restore. Review them on the Admins page."
)
IMPORT_DONE_RESYNC_FAILED = (
    "The backup was restored, but writing the data to Notion again failed. "
    "The next poll tries again."
)

REBUILD_NO_NOTION = "Notion is not set up, so there is nothing to rebuild from."
OPERATION_BUSY = "An import or rebuild is already running. Try again when it is done."
REBUILD_SAFETY_FAILED = (
    "The safety backup could not be written, so the rebuild was not started."
)
REBUILD_FAILED = (
    "The rebuild from Notion failed and was rolled back. Nothing was changed. "
    "The admin log lists the reasons."
)
LOG_REBUILD_DONE_TITLE = "Database rebuilt from Notion"
LOG_REBUILD_AUTO_TITLE = "Database was empty: rebuilt from Notion"
LOG_REBUILD_AUTO_TODO = (
    "Check the data path of the PostgreSQL container and POSTGRES_URL. "
    "If you have a backup from before, restore it on the admin page."
)
REBUILD_TRIGGER_START = "at bot start"
REBUILD_TRIGGER_RETRY = 'after "Retry the import from Notion"'
REBUILD_TRIGGER_CREATE = 'after "Create new databases"'
REBUILD_DB_NEW = (
    "it had no tables before this start, so this is a new or different database."
)
REBUILD_DB_EMPTIED = (
    "the tables already existed, but held no events and no DJs (also the case after an "
    "earlier start whose rebuild did not finish)."
)
REBUILD_DB_UNKNOWN = "it could not be checked before this start."
LOG_REBUILD_FAILED_TITLE = "Rebuild from Notion failed"
LOG_REBUILD_FAILED_TODO = (
    "Fix these rows in Notion, then start the rebuild again. The database was not changed."
)


def rebuild_done_message(events: int, slots: int, djs: int, logo_failures: int) -> str:
    text = f"The database was rebuilt from Notion: {events} events, {slots} slots and {djs} DJs."
    if logo_failures:
        text += f" {logo_failures} logos could not be downloaded; the admin log lists them."
    return text


def _rebuild_left_out(notes: list[str], logo_failures: list[str]) -> str:
    text = ""
    for label, items in (("Skipped or changed", notes), ("Logos not restored", logo_failures)):
        if items:
            more = f" (and {len(items) - 10} more)" if len(items) > 10 else ""
            text += f"\n**{label}:** {'; '.join(items[:10])}{more}."
    return text


def _booked(booked: int | None) -> str:
    return "" if booked is None else f", {booked} booked"


def log_rebuild_why_text(trigger: str, database_was_new: bool | None) -> str:
    """The first lines of an automatic rebuild entry: what started it and why."""
    state = {True: REBUILD_DB_NEW, False: REBUILD_DB_EMPTIED, None: REBUILD_DB_UNKNOWN}
    return (
        f"**Trigger:** automatic, {trigger}\n"
        "**Reason:** PostgreSQL had no events and no DJs, but Notion holds events.\n"
        f"**Database state:** {state[database_was_new]}\n"
    )


def log_rebuild_auto_text(
    trigger: str,
    database_was_new: bool | None,
    events: int,
    slots: int,
    djs: int,
    booked: int | None,
    logos: int,
    bot_rows: int,
    notes: list[str],
    logo_failures: list[str],
) -> str:
    note = "" if booked is None else f" ({booked} booked)"
    text = (
        log_rebuild_why_text(trigger, database_was_new)
        + f"**Restored:** {events} events, {slots} slots{note}, {djs} DJs, "
        f"{logos} logos, {bot_rows} bot data rows (settings, rules, reminders)\n"
        "**Not restored (not stored in Notion):** added admins, admin rights, admin history, "
        "DJ applications, posters and poster settings, announcement rules"
    )
    return (text + _rebuild_left_out(notes, logo_failures))[:3500]


def log_rebuild_done_text(
    events: int,
    slots: int,
    djs: int,
    booked: int | None,
    replaced: tuple[int, int] | None,
    safety_file: str,
    notes: list[str],
    logo_failures: list[str],
) -> str:
    old = "the database content" if replaced is None else (
        f"{replaced[0]} events and {replaced[1]} DJs"
    )
    text = (
        "**Trigger:** admin page button\n"
        f"**Replaced:** {old} with {events} events and {djs} DJs from Notion "
        f"({slots} slots{_booked(booked)})\n"
        "**Discarded:** changes waiting for Notion and open conflicts\n"
        "**Not touched:** added admins, admin rights, admin history\n"
        f"**Safety backup:** `{safety_file}`"
    )
    return (text + _rebuild_left_out(notes, logo_failures))[:3500]


def log_rebuild_failed_text(problems: list[str]) -> str:
    shown = "; ".join(problems[:10])
    more = f" (and {len(problems) - 10} more)" if len(problems) > 10 else ""
    return (
        "Nothing was rebuilt from Notion; the database keeps its data. "
        f"Problems: {shown}{more}."
    )[:3500]


def sync_conflict_summary(label: str) -> str:
    return f"{label} was changed in the bot and in Notion."


def sync_conflict_text(summary: str, diffs: list[str]) -> str:
    return "\n".join([summary, *diffs])[:3500]


def sync_diff_line(field: str, bot_value: str, notion_value: str) -> str:
    return f"{field}: bot {bot_value}, Notion {notion_value}"


SYNC_AFTER_RESTORE_TODO = (
    "Nothing was applied. If you want it, restore the page from the Notion trash: the "
    "next poll takes it in as a hand edit."
)


def sync_after_restore_summary(label: str) -> str:
    return (
        f"{label} was made in Notion after the restored backup, so it was moved to the "
        "Notion trash."
    )


SYNC_SLOT_OVERWRITTEN_TODO = (
    "Nothing to do if the bot is right. To give the slot to the other DJ, change the "
    "booking in the bot or edit the slot page again in Notion."
)


def sync_slot_overwritten_summary(label: str, notion_dj: str, bot_dj: str) -> str:
    return (
        f"A slot page made in Notion for {label} named DJ {notion_dj}, but the bot has "
        f"DJ {bot_dj} booked there. The bot's booking was kept and the page overwritten."
    )


def sync_deleted_summary(label: str) -> str:
    return f"The Notion page of {label} was deleted. The bot keeps its record."


def sync_key_changed_summary(label: str, field: str) -> str:
    return f"The {field} of {label} was changed in Notion. The bot keeps its record."


def sync_duplicate_summary(label: str) -> str:
    return f"A Notion page for {label} repeats a record the bot already has. It was not applied."


def sync_mass_summary(what: str) -> str:
    return f"Many {what} are missing in Notion. The bot changed nothing."


def sync_unreadable_summary(label: str) -> str:
    return (
        f"The Notion page of {label} has an empty required field or points to a page the "
        "bot does not know. The bot ignores the page until it is fixed."
    )


def sync_rejected_summary(label: str, reasons: list[str], *, new: bool) -> str:
    what = f"A new {label} in Notion" if new else f"A Notion edit of {label}"
    return f"{what} was not applied: {' '.join(reasons)}"


def sync_expired_text(summary: str) -> str:
    return (
        f"{summary} Nobody chose a version within 24 h, so the bot's version is written "
        "to Notion again."
    )


def sync_read_failed_text(error: str) -> str:
    return f"The Notion poll could not read the databases ({error}). Nothing was changed."


def sync_notion_rejected(reasons: list[str]) -> str:
    return f"Notion's version cannot be applied: {' '.join(reasons)} The conflict stays open."


def log_upgrade_done_text(events: int, slots: int, djs: int, notes: list[str]) -> str:
    text = (
        "The bot now keeps events, slots and DJs in its own database; Notion is a backup. "
        f"Imported {events} events, {slots} slots and {djs} DJs."
    )
    if notes:
        shown = "; ".join(notes[:10])
        more = f" (and {len(notes) - 10} more)" if len(notes) > 10 else ""
        text += f" Skipped or changed: {shown}{more}."
    return text[:3500]


def log_upgrade_failed_text(problems: list[str]) -> str:
    shown = "; ".join(problems[:10])
    more = f" (and {len(problems) - 10} more)" if len(problems) > 10 else ""
    return (
        "Nothing was imported from Notion, so booking and edits are paused. "
        f"Problems: {shown}{more}."
    )[:3500]


def log_notion_missing_text(detail: str, *, paused: bool = False) -> str:
    """Paused only while the one-time import from Notion has not run (C2)."""
    effect = (
        "The one-time import from Notion has not run, so booking and edits are paused."
        if paused
        else "Booking and the lineup keep working; changes reach Notion again once the "
        "databases are back."
    )
    return f"The bot cannot find its Notion databases. {effect} Details: {detail[:500]}"


def log_message_title(display_name: str, dj_name: str | None) -> str:
    if dj_name and dj_name != display_name:
        return f"Message from {display_name} (DJ {dj_name})"
    return f"Message from {display_name}"


def log_message_text(text: str, attachment_names: list[str]) -> str:
    lines = [text] if text else []
    lines.extend(f"(attachment: {name})" for name in attachment_names)
    return "\n".join(lines)

LOG_REPLY_ORGANIZERS_ONLY = "Only organizers can reply."
LOG_REPLY_NO_USER = "I cannot find the user for this message."
LOG_REPLY_SENT = "Sent."
LOG_REPLY_FAILED = (
    "I could not send the message. The user may have DMs from server members turned off."
)


# --- Setup wizard ---
SETUP_ONLY_ORGANIZERS = "Only organizers can change the setup."
SETUP_ALREADY_ACTIVE = (
    "The bot is already active. You can go through the steps again to change settings: "
    "nothing changes until you press Save."
)
SETUP_ALREADY_OPEN = "The setup is already open here: {url}"
SETUP_ALREADY_DONE = "This setup was already finished."
SETUP_OUTDATED = "This setup message is outdated. Run /setup to open the current one."
SETUP_NOT_A_RERUN = "This is the first setup. Use Activate on the last step."
SETUP_CHANGE_BUTTON = "Change settings"
SETUP_ERROR = "Something went wrong during the setup. Press the button again."
ADMIN_SERVER_ONLY = "Use this command on the server."
SETUP_NO_PERMISSION = "You don't have permission to use this command."
# An admin whose right for the command (or button) is switched off on the admin page
RIGHT_DENIED = "You don't have permission to use this command. Ask an owner to switch it on."
SETUP_SAVED = "Settings saved. To change a setting later, run /setup again."
SETUP_MISSING_VALUES = "Some steps are not finished yet. Go back and choose a channel."
SETUP_CHECK_OK = "✓ "
SETUP_CHECK_FAIL = "✗ "


def setup_welcome(total: int, checks: list[tuple[bool, str]], rerun: bool = False) -> str:
    intro = (
        f"I will guide you through {total} short steps. The bot stays active: "
        "nothing changes until you press **Save** at the end."
        if rerun
        else f"I will guide you through {total} short steps. Until you press **Activate** "
        "at the end, I stay idle: no posts, no invites, no events."
    )
    lines = [
        f"**Step 1 of {total}: Welcome and checks**",
        "**RaveBot setup**",
        intro,
        "",
    ]
    lines += [f"{SETUP_CHECK_OK if ok else SETUP_CHECK_FAIL}{text}" for ok, text in checks]
    return "\n".join(lines)


def setup_channel_step(
    number: int, total: int, title: str, question: str, chosen: str | None, check: str | None
) -> str:
    lines = [f"**Step {number} of {total}: {title}**", question, ""]
    if chosen is None:
        lines.append("No channel selected yet.")
    else:
        lines.append(f"Selected: {chosen}")
    if check:
        lines.append(check)
    return "\n".join(lines)


SETUP_DJ_CHANNEL_QUESTION = 'Where should I post the Lineup Update and the "Book a slot" button?'
SETUP_LOG_CHANNEL_QUESTION = (
    "Where should I post bookings, new DJs, problems and messages from DJs? "
    "Only organizers should see this channel."
)
SETUP_MGMT_CHANNEL_QUESTION = (
    "Optional: where should I post the lineup of each fully booked event for the DJ "
    "management? Pick a channel only staff can see. Leaving it empty (skip or Clear) "
    "turns this feature off."
)
SETUP_ANNOUNCEMENT_CHANNEL_QUESTION = (
    "Optional: where should I post event announcements (general reminders and event start "
    "messages)? Leaving it empty (skip or Clear) turns the announcements off. "
    "The two kinds are switched on or off with /announcements."
)


def announcement_summary_lines(channel: object, general: bool, start: bool) -> list[str]:
    """The channel and the two read-only switches, as in the wizard summary and /config show."""
    return [
        f"Announcement channel: {f'<#{channel}>' if channel else 'not set'}",
        f"General announcements: {'on' if general else 'off'}",
        f"Event start announcements: {'on' if start else 'off'}",
    ]


def setup_mgmt_all_label(count: int) -> str:
    return f"Post all existing ({count})"


def setup_mgmt_backfill(count: int, choice: str | None) -> str:
    """The backfill question of the DJ Management channel step."""
    noun = "event is" if count == 1 else "events are"
    lines = [
        "",
        f"{count} upcoming {noun} already fully booked without a lineup message. "
        "Post a message for each of them now, or only for events that become fully "
        "booked from now on?",
    ]
    if choice == "all":
        lines.append(f"{SETUP_CHECK_OK}Chosen: post all existing")
    elif choice == "new":
        lines.append(f"{SETUP_CHECK_OK}Chosen: only new")
    else:
        lines.append("Pick one to continue.")
    return "\n".join(lines)


def setup_channel_ok(channel_name: str) -> str:
    return f"{SETUP_CHECK_OK}I can send messages and embeds in #{channel_name}"


def setup_channel_missing(channel_name: str, missing: list[str]) -> str:
    return (
        f"{SETUP_CHECK_FAIL}I am missing the permission {', '.join(missing)} "
        f"in #{channel_name}. Fix it in the channel settings and select the channel again."
    )


SETUP_CHANNEL_GONE = f"{SETUP_CHECK_FAIL}I can't see that channel. Select another one."


def setup_roles_step(
    number: int, total: int, dj: str | None, invites: str | None, check: str | None
) -> str:
    lines = [
        f"**Step {number} of {total}: Roles**",
        "**DJ role:** when someone gets this role, I send them the welcome DM.",
        "**Invites role:** I give this role to DJs who want automatic booking invites.",
        "",
        f"DJ role: {dj or 'not selected'}",
        f"Invites role: {invites or 'not selected'}",
    ]
    if check:
        lines.append(check)
    return "\n".join(lines)


SETUP_ROLES_OK = f"{SETUP_CHECK_OK}I can manage these roles"
SETUP_ROLE_MISSING_PERMISSION = (
    f"{SETUP_CHECK_FAIL}I am missing the permission Manage Roles. "
    "Give it to my role and select the roles again."
)
SETUP_ROLE_GONE = f"{SETUP_CHECK_FAIL}A selected role no longer exists. Select it again."
SETUP_CREATE_NEEDS_PERMISSION = (
    "I can't create the role: I am missing the permission Manage Roles."
)
SETUP_CREATE_FAILED = "I could not create the role. Check my permissions and try again."
INVITES_ROLE_NAME = "Active Booking"
SETUP_ROLES_SAME = f"{SETUP_CHECK_FAIL}Choose two different roles for DJs and invites."
SETUP_ROLE_EVERYONE = f"{SETUP_CHECK_FAIL}@everyone can't be used here. Choose another role."


def setup_role_managed(role_name: str) -> str:
    return (
        f"{SETUP_CHECK_FAIL}@{role_name} belongs to an integration and can't be "
        "given to members. Choose another role."
    )



def setup_role_too_high(role_name: str) -> str:
    return (
        f"{SETUP_CHECK_FAIL}I can't manage the role @{role_name}: "
        "move my role above it in the server settings."
    )


# Title and question of each value step, keyed by config key.
setup_value_texts: dict[str, tuple[str, str]] = {
    "slots_per_event": ("Slots per event", "How many DJ slots should each event have?"),
    "default_start_time": ("Start time", "When should an event start?"),
    "slot_duration_minutes": ("Slot length", "How long is one DJ slot?"),
    "event_interval_days": (
        "Event interval",
        "How many days should be between two scheduled events?",
    ),
    "first_event_date": ("First event", "When should the first scheduled event take place?"),
    "event_lookahead_count": (
        "Events kept ready",
        "How many future events should always be ready?",
    ),
    "timezone": ("Time zone", "Which time zone do start times use?"),
    "default_genre": (
        "Default genre",
        "Which genre should scheduled events get when no rule sets one?",
    ),
    "default_location": (
        "Default location",
        "Which location should scheduled events get when no rule sets one?",
    ),
}


CREATE_EVENT_NOT_MARKED = (
    " I could not record it as a manual event, so the schedule may count it as a scheduled one."
)


SETUP_START_TIME_HINT = (
    "Pick a time, or press Custom time to type any other, such as 19:30."
)


def setup_value_step(
    number: int,
    total: int,
    title: str,
    question: str,
    current: str,
    note: str | None = None,
    hint: str | None = None,
) -> str:
    lines = [
        f"**Step {number} of {total}: {title}**",
        question,
        f"Current: {current}",
        hint or "Pick a value, or press Other to type your own.",
    ]
    if note:
        lines += ["", note]
    return "\n".join(lines)


def setup_schedule_step(number: int, total: int, enabled: bool) -> str:
    lines = [
        f"**Step {number} of {total}: Scheduled events**",
        "I can create events on a schedule, so new ones are always ready.",
        f"Scheduled events: {'on' if enabled else 'off'}",
    ]
    if enabled:
        lines.append("The next steps set the interval, the first date and how many stay ready.")
    else:
        lines.append(
            "Off: I create no events by myself. Create them with /create event. "
            "Slots, start time, slot length and time zone still apply to those events."
        )
    return "\n".join(lines)


def setup_invites_step(number: int, total: int, v: dict) -> str:
    return "\n".join(
        [
            f"**Step {number} of {total}: Automatic invites**",
            "I can message DJs when an event has open slots.",
            f"Automatic invites: {'on' if v['outreach_enabled'] else 'off'}",
            f"Start asking: {v['outreach_days_before']} days before an event",
            "Wait between two invites to the same DJ: "
            f"{v['outreach_cooldown_hours']} hours",
        ]
    )


def setup_booking_rules_step(number: int, total: int, rules: BookingRules) -> str:
    return "\n".join(
        [
            f"**Step {number} of {total}: Booking rules**",
            "Slot limit: how many slots one DJ can book in one event.",
            "Cancellation cutoff: DJs cannot cancel in the bot within this many minutes "
            "before the event starts (0 means they can cancel until it starts).",
            "Admins can always book and cancel for DJs, whatever these rules say.",
            *rules_summary(rules),
        ]
    )


def setup_invalid(field: str, rule: str) -> str:
    return f"{field}: {rule}"


SETUP_ZONE_CHANGED_WARNING = (
    "Warning: the time zone changed, so the real times of existing events change."
)
SETUP_INVITES_ROLE_WARNING = (
    "Warning: the invites role changed, so members are not moved to the new role."
)


def setup_summary(lines: list[str], rerun: bool, total: int = 6) -> str:
    head = "Ready to save" if rerun else "Ready to activate"
    return "\n".join([f"**Step {total} of {total}: {head}**", *lines])


def setup_active_message(created: int, posted: bool, channel: str | None) -> str:
    parts = []
    if created > 0:
        parts.append(f"I created your first {created} events")
    if posted:
        where = f" in {channel}" if channel else ""
        parts.append(f"posted the Lineup Update{where}")
    body = " and ".join(parts)
    lines = ["**RaveBot is active**"]
    if body:
        lines.append(f"{body}. To change a setting later, run /setup again.")
    else:
        lines.append("To change a setting later, run /setup again.")
    return "\n".join(lines)

SETUP_NOT_IN_GUILD = "Please use this command in a server channel."


# --- /cancel event (the event is "canceled", as the Notion status spells it) ---

LOG_EVENT_CANCELED_TITLE = "Event canceled"
EVENT_CANCELED_ANYWAY = "The event was canceled anyway."
EVENT_CANCEL_CLEANUP_TODO = (
    "The event is canceled, so these slots cannot be booked. Nothing else needs to be done."
)
EVENT_CANCEL_POST_FAILED = "The cancel notice could not be posted in the DJ channel."
EVENT_CANCEL_KEPT = "Nothing was canceled."
EVENT_NOT_CANCELABLE = (
    "That event was not found, is in the past, or is already done or canceled."
)
EVENT_CANCEL_SAVE_FAILED = (
    "The database could not be updated. The event was not canceled and nobody was told."
)
EVENT_WAS_CANCELED = "This event was canceled. Open the menu again to pick another event."
SLOT_NO_LONGER_EXISTS = (
    "This slot no longer exists: the event was deleted or has fewer slots now. Nothing "
    "was booked. Open the menu again to pick another slot."
)
SLOT_NO_LONGER_EXISTS_ADMIN = (
    "This slot no longer exists: the event was deleted or has fewer slots now. Nothing "
    "was booked."
)

# Lines shown in the /cancel event confirm message before "and N more"
_CONFIRM_MAX_LINES = 15
# Discord allows 2000 characters per message
_CONFIRM_MAX_CHARS = 1900


def _slots_phrase(event: EventInfo, slot_indexes: Sequence[int]) -> str:
    """`slot 2, <t:...:F>; slot 3, <t:...:F>`: each slot with its full local date."""
    return "; ".join(_dj_slot(event, index) for index in slot_indexes)


def dj_booking_line(event: EventInfo, slot_index: int) -> str:
    """`- Rave Night, slot 2, <t:...:F>` (no bot-zone date next to a local time)."""
    return f"- {escape_text(event_name(event))}, {_dj_slot(event, slot_index)}"


def dm_event_canceled(event: EventInfo, slot_indexes: Sequence[int]) -> str:
    return (
        f"The event {escape_text(event_name(event))} was canceled by an organizer. "
        f"Your booking ({_slots_phrase(event, slot_indexes)}) is canceled too."
    )


def dj_line(name: str, event: EventInfo, slot_indexes: Sequence[int]) -> str:
    """One list line for a booked DJ; the name is escaped."""
    return f"- {escape_text(name)}, {_slots_phrase(event, slot_indexes)}"


def log_event_canceled_text(admin: str, event: EventInfo, dj_lines: Sequence[str]) -> str:
    """dj_lines come from dj_line(); admin is already escaped by the log service."""
    head = f"{admin} canceled {_ev(event)}."
    if not dj_lines:
        return f"{head}\nNo DJ was booked."
    return f"{head}\nBooked DJs:\n" + "\n".join(dj_lines)


def dj_channel_event_canceled(event: EventInfo) -> str:
    return f"{_ev(event)} on {fmt_date(event)} is canceled."


def event_canceled_dm_failed(name: str, event: EventInfo) -> str:
    return (
        f"The notice that {_ev(event)} was canceled could not be delivered to "
        f"{escape_text(name)} because their DMs are closed or the bot cannot reach them."
    )


def event_canceled_no_discord(name: str, event: EventInfo) -> str:
    return (
        f"{escape_text(name)} has no Discord account, so the bot could not tell them "
        f"that {_ev(event)} was canceled."
    )


def tell_canceled_todo(name: str) -> str:
    return f"Tell {escape_text(name)} yourself that the event is canceled."


def event_cancel_cleanup_failed(event: EventInfo, slot_indexes: Sequence[int]) -> str:
    numbers = ", ".join(str(index + 1) for index in slot_indexes)
    return (
        f"{_ev(event)} was canceled, but these slots could not be emptied: {numbers}."
    )


def _capped(items: Sequence[str]) -> list[str]:
    """At most _CONFIRM_MAX_LINES items, then "and N more"."""
    shown = list(items[:_CONFIRM_MAX_LINES])
    if len(items) > _CONFIRM_MAX_LINES:
        shown.append(f"and {len(items) - _CONFIRM_MAX_LINES} more")
    return shown


def cancel_event_confirm(
    event: EventInfo, dj_lines: Sequence[str], by_hand: Sequence[str]
) -> str:
    """The question of the /cancel event confirm step.

    dj_lines (from dj_line()) are the DJs told by DM; by_hand are raw names of DJs
    without a Discord account.
    """
    parts = [f"Cancel the event {_ev(event)}?"]
    if not dj_lines and not by_hand:
        parts.append("No DJ is booked.")
    if dj_lines:
        parts.append("These DJs are booked and will be told by DM:")
        parts.extend(_capped(dj_lines))
    if by_hand:
        names = ", ".join(_capped([escape_text(name) for name in by_hand]))
        parts.append(f"Without a Discord account, tell them yourself: {names}")
    text = "\n".join(parts)
    if len(text) > _CONFIRM_MAX_CHARS:
        text = text[:_CONFIRM_MAX_CHARS] + "\n..."
    return text


def event_cancel_done(
    event: EventInfo,
    notified: Sequence[str],
    by_hand: Sequence[str],
    failed_slots: Sequence[int],
) -> str:
    """The answer to the admin after /cancel event ran."""
    text = f"Canceled {escape_text(event.event_id)}."
    if notified:
        count = len(notified)
        text += f" {count} DJ{'s' if count != 1 else ''} told by DM."
    if by_hand:
        names = ", ".join(_capped([escape_text(name) for name in by_hand]))
        text += f" Tell these DJs yourself: {names}."
    if failed_slots:
        text += " Some slots could not be emptied, see the log channel."
    return text


# --- /edit event, /schedule ------------------------------------------------------------
EDIT_EVENT_NEEDS_OPTION = "Give at least one of name, genre, location, note or clear."
EDIT_EVENT_CLEAR_CONFLICT = "Use either a value or clear for the same field, not both."
EDIT_EVENT_NOT_FOUND = "That event no longer exists. Pick one from the list."
CREATE_EVENT_VALUES_NOT_SAVED = (
    " The genre, location and note were not saved. Set them with /edit event."
)


def edit_event_done(event: EventInfo) -> str:
    meta = event_meta(event)
    head = f"Updated {event_name(event)} on {ts(event.slot_start(0), 'D')}."
    note = f"\nNote: {escape_text(event.notes)}" if event.notes else ""
    return head + (f"\n{meta}" if meta else "") + note


SCHEDULE_NO_CHANGES = "No upcoming event changes."
SCHEDULE_NOT_READY = "The bot is not ready yet. Please try again in a moment."
RULE_NOT_FOUND = "That rule does not exist (any more)."
RULE_EDIT_NEEDS_OPTION = "Give at least one of value, every or start."
_FIELD_NAMES = {"name": "Event name", "genre": "Genre", "location": "Location"}


def field_name(field: str) -> str:
    return _FIELD_NAMES[field]


def rule_summary(field: str, value: str, every: int, anchor_label: str) -> str:
    """`Location "B", every 2, from Rave Night · 12.12.2026`."""
    return f'{field_name(field)} "{value}", every {every}, from {anchor_label}'


def every_event(n: int) -> str:
    """`every event`, `every 2nd event`, `every 11th event`."""
    if n == 1:
        return "every event"
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"every {n}{suffix} event"


def rule_history_text(field: str, value: str, every: int, anchor_label: str) -> str:
    """A rule in the admin history: `Genre "House" every 2nd event from Rave Night ...`."""
    return f'{field_name(field)} "{value}" {every_event(every)} from {anchor_label}'


def rule_line(rule_id: int | None, field: str, value: str, every: int, anchor_label: str) -> str:
    """`#3 · Location "B" · every 2 · from Rave Night · 05.12.2026`."""
    return (
        f'#{rule_id} · {field_name(field)} "{value}" · every {every}'
        f" · from {anchor_label}"
    )


def rule_conflict(lines: Sequence[tuple[int | None, str]]) -> str:
    return "\n".join(
        f"This rule collides with #{rid} ({summary}). Remove that rule first."
        for rid, summary in lines
    )


def default_set(field: str, value: str | None) -> str:
    if value is None:
        return f"The default {field} is cleared."
    return f'The default {field} is now "{value}".'


def rule_added(line: str) -> str:
    return f"Rule added: {line}"


def rule_edited(line: str) -> str:
    return f"Rule updated: {line}"


def rule_removed(rule_id: int) -> str:
    return f"Rule #{rule_id} removed."


def schedule_show(defaults: Sequence[str], rules: Sequence[str], events: Sequence[str]) -> str:
    parts = ["**Defaults**", *(defaults or ["none"])]
    parts += ["", "**Rules**", *(rules or ["none"])]
    parts += ["", "**Next events**", *(events or ["none"])]
    return "\n".join(parts)


def schedule_event_line(
    label: str,
    genre: str | None,
    genre_by_hand: bool,
    location: str | None,
    location_by_hand: bool,
) -> str:
    hand = " (set by hand)"
    bits = []
    if genre:
        bits.append(f"{_GENRE_ICON} {escape_text(genre)}{hand if genre_by_hand else ''}")
    if location:
        bits.append(f"{_LOCATION_ICON} {escape_text(location)}{hand if location_by_hand else ''}")
    return f"{label} · " + (" · ".join(bits) if bits else "nothing set")


# Apply view
APPLY_ALL = "Apply to all"
APPLY_PICK = "Pick events"
APPLY_KEEP = "Keep all as they are"
APPLY_SELECTED = "Apply selected"
APPLY_PLACEHOLDER = "Choose the changes to apply"
APPLY_CAPPED = "Showing the first 25; use Apply to all or the admin page for the rest."
APPLY_NOT_YOURS = "Only the admin who opened this can use it."
APPLY_NONE_PICKED = "Pick at least one change first."
APPLY_KEPT = "Upcoming events were left as they are."
APPLY_EXPIRED = (
    "This choice expired. Events were left as they are. Run /schedule apply to review again."
)
APPLY_HEADING = "These upcoming events would change:"
_APPLY_LIMIT = 1900


def apply_done(count: int) -> str:
    return f"Updated {count} event{'s' if count != 1 else ''}."


def _none(value: str | None) -> str:
    return escape_text(value) if value else "none"


def change_text(event: EventInfo, field: str, old: str | None, new: str | None) -> str:
    """`Rave Night · 05.12. · \U0001f3b5 Techno → House`."""
    icon = {"name": _NAME_ICON, "genre": _GENRE_ICON}.get(field, _LOCATION_ICON)
    return (
        f"{event_name(event)} · {event.date.strftime('%d.%m.')} · "
        f"{icon} {_none(old)} → {_none(new)}"
    )


def apply_content(lines: Sequence[str], intro: str | None = None) -> str:
    """Intro and change lines within Discord's 2000 characters."""
    head = [intro] if intro else []
    head.append(APPLY_HEADING)
    out = "\n".join(head)
    for shown, line in enumerate(lines):
        extra = f"\n{line}"
        rest = len(lines) - shown
        tail = f"\n...and {rest} more" if rest > 1 else ""
        if len(out) + len(extra) + len(tail) > _APPLY_LIMIT:
            return out + f"\n...and {rest} more"
        out += extra
    return out


def option_label(text: str) -> str:
    """Select option label, at most 100 characters."""
    return text if len(text) <= 100 else text[:99] + "…"


# Setup wizard: rules step
SETUP_APPLY_INTRO = "Defaults and rules saved."
SETUP_RULES_FULL = "There can be at most 25 rules."
SETUP_RULES_STALE = "That choice is no longer available. Pick again."
RULE_MODAL_TITLE = "Add a rule"
RULE_FIELD_LABEL = "What the rule sets"
RULE_VALUE_LABEL = "The value"
RULE_EVERY_LABEL = "Every how many events (1 to 52)"


def setup_rules_step(number: int, total: int, lines: Sequence[str]) -> str:
    parts = [
        f"**Step {number} of {total}: Rules**",
        "A rule sets the genre or location of every n-th scheduled event. "
        "A value set by hand always wins.",
        "",
        *(lines or ["No rules yet."]),
        "",
        "Rules are stored when you save. Numbers here only count this list.",
    ]
    return "\n".join(parts)


def setup_rule_start_step(number: int, total: int, summary: str) -> str:
    return "\n".join(
        [
            f"**Step {number} of {total}: Rules**",
            f"New rule: {summary}",
            "Pick the first event of the rule.",
        ]
    )


def setup_rule_pending_summary(field: str, value: str, every: int) -> str:
    return f'{field_name(field)} "{value}", every {every}'


SETUP_RULES_NO_GRID = (
    "I can't work out the dates of the new schedule, so I can't move the rules onto it. "
    "Nothing was saved. Please try again in a moment."
)


def setup_rule_moved(number: int, old_label: str, new_label: str) -> str:
    """Summary line for a rule whose start moves onto the new schedule."""
    return f"Rule #{number} moves: {old_label} \u2192 {new_label}"


def setup_rules_save_conflict(pairs: Sequence[tuple[int, str, int, str]]) -> str:
    lines = [
        f"Rule #{a} ({sa}) and rule #{b} ({sb}) would hit the same event. "
        "Remove one of them."
        for a, sa, b, sb in pairs
    ]
    return "\n".join([*lines, "Nothing was saved."])


# DJ management lineup message (channel embeds and DM payloads).
MGMT_LINEUP_TITLE_CONTINUED = "Lineup (continued)"
MGMT_LINEUP_OPEN_NOTE = "No longer fully booked: open slots are marked."
MGMT_LINEUP_CANCELED = "This event was canceled."
MGMT_NONE = "none"
MGMT_OPEN_SLOT = "open"


def mgmt_title(event: EventInfo) -> str:
    return f"{event.event_id}, {event.date.strftime('%d.%m.%Y')}"


def mgmt_slot_heading(number: int, hhmm: str) -> str:
    return f"Slot {number}, {hhmm}"


def mgmt_stream_line(url: str | None) -> str:
    return f"Stream: {url or MGMT_NONE}"


def mgmt_alt_stream_line(url: str | None) -> str:
    return f"Alt stream: {url or MGMT_NONE}"


# Shown in a lineup message that is no longer needed after the lineup got shorter.
MGMT_LINEUP_SURPLUS = "Lineup continues in the message(s) above."
# Shown in an old lineup message after the lineup was posted again.
MGMT_LINEUP_MOVED = "This lineup was posted again: see the newest lineup message."
MGMT_CHANNEL_TODO = (
    "Run /setup again to choose the DJ management channel, or give the bot "
    "permission to view and send messages there."
)


def mgmt_channel_problem(channel_id: int, reason: str) -> str:
    if reason == "missing":
        return f"The DJ management lineup could not be posted: channel {channel_id} was not found."
    return (
        f"The DJ management lineup could not be posted: the bot may not send or edit "
        f"messages in channel <#{channel_id}>."
    )


# "Send me more information" button under the DJ management lineup message.
MGMT_INFO_ADMINS_ONLY = "Only organizers can get this information."
MGMT_INFO_UNTRACKED = "This lineup is no longer tracked."
MGMT_INFO_SENT = "I sent you the lineup details in a DM."
MGMT_INFO_DMS_CLOSED = "I could not send you a DM. Please open your DMs and try again."
MGMT_INFO_FAILED = "I could not load the lineup details. Please try again later."


def mgmt_info_partial(sent: int) -> str:
    return f"I could not send everything by DM. {sent} DJ(s) were sent before it stopped."


# --- event announcements ---------------------------------------------------

ANNOUNCE_CANCELED = "This event was canceled."
ANNOUNCE_CHANNEL_TODO = (
    "Choose the announcement channel again with /announcements channel or on the admin "
    "page, or give the bot permission to view, send and edit messages there."
)
ANNOUNCE_TEMPLATE_TODO = (
    "Open the Announcements page on the admin page, shorten or fix the template and press "
    "Check and preview. The next check posts it as long as the event has not started."
)


def announce_channel_problem(channel_id: int, reason: str) -> str:
    if reason == "missing":
        return f"An event announcement could not be posted: channel {channel_id} was not found."
    return (
        f"An event announcement could not be posted or edited: the bot may not send or "
        f"edit messages in channel <#{channel_id}>."
    )


ANNOUNCE_PUBLISH_TODO = (
    "Publish the message by hand in Discord (Publish button) if it should reach the "
    "following servers."
)


def announce_publish_problem(channel_id: int, reason: str) -> str:
    why = {
        "limit": "Discord did not answer in time (it allows 10 publishes per hour)",
        "forbidden": "the bot is not allowed to publish there",
    }.get(reason, "Discord refused it")
    return (
        f"An event announcement was posted in <#{channel_id}> but not published: {why}."
    )


def announce_publish_changed(on: bool, announcement_channel: bool) -> str:
    text = f"Publishing to following servers is now {'on' if on else 'off'}."
    if on and not announcement_channel:
        text += " It only works when the announcement channel is a Discord announcement channel."
    return text


def announce_too_long(event_name: str, length: int, limit: int) -> str:
    return (
        f"The announcement for {escape_text(event_name)} was not posted: it has {length} "
        f"characters filled, the limit is {limit}."
    )


def announce_template_invalid(kind: str, problem: str) -> str:
    return f"The {kind} announcement template cannot be posted: {problem}"


# --- /announcements commands -----------------------------------------------

ANNOUNCE_NOT_READY = "The bot is not ready yet. Try again in a moment."
ANNOUNCE_CHANNEL_CLEARED = "Announcement channel cleared. Nothing posts until a channel is set."
ANNOUNCE_RULE_TIME_INVALID = "Enter the time as HH:MM, for example 18:00."
ANNOUNCE_RULE_DAYS_INVALID = "Days before must be a whole number from 0 to 365."
ANNOUNCE_RULE_EDIT_NEEDS_OPTION = "Give the days or a time to change."
ANNOUNCE_RULE_NOT_FOUND = "There is no rule with that id. /announcements show lists them."
ANNOUNCE_NOTHING_POSTS = "Nothing posts until a channel is set with /announcements channel."
ANNOUNCE_SHOW_NO_RULES = "No rules. Turn the general announcement on to create the default rule."


def announce_channel_set(mention: str) -> str:
    return f"Announcement channel set to {mention}."


def announce_channel_unusable(mention: str, missing: list[str]) -> str:
    return f"I cannot use {mention}: I am missing the permission {', '.join(missing)} there."


def announce_switch_already(kind: str, on: bool) -> str:
    return f"The {kind} announcement is already {'on' if on else 'off'}."


def announce_switch_changed(kind: str, on: bool) -> str:
    return f"The {kind} announcement is now {'on' if on else 'off'}."


def announce_default_rule_created(rule_line: str) -> str:
    return f"A default rule was created: {rule_line}."


def announce_rule_line(rule_id: int, days: int, at: str) -> str:
    return f"#{rule_id}: {days} days before at {at}"


def announce_rule_added(line: str) -> str:
    return f"Rule added: {line}."


def announce_rule_edited(line: str) -> str:
    return f"Rule changed: {line}."


def announce_rule_removed(rule_id: int) -> str:
    return f"Rule #{rule_id} removed."


def announce_show(
    channel: str,
    general_on: bool,
    start_on: bool,
    rules: list[str],
    general_custom: bool,
    start_custom: bool,
    publish: bool,
) -> str:
    def state(on: bool) -> str:
        return "on" if on else "off"

    def kind(custom: bool) -> str:
        return "custom" if custom else "default"

    lines = [
        f"Channel: {channel}",
        f"General announcement: {state(general_on)}",
        f"Start announcement: {state(start_on)}",
        f"Publish to following servers: {state(publish)}",
        "Rules:",
        *(rules or [ANNOUNCE_SHOW_NO_RULES]),
        f"General template: {kind(general_custom)}",
        f"Start template: {kind(start_custom)}",
    ]
    return "\n".join(lines)


# --- event posters ---------------------------------------------------------------------------

POSTER_MISSING_MANAGEMENT_CHANNEL = (
    "No DJ management channel is set: run /setup and choose one."
)
POSTER_MISSING_CHANNEL = "No poster image channel is set: choose one with /poster channel."
POSTER_MISSING_INTENT = (
    "The Message Content Intent is off: enable it in the Discord Developer Portal "
    "and restart the bot."
)


def poster_missing_permission(permission: str, channel_name: str) -> str:
    return f"I am missing the permission {permission} in #{channel_name}."


# /poster commands
POSTER_ENABLED = "Event posters are now on."
POSTER_DISABLED = "Event posters are now off. Pictures already posted stay."
POSTER_INACTIVE_UNTIL = "They stay inactive until this is fixed:"
POSTER_ALL_MET = "All requirements are met."
POSTER_CHANNEL_CLEARED = (
    "Poster image channel cleared. No posters are made until a channel is set."
)


def _poster_missing_lines(missing: Sequence[str]) -> list[str]:
    return [f"- {item}" for item in missing]


def poster_enabled(missing: Sequence[str]) -> str:
    if not missing:
        return POSTER_ENABLED
    return "\n".join([POSTER_ENABLED, POSTER_INACTIVE_UNTIL, *_poster_missing_lines(missing)])


def poster_channel_set(mention: str, enabled: bool, missing: Sequence[str]) -> str:
    lines = [f"Poster image channel set to {mention}."]
    if not enabled:
        lines.append("Event posters are off: switch them on with /poster enable.")
    if missing:
        lines += [POSTER_INACTIVE_UNTIL, *_poster_missing_lines(missing)]
    return "\n".join(lines)


def poster_show(enabled: bool, channel: str, missing: Sequence[str]) -> str:
    lines = [
        f"Event posters: {'on' if enabled else 'off'}",
        f"Poster image channel: {channel}",
    ]
    if missing:
        lines += ["Missing:", *_poster_missing_lines(missing)]
    else:
        lines.append(POSTER_ALL_MET)
    return "\n".join(lines)


def poster_summary_lines(enabled: bool, channel: object) -> list[str]:
    """The poster switch and image channel, as in the wizard summary and /config show."""
    return [
        f"Event posters: {'on' if enabled else 'off'}",
        f"Poster image channel: {f'<#{channel}>' if channel else 'not set'}",
    ]


SETUP_POSTER_QUESTION = (
    "Optional: should I make a poster for every fully booked event? Choose the channel "
    "where you post the background images (PNG or JPEG), then switch posters on. "
    "The DJ management channel is where the posters are reviewed. Next is always possible; "
    "posters start working once everything below is met."
)


def setup_poster_step(
    number: int, total: int, enabled: bool, channel: str | None, missing: Sequence[str]
) -> str:
    lines = [
        f"**Step {number} of {total}: Event posters**",
        SETUP_POSTER_QUESTION,
        "",
        f"Posters: {'on' if enabled else 'off'}",
        f"Poster image channel: {channel or 'not set'}",
    ]
    if missing:
        lines += ["Still missing:", *_poster_missing_lines(missing)]
    else:
        lines.append(POSTER_ALL_MET)
    return "\n".join(lines)


def discord_events_summary_line(enabled: bool) -> str:
    """The Discord events switch, as in the wizard summary."""
    return f"Discord events: {'on' if enabled else 'off'}"


SETUP_DISCORD_EVENTS_QUESTION = (
    "Optional: should I create a Discord event on the server's Events tab for every "
    "event with its lineup? Switch it on or off here. Next is always possible."
)
SETUP_DISCORD_EVENTS_PERMISSION_OK = "Permission: I may create and edit events."
SETUP_DISCORD_EVENTS_PERMISSION_MISSING = (
    "Permission: missing. Give my role the \"Create Events\" or \"Manage Events\" "
    "permission, otherwise no Discord events are created."
)


def setup_discord_events_step(
    number: int, total: int, enabled: bool, permission_ok: bool
) -> str:
    return "\n".join(
        [
            f"**Step {number} of {total}: Discord events**",
            SETUP_DISCORD_EVENTS_QUESTION,
            "",
            f"Discord events: {'on' if enabled else 'off'}",
            SETUP_DISCORD_EVENTS_PERMISSION_OK
            if permission_ok
            else SETUP_DISCORD_EVENTS_PERMISSION_MISSING,
        ]
    )


SETUP_DJA_QUESTION = (
    "Optional: should members apply for the DJ role with an Apply as DJ button? "
    "Switch it on or off, choose the channel for the button and decide whether an "
    "admin reviews each application. The feature needs the DJ role, the application "
    "channel and, with review on, the DJ management channel: when you save and one is "
    "missing, the admin page and the setting refuse to turn it on, and here it is "
    "saved as off. Next is always possible."
)
SETUP_DJA_ALL_MET = "Everything the feature needs is set."


def dj_applications_summary_line(
    enabled: bool, channel: str | None, review: bool, missing: Sequence[str]
) -> str:
    """The DJ applications settings, as in the wizard summary."""
    if not enabled:
        return "DJ applications: off"
    if missing:
        return f"DJ applications: stays off until set: {', '.join(missing)}"
    mode = "admin review" if review else "no admin review"
    return f"DJ applications: on, channel {channel}, {mode}"


def setup_dj_applications_step(
    number: int,
    total: int,
    enabled: bool,
    channel: str | None,
    review: bool,
    missing: Sequence[str],
) -> str:
    lines = [
        f"**Step {number} of {total}: DJ applications**",
        SETUP_DJA_QUESTION,
        "",
        f"DJ applications: {'on' if enabled else 'off'}",
        f"Application channel: {channel or 'not set'}",
        f"Require admin review: {'on' if review else 'off'}",
    ]
    if enabled and missing:
        lines.append(f"Still missing: {', '.join(missing)}. Saved as off until they exist.")
    elif enabled:
        lines.append(SETUP_DJA_ALL_MET)
    return "\n".join(lines)


def setup_dja_stays_off(missing: Sequence[str]) -> str:
    return f"DJ applications stay off until these are set: {', '.join(missing)}."


def announce_poster_changed(kind: str, on: bool) -> str:
    if on:
        return f"The approved poster is attached to new {kind} announcements."
    return f"No poster is attached to new {kind} announcements."


LOG_POSTER_IMAGE_TITLE = "Poster image skipped"
LOG_POSTER_IMAGE_TODO = (
    "Post another PNG or JPEG of at most 20 MB, 36 megapixels and 12000 px per side "
    "in the poster image channel."
)
LOG_POSTER_CHANNEL_TITLE = "Poster images not readable"
LOG_POSTER_CHANNEL_TODO = (
    "Check that the poster image channel exists and that I have View Channel and "
    "Read Message History there."
)


def log_poster_image_text(guild_id: int, channel_id: int, message_id: int) -> str:
    link = f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"
    return f"An image in [this message]({link}) cannot be used as a poster background."


def log_poster_channel_text(channel_id: int) -> str:
    return f"I cannot read the poster image channel <#{channel_id}>."


# Poster review in the DJ management channel.
POSTER_REVIEW_QUESTION = "May this poster be used for public announcements?"
POSTER_REVIEW_RULE = (
    "Admins vote with the buttons. It is approved with at least one accept and no block."
)
POSTER_REVIEW_OUTDATED = "Outdated: a newer version of this poster exists."
POSTER_REVIEW_ENDED = "Closed: the event is over or canceled."
POSTER_STATUS_APPROVED = "Status: approved"
POSTER_STATUS_BLOCKED = "Status: blocked"
POSTER_STATUS_WAITING = "Status: waiting for an accept"
POSTER_NOBODY = "nobody"
POSTER_ADMINS_ONLY = "Only bot admins can review posters."
POSTER_REVIEW_UNKNOWN = "I do not know this poster review."
POSTER_REVIEW_CLOSED = "This review is closed."
POSTER_REVIEW_OFF = "Posters are switched off or not ready. See /poster show."
POSTER_VOTE_ACCEPTED = "Saved: you accept this poster."
POSTER_VOTE_BLOCKED = "Saved: you block this poster. It is not used in announcements."
POSTER_VOTE_ACCEPTED_OUTDATED = (
    "Saved: you accept this poster. The event changed after it was made, so it is not "
    "used; a new version follows once the lineup is fully booked."
)
POSTER_ACTION_FAILED = "That did not work. Please try again."
POSTER_NEW_BG_NOT_LATEST = "Only the newest version of this poster can get a new background."
POSTER_NEW_BG_TOO_LATE = "The event date has passed, so no new poster is made."
POSTER_NEW_BG_NOT_FULL = "The lineup is not fully booked, so no new poster is made."
POSTER_NO_OTHER_BACKGROUND = (
    "There is no other background image. Post one in the poster image channel."
)
POSTER_NEW_BG_DONE = "A new version with another background is posted for review."
POSTER_NEW_BG_FAILED = "The new poster could not be made. Nothing was changed."


def _poster_mentions(user_ids: Sequence[int]) -> str:
    return ", ".join(f"<@{uid}>" for uid in user_ids) or POSTER_NOBODY


def poster_review_text(
    event: EventInfo,
    version: int,
    accepted: Sequence[int],
    blocked: Sequence[int],
    closed: str | None = None,
) -> str:
    """The review message; `closed` is the reason line of a closed review."""
    name = escape_text(event_name(event))
    lines = [f"**Poster for {name}, {event.date.strftime('%d.%m.%Y')}** (version {version})"]
    if closed:
        lines.append(closed)
    else:
        lines += [POSTER_REVIEW_QUESTION, POSTER_REVIEW_RULE]
    if blocked:
        lines.append(POSTER_STATUS_BLOCKED)
    elif accepted:
        lines.append(POSTER_STATUS_APPROVED)
    else:
        lines.append(POSTER_STATUS_WAITING)
    lines.append(f"Accepted by: {_poster_mentions(accepted)}")
    lines.append(f"Blocked by: {_poster_mentions(blocked)}")
    return "\n".join(lines)


LOG_POSTER_NO_BACKGROUND_TITLE = "No poster background"
LOG_POSTER_NO_BACKGROUND_TODO = "Post a PNG or JPEG image in the poster image channel."
LOG_POSTER_RENDER_TITLE = "Poster not created"
LOG_POSTER_RENDER_TODO = "Check the poster layout, the uploaded fonts and the DJ logos."
LOG_POSTER_UNBLOCKABLE_TITLE = "Public poster cannot be blocked"
LOG_POSTER_UNBLOCKABLE_TODO = (
    "Give me View Channel and Send Messages in that channel, or delete the review "
    "message so that I post it again in the DJ management channel."
)
LOG_POSTER_TEMPLATE_TITLE = "Poster layout unreadable"
LOG_POSTER_TEMPLATE_TEXT = "The stored poster layout cannot be read, so the default layout is used."
LOG_POSTER_TEMPLATE_TODO = "Save the layout again on the admin page."
LOG_POSTER_INACTIVE_TITLE = "Posters not working"
LOG_POSTER_INACTIVE_TODO = "Fix the points above. /poster show lists what is still missing."


def log_poster_inactive_text(missing: list[str]) -> str:
    lines = "\n".join(f"- {m}" for m in missing)
    return f"Posters are switched on but cannot work yet:\n{lines}"


def log_poster_no_background_text(event: EventInfo) -> str:
    return (
        f"No poster could be made for {escape_text(event.event_id)}: "
        "no usable background image is left."
    )


def log_poster_unblockable_text(event: EventInfo, channel_id: int) -> str:
    return (
        f"An announcement shows a poster of {escape_text(event.event_id)}, but I "
        f"cannot restore the Accept and Block buttons of its review in <#{channel_id}>."
    )


def log_poster_render_text(event: EventInfo) -> str:
    return f"The poster for {escape_text(event.event_id)} could not be rendered."


def poster_review_channel_problem(channel_id: int, reason: str) -> str:
    if reason == "missing":
        return f"A poster review could not be posted: channel {channel_id} was not found."
    return (
        "A poster review could not be posted: the bot may not send messages or attach "
        f"files in channel <#{channel_id}>."
    )


DISCORD_EVENT_PERMISSION_WHAT = (
    "Discord events are switched on, but the bot may not create scheduled events."
)
DISCORD_EVENT_PERMISSION_TODO = (
    "Give the bot the Manage Events or Create Events permission. The next check creates "
    "the events."
)
DISCORD_EVENT_CREATE_TODO = (
    "Check that the bot has the Manage Events or Create Events permission. The next check "
    "tries again."
)
DISCORD_EVENT_RECORD_TODO = (
    "The Discord event exists but could not be saved. Check the database; the next check "
    "may create a duplicate that you can delete by hand."
)


def discord_event_create_failed(error: Exception) -> str:
    return f"A Discord event could not be created ({type(error).__name__})."


def discord_event_not_recorded(name: str) -> str:
    return f"The Discord event for {escape_text(name)} was created but could not be saved."


DISCORD_EVENT_UPDATE_TODO = (
    "Check that the bot has the Manage Events permission. The next check tries again."
)


def discord_event_update_failed(name: str, error: Exception) -> str:
    error_name = type(error).__name__
    return f"The Discord event for {escape_text(name)} could not be updated ({error_name})."


def discord_event_delete_failed(name: str, error: Exception) -> str:
    error_name = type(error).__name__
    return f"The Discord event for {escape_text(name)} could not be deleted ({error_name})."


DISCORD_EVENT_COVER_TODO = (
    "The Discord event goes on without this cover. A new poster version is tried again."
)


def discord_event_cover_refused(name: str) -> str:
    return f"Discord refused the cover picture for the Discord event of {escape_text(name)}."


# --- DJ applications -------------------------------------------------------------------------

# The Apply message in the application channel
DJ_APPLY_MESSAGE = (
    "**Become a DJ**\n"
    "Want to play at our raves? Press **Apply as DJ**. Once you have the DJ role, I send "
    "you a DM to set up your DJ profile."
)
DJ_APPLY_BUTTON = "Apply as DJ"
# What could not be posted (admin log entry about a channel)
DJ_APPLY_MESSAGE_LABEL = "Apply as DJ message"
DJ_REVIEW_LABEL = "DJ application review"
# Private replies to a press of Apply as DJ
DJ_APPLY_IN_REVIEW = "Thanks! Your application is in review. You may get a DM once it is accepted."
DJ_APPLY_ALREADY_DJ = "You already have the DJ role."
DJ_APPLY_UNAVAILABLE = "Applications are not available right now. Please try again later."
DJ_APPLY_DECLINED = "Your application cannot be submitted right now."
DJ_APPLY_ROLE_GIVEN = "You are a DJ now! You may receive a DM to set up your DJ profile."
DJ_APPLY_IDLE = "I can't answer right now. Please try again later."
DJ_APPLY_ROLE_FAILED = (
    "Your application could not be completed right now. The organizers were told. "
    "Please try again later."
)
DJ_APPLY_FAILED = "Sorry, that did not work. Please try again."
DJ_APPLY_ADMINS_ONLY = "Only bot admins can review DJ applications."

# The popup of Apply as DJ when a text is required (questions: dj_apply_settings.QUESTIONS)
DJ_APPLY_FORM_TITLE = "Apply as DJ"
DJ_APPLY_FORM_INTRO = (
    "Tell us a bit about yourself. The organizers read your answers before they decide."
)
DJ_APPLY_FORM_EMPTY = "Please fill in every field. Press **Apply as DJ** to try again."
DJ_APPLY_FORM_NEEDED = "Please press **Apply as DJ** again and fill in the form."

# The review message in the DJ management channel
DJ_REVIEW_QUESTION = "Should this member get the DJ role?"
DJ_REVIEW_RULE = "The first Accept or Decline decides."
DJ_REVIEW_ADMINS_ONLY = "Only bot admins can review DJ applications."
DJ_REVIEW_UNKNOWN = "I do not know this application."
DJ_REVIEW_OWN = (
    "You cannot decide your own application. Another admin or an owner has to do it."
)
DJ_REVIEW_ALREADY_DECIDED = "This application was already decided."
DJ_REVIEW_NOT_DECLINED = "This application is not declined, so there is nothing to clear."
DJ_REVIEW_OWN_CLEAR = "You cannot clear the decline of your own application."
DJ_REVIEW_DECLINED_REPLY = "Declined. The member cannot apply again until the decline is cleared."
DJ_REVIEW_CLEARED_REPLY = "Decline cleared. The member can apply again."
DJ_REVIEW_LEFT_REPLY = "The applicant left the server, so the application is closed."
DJ_REVIEW_ALREADY_DJ_REPLY = "The applicant already has the DJ role, so the application is closed."
DJ_REVIEW_ROLE_FAILED_REPLY = (
    "The DJ role could not be given. The reason is shown in the review message; "
    "press Accept again after fixing it."
)
DJ_ROLE_NOT_SET = "no DJ role is set (run /setup)"
DJ_ROLE_FORBIDDEN = (
    "the bot may not give this role (it needs Manage Roles, and its highest role must be "
    "above the DJ role)"
)
DJ_ROLE_HTTP_ERROR = "Discord refused the change"
DJ_ROLE_MEMBER_UNKNOWN = "the member could not be found right now"
DJ_REVIEW_STATUS_OPEN = "Status: waiting for a decision"
DJ_REVIEW_STATUS_LEFT = "Closed: the applicant left the server."
DJ_REVIEW_STATUS_ALREADY_DJ = "Closed: the applicant already has the DJ role."

LOG_DJ_APPLY_TITLE = "DJ application"
LOG_DJ_APPLY_ROLE_FAILED_TITLE = "DJ role not given"
LOG_DJ_APPLY_ROLE_FAILED_TODO = (
    "Give the bot the Manage Roles permission and move its highest role above the DJ role. "
    "Then press Accept on the review again, or ask the member to press Apply again."
)
LOG_DJ_APPLY_CHANNEL_TODO = (
    "Check the application channel and the DJ management channel on the admin page, and "
    "give the bot permission to view and send messages and to embed links there."
)


def dj_review_text(user_id: int, name: str | None, status: str | None = None) -> str:
    """The review message of an application; `status` is the result or problem line."""
    who = f"<@{user_id}>" + (f" ({escape_text(name)})" if name else "")
    lines = ["**DJ application**", f"Applicant: {who}", DJ_REVIEW_QUESTION, DJ_REVIEW_RULE]
    lines.append(status or DJ_REVIEW_STATUS_OPEN)
    return "\n".join(lines)


def dj_review_accepted(admin_id: int) -> str:
    return f"Accepted by <@{admin_id}>. The DJ role was given."


def dj_review_declined(admin_id: int) -> str:
    return f"Declined by <@{admin_id}>. The member cannot apply again until this is cleared."


def dj_review_cleared(admin_id: int | None) -> str:
    who = f"<@{admin_id}>" if admin_id is not None else "the owner on the admin page"
    return f"Decline cleared by {who}. The member can apply again."


def dj_review_role_failed(reason: str) -> str:
    return f"The DJ role could not be given: {reason}. Press Accept again after fixing it."


def dj_review_accepted_reply(user_id: int) -> str:
    return f"Accepted: <@{user_id}> got the DJ role."


def log_dj_apply_granted(user_id: int) -> str:
    return f"<@{user_id}> became a DJ through the Apply button."


def log_dj_apply_role_failed(user_id: int, reason: str) -> str:
    return f"The DJ role could not be given to <@{user_id}>: {reason}."


def log_dj_apply_cleared(user_id: int) -> str:
    return f"The decline of <@{user_id}> was cleared on the admin page. They can apply again."


def dj_apply_channel_problem(channel_id: int, what: str) -> str:
    return f"The {what} could not be posted in channel <#{channel_id}>."
