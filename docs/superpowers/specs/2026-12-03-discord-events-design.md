# Discord scheduled events: design

Date: 2026-12-03

## Intent

Event nights are announced in a channel today. Discord also has its own scheduled events
(the "Events" entry at the top of the channel list, with an "Interested" button, a cover
image and reminders to interested members). The bot should also publish each event there,
so members can find it and subscribe to a reminder. The Discord event carries the same
information as the announcement.

## Goals

- An admin can turn "Discord events" on or off per server (off by default), in a new
  step of `/setup` and on the web admin page. While on, the bot creates and manages
  Discord scheduled events for the server.
- The Discord event is created when the lineup of an event is fully booked (the same
  condition the announcements and posters already use). Never earlier.
- Fields: name, start, end, location, description and cover image (below).
- The description is rendered from a template that admins edit on the web admin page,
  the same way the announcement templates are edited (placeholders, check, preview, reset
  to default). All times in the text are Discord timestamps.
- The web admin page shows whether the bot has the permission to create events.
- The Discord event follows the event: it is edited when the event or its lineup changes
  and deleted when the event is canceled or deleted.

## Non-goals

- No Discord events for incomplete lineups, and no event per slot.
- No handling of the "Interested" list (no DMs, no counts in the bot).
- No Voice or Stage events. Only External events (location is free text).
- No approval flow of its own for the cover image: it follows the poster's approval.
- No import of events that admins created by hand in Discord. The bot only manages events
  it created itself.

## Anti-goals

- A Discord problem (missing permission, API error, deleted event) must never break
  booking, announcements, posters or any other flow. It is logged once and skipped.
- The bot must never edit or delete a Discord event it did not create.
- No duplicate Discord events for one bot event, also not after a restart.

## Behaviour

### Setting
Per-server on/off, stored with the other server settings. Default off. It is set in a new
`/setup` wizard step (switch, with the permission check and a hint when the permission is
missing, like the Posters step; the summary step lists it) and on the web admin page. The
step is inserted before "summary" and the draft step migration (the `STEPS_V*_MARKER`
mechanism) is extended so drafts in progress keep their position. Turning it off stops new events and updates;
existing Discord events stay untouched (same rule as the announcement type switch: the
switch gates new posts only). Turning it on creates events for upcoming events that are
already fully booked (backfill), like the setup does for announcements.

### Create
When an upcoming event is fully booked and has no stored Discord event: create an
External scheduled event and store its Discord id with the bot event id (Postgres, keyed
by the Notion page id of the Events row, like `fully_booked_events`). The row is claimed
before the API call so a restart or a second tick cannot create a duplicate.

- Name: event title (Discord limit 100 characters; cut with an ellipsis).
- Start / end: the event start and the end of the last slot. Discord needs the start in
  the future; an event whose start has passed is not created.
- Location: the event location (limit 100 characters). If the event has no location the
  text is a fixed fallback (builder's call).
- Description: the template result (limit 1000 characters, see Template).
- Cover image: left out at creation unless the poster is already approved; see Cover image.

### Update
On every announcement-style tick, per event with a stored Discord event: render name,
time, location, description and cover; compare to a stored digest; edit only when it
changed. A slot that opens after creation stays in the event, shown as an open slot in
the description (decided: mark it as open; do not delete and recreate). Once the lineup is
full again the open marker disappears with the next edit.

### Delete
Canceled or deleted bot event: delete the Discord event and remove the stored row. A
Discord event that was deleted by hand is marked gone and is not recreated (same rule as
announcement messages deleted by hand).

### Start and end
Discord starts and ends an External event at its scheduled times. The bot does nothing
at those times. After the event ended the bot no longer edits it.

## Template

- One template for the Discord event description, edited on the web admin page in a
  card that works like the announcement template cards: editor, placeholder list, check
  button with preview, save, reset to default.
- Same placeholders as the general announcement (`title`, `date`, `countdown`,
  `description`, `notes`, `location`, `genre`, `lineup`, `slots`, `booked`) and the same
  filling code (`bot/services/announcement_template.py`), so dates are Discord timestamps
  and open slots use the same open-slot line. The live placeholders (`now_playing`,
  `next_up`, `status`) are not offered.
- Default: the same text as the general announcement default.
- The check also reports the 1000-character Discord limit (the announcement limit is
  2000). A rendered text above 1000 characters is shortened when sent: whole lineup lines
  are cut from the end and replaced by "…", never in the middle of a line (builder's
  design, the check warns when this will happen for the preview).

## Cover image

- Source: the picture the bot uses for the event's poster, i.e. the background image of
  the poster. Rendered by the poster renderer into the wide event-banner format of
  Discord (recommended 800x320, ratio 2.5:1, builder verifies) with only the title, genre
  and location as large, readable text. No lineup, no date. Built so it stays readable at
  the small size of the Events area.
- Approval: the cover is handled exactly like the poster picture in announcements. It is
  attached only while the event's poster is approved by the admins (the existing poster
  review and `is_approved` rule). Until then the Discord event exists without a cover. A
  new poster version (new review) removes the cover until that version is approved, and a
  blocked or no longer approved poster removes it. Nothing unapproved is ever public.
- Title, genre or location change: the cover is rendered again and, once approved, replaced
  (these changes already trigger a new poster review).
- Poster feature switched off or no poster for the event: no cover. The Discord event
  itself is not affected.
- The cover is never attached from a version whose review was closed (the same re-check
  right before attaching that announcements do).

## Permission display

The overview page of the web admin already lists the bot's permissions per configured
channel. Add a line for the server-wide permission needed to manage Discord events,
shown whether the setting is on or off, with the same check/cross presentation. The
Discord events card on the settings page and the `/setup` step repeat it next to the
on/off switch with a short hint how to grant it. Which permission exactly (Create Events or Manage Events) is
decided by the builder from what Discord and disnake support; the bot only edits and
deletes its own events.

## Constraints

- Python, disnake, Postgres, Notion as it is; follow the existing code layout
  (`bot/db`, `bot/services`, `bot/web`, Alembic migration for the new table and setting).
- Extends the existing announcement tick; no new background loop unless the builder finds
  a reason.
- Discord API rate limits for events are low: edit only on a changed digest.
- All times in the bot's configured timezone logic, sent to Discord as timezone-aware
  datetimes.
- English texts, as everywhere in the bot.
- Backup export and restore include the new table (as `fully_booked_events` is).

## Left to the builder

- Table and column names, migration, digest format.
- Fallback text for an empty location.
- Exact cover layout, fonts and sizes within the existing poster renderer.
- Exact permission flag and how disnake exposes it.
- Where the on/off switch sits on the settings page, the card layout and the wording of the setup step.
- Tests, in the style of the existing ones.
