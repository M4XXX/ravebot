# Admin page: DJ lookup by Discord name, editable schedule, switches, event preview

Date: 2026-12-04. Status: draft for approval. Target: `output/ravebot`, admin page (`bot/web/`).

## Intent

The admin page should let an admin do from the web what today needs `/setup` or a known Discord user ID, and its on/off options should look and behave the same everywhere. All six changes are small, independent and reuse existing patterns (the poster page's toggle, the `/setup` schedule write, the Discord events template renderer).

## 1. Add and edit a DJ by Discord user name

- The Add a DJ and Edit a DJ forms get a second input, "Discord user name": the unique Discord account name (the `@name`), not the server nickname. Names are unique, so a lookup finds zero or one member.
- The admin fills in the ID or the name, never both. Typing in one input disables the other; clearing it enables the other again. The server rejects a request that carries both. The Check button sits level with the inputs (same row, same height).
- Both empty: guest with no Discord link, as today.
- Check with an ID: unchanged.
- Check with a name: the bot looks the name up among the members of the home server. Found: the page shows the member's display name, avatar and whether they can see the DJ channel, as the ID check does. Saving stores the member's Discord user ID, so the DJ is a normal DJ.
- Not found: saving is allowed. The DJ is saved as a guest (negative synthetic ID, as today) and the name is stored with the DJ. The bot treats them as a guest: no messages, no invites, no reminders.
- A guest with a stored name is converted automatically when a member with that name joins the server: the guest's row gets the member's real ID and becomes a normal DJ, and their bookings carry over. The edit page shows the stored name for a guest that is waiting to be linked. The same match is also tried at startup and on the periodic sync (builder's call) so a join missed while the bot was offline is not lost.
- Uses the existing members intent (`bot/main.py` already requests it).

## 2. Schedule tile is editable (`/schedule`)

- The "Schedule" tile becomes a form with: the scheduled-events toggle (top right, same switch as the poster page), interval in days (number input, 1 to the existing limit), first date (date picker), future events kept ready (number input). Save sits bottom right in the tile. The line "Change these with /setup in Discord" is removed.
- Only toggle or future-event-count changes: Save applies immediately and shows a result message (builder's call: these do not touch the grid).
- Interval or first date changed: Save opens a confirmation step listing the effects: rules that move, upcoming events that change date or leave the grid, events that will be created. Nothing is stored before the admin confirms; Cancel changes nothing.
- If the change would make two rules hit the same event (the case where `/setup` refuses to save), the confirmation step shows each conflict with two choices: keep rule A or keep rule B (the other is removed). A button "Resolve all: keep the earlier rule" sets every conflict to that choice; each can still be changed afterwards. Apply is blocked until every conflict has a choice.
- Apply stores the settings with the same logic `/setup` uses (rules re-anchored to the new grid, defaults kept, missing future events created, the apply-to-upcoming-events step for events whose values change). The web path reuses that logic and does not copy it.

## 3. Defaults tile layout (`/schedule`)

The "Save defaults" button moves into the row of the default location input, to its right, to save vertical space.

## 4. Switches instead of checkboxes

- `/booking-rules`: both checkboxes (slot limit, cancellation cutoff) become the poster page's on/off switch. Labels, fields and the single Save button stay.
- `/announcements`: the three checkboxes (general, start, publish) become switches. The text "Current channel: #announcements (111)" moves from its own line to the right of the Channel ID input. The tile keeps its Save button.
- `/discord-events`: the checkbox becomes a switch at the top right of the first tile. The tile keeps its description text. There is no Save button for the switch: toggling applies immediately (a request on change). If it fails (maintenance, missing permission), the switch returns to its previous state and the page shows the reason (builder's call). The template tile keeps its own Save.
- The switch is a real checkbox underneath (keyboard, form value, forced-colors), as the poster page already does. Without JavaScript the three form pages still work through their Save buttons; the Discord events switch needs JavaScript (builder's call, a no-JS fallback is not worth a Save button the user asked to remove).

## 5. Discord event preview (`/discord-events`)

- A new tile at the bottom, "Preview", shows a mock of a Discord scheduled event: cover picture, date and time, location, name and description.
- The description is the event description template rendered with sample event data, using the same renderer and shortening rules as real events. It updates live while the admin types in the template textarea, before saving. It is a static mock: nothing is sent to Discord.
- The cover is a placeholder (builder's call).

## Goals / non-goals / anti-goals

- Goals: the six changes above, with tests, in the existing style (server-rendered HTML, one script per feature, CSP `script-src 'self'`, no inline script).
- Non-goals: new settings, changing what `/setup` does, role-based admin access, matching guests by server nickname, a no-JS fallback for the Discord events switch.
- Anti-goals: a guest silently linked to the wrong person; a schedule save that leaves two rules on one event or half-applies; a preview that differs from what the bot would really create.

## Constraints

- Admin page security stays as is: session and CSRF on every mutation, escaped output, per-path body limits, maintenance refusals.
- Python, aiohttp, string-built HTML, Postgres via asyncpg; schema change through an alembic migration; Notion mirror must keep working for DJ rows.
- English text everywhere.

## Left to the builder

Column names and migration, how conversion handles the Notion mirror of a DJ whose ID changes, the exact wording of messages, the live-preview script structure, and the tests.

## Calls made after the builder check (marked as the author's calls, change on request)

1. Shared logic: the schedule save, rule re-anchoring, conflict detection and apply-to-upcoming logic that now sit in `bot/ui/setup_wizard.py` move into a service that both the wizard and the web page call. `/setup` behaviour stays identical; its existing tests are the regression net and run first.
2. Dry run: the confirmation step is computed from current data without storing anything. Apply recomputes and refuses with a "things changed, please review again" message if the effects differ from what the admin confirmed.
3. Apply to upcoming events: the confirmation step lists every event whose values would change, each with a checkbox (default checked). This is the web form of `/setup`'s Apply to all / Pick events / Keep all.
4. Conflicts: the removed rule is deleted outright; events that already carry its values are handled by the apply-to-upcoming list. After each choice the server recomputes the conflict set, so chained conflicts (A with B, B with C) are resolved in order. "Earlier rule" means the lower rule number as shown on the page.
5. Name matching: exact, case-insensitive match on the unique Discord username, with a leading `@` ignored; no legacy `#discriminator`. A stored name does not expire; the admin can edit or clear it. If the member that matches is already a DJ (the real ID exists as a DJ row), the guest is not converted and the bot posts a note to the admin log; no merge.
6. Discord events switch: toggling only stores the setting through the existing settings route (a request on change with CSRF); the existing tick creates or removes events. No long-running action sits behind the switch.
7. Preview: the browser sends the textarea text to a new server endpoint (debounced, CSRF, small body limit, read-only, answers during maintenance) that renders it with the real renderer and fixed sample data (event "Rave Night", 6 slots booked, sample DJs). The mock always shows date, time and location from the sample data. The same endpoint style as the existing template check. Changed during build: uses the next real event, falls back to the sample.
8. Limits: the schedule fields use exactly the validation `/setup` uses today (interval 1 to the existing maximum, future events 1 to the wizard's maximum, first date empty = "as soon as the interval allows", otherwise a valid date). The date picker allows an empty value.
