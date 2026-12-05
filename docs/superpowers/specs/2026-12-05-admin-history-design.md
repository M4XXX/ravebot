# Admin history

Date: 2026-12-05. Status: draft for approval. Target: `output/ravebot` (admin page `bot/web/`, a recorder used by the cogs, views and admin page routes, admin rights list as the map of what to record). Built after the DJ application feature (`2026-12-05-dj-application-design.md`), so its buttons are included.

## Intent

The owner wants to see who changed what on the bot: which admin changed which setting, booked or cancelled whom, and so on, without asking around. The Discord admin log shows events for the whole team but is not a searchable record of admin actions with old and new values. A **History** page on the admin page lists them.

## Behaviour

1. **History tile and page.** A **History** tile on the admin page landing page opens a sub page `/history`: a plain list, newest first, no filters, no search. The page works for the owner only, like the rest of the admin page.
2. **Paging by scrolling.** The page renders the 25 newest entries. When the visitor scrolls to the end, the next 25 older entries load and append, and so on until none are left (then a short "No more entries" line). The paging is keyset based on the entry id (not offset), so new entries arriving meanwhile never duplicate or skip a row. Without JavaScript a **Load more** link does the same through a plain GET. The database is never asked for more than one page at a time.
3. **Who is recorded.** Every action by an admin in Discord (slash commands and buttons that have an admin right) and every change made on the admin page. The actor of a Discord action is the admin (Discord ID and the display name at that time); the actor of an admin page change is the label **Owner** (no ID). Actions by DJs and other members are not recorded, so the DJ's own bookings and cancellations are not in the history. An owner acting in Discord is recorded under their own name like an admin.
4. **What is recorded.** Every action that has an admin right (`bot/services/admin_rights.py`, slash command leaves and button rights) and every state-changing route of the admin page. Read-only actions (for example `config show`, `schedule show`, `list all djs`, `poster show`, `announcements show`, page views, previews, checks) are not recorded. Refused actions (blocked by a right, maintenance, validation errors) and saves that change nothing are not recorded; only changes that actually happened.
5. **Entry content.** Each entry has: time, actor, an area (Setup, Schedule, Events, DJs, Posters, Announcements, Admins, Booking rules, Discord events, Data and backup, DJ applications, or similar), a one-line English description ("changed the default genre", "booked Mara into slot 2 of Rave Night 12.12.2026"), and for a changed setting the old and new value. Long values (templates, notes) are shortened for display (full text is not needed); values that are secrets or files (passwords, uploads, backup contents) are never stored, only that they changed. A bulk action (for example applying schedule changes to events, restoring a backup) is one entry that says how many things it touched.
6. **Display.** Time in the server's time zone setting, as on the rest of the admin page. The actor's name is the name stored with the entry, so it stays readable after the admin is removed or renamed. Escaped output.
7. **Retention.** Entries older than 3 months are deleted automatically (a daily background sweep, started with the bot and safe to run twice). The cut-off is checked against the entry time. Nothing in the history can be edited or deleted from the page.
8. **Coverage test (required).** A test enumerates every admin right (command leaf or button right) and every state-changing route of the admin page (from the registered routes, not a hand-written list) and fails unless each one either writes a history entry (proved by a test that runs it with a fake recorder) or is on an explicit, commented exempt list (read-only or not an action). A new command, button or admin page change that is neither fails the test until it is handled. A second check keeps the exempt list free of stale entries.
9. **Standing rule.** After the feature is done, the project `CLAUDE.md` and memory get the rule: every new or changed command, button and admin page change must also check whether it needs a history entry (extension of the existing admin rights rule), and the coverage test must pass.
10. **Failure behaviour.** Recording never blocks or fails the action: a failed write is logged to the process log and the action still succeeds. The history write happens after the change succeeded.

## Goals / non-goals / anti-goals

- Goals: the behaviour above in the existing style (string-built admin page, migration, English texts, tests, coverage test).
- Non-goals: filters or search, export, editing or deleting entries, recording DJs' own actions, recording refused attempts, per-entry undo, a Discord view of the history, changing the existing Discord admin log, a history of who read or viewed what.
- Anti-goals: loading the whole history at once; an action that changes data but leaves no entry without being on the exempt list; an entry that is stored when the change itself failed; secrets or uploaded files in the history; a history write that can break a command or an admin page save.

## Constraints

- Python, disnake, aiohttp, string-built HTML, Postgres via asyncpg, alembic migration. The page script follows the CSP rule (`script-src 'self'`, static file like `admin-forms.js`); session and CSRF as for other routes (GET paging is read-only).
- The history table is part of the backup export and restore like the other tables.
- The admin rights standing rule applies to any new button or command (there should be none new).

## Left to the builder

Table layout and indexes, area names and description wording, the recorder API (one choke point is expected, for example a service the cogs, views and routes call after a successful change), how old and new values are captured for each action, the exact shortening rule for long values, the layout of an entry, the scroll mechanism (IntersectionObserver or similar) and its no-JavaScript fallback, how the sweep is scheduled, how the coverage test finds admin page routes and what the exempt list looks like.

## Calls made by the author (change on request)

1. Only successful, real changes are recorded; refusals and no-op saves are not.
2. The actor's name is stored with the entry at the time of the action.
3. A bulk action is one entry with a count.
4. Long values are shortened; secrets and files are only noted as changed.
5. Entries are plain rows with the shown fields; there is no entry detail page.
6. Keyset paging by id, 25 per page, with a Load more link without JavaScript.
7. The sweep runs once a day and at start, keeping 3 months (about 92 days).
8. Owner-only Discord commands (`/admins add`, `/admins remove`) are recorded (area Admins); `/admins list` is read-only and exempt. The coverage test's source of truth is the rights list plus `OWNER_ONLY_COMMANDS`, so every command leaf is either a recording action or on the exempt list.
9. Build order: the DJ application plan is implemented first and merged; the history plan assumes its buttons and rights exist (the plan names them) and records them.
10. Backup restore: the history is exported in backups, but a restore does not roll the history back. The current history rows stay untouched and the restore itself adds one entry; only when the current history is empty (a fresh database) are the entries taken from the backup. Older backups without the history table restore without it. The retention sweep deletes by entry time as usual.
11. "Changed nothing" is decided per action by comparing old and new values (or by the action's own result), the builder picks per action.

