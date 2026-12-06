# DJ export and import

Date: 2026-12-06. Status: draft for approval. Target: `output/ravebot` (admin page `bot/web/`, the DJ admin service `bot/services/dj_admin.py`, the backup page, admin history and admin rights standing rules).

## Intent

The owner wants to move DJ profiles from one RaveBot to another, for example to start a fresh bot on a new server with the DJs of an old one, or to share a DJ list between two servers. Today the only ways are adding every DJ by hand or restoring a whole backup, which replaces everything. A **DJ export** writes chosen DJs to a file; a **DJ import** adds the DJs of such a file to the ones a bot already has and lets the owner decide, for every DJ that collides with an existing one, whether the old or the new data stays.

Importing is the same as an admin adding or editing a DJ by hand (`/dj add`, `/dj edit`, the admin page DJ forms). It is not a restore: it never removes anything and never touches events or bookings. A DJ who is booked in a future event and whose profile is overwritten is treated exactly as if that DJ had changed their data: the booking stays, the DJ's new name or logo shows wherever the bot shows the DJ from then on.

## Behaviour

1. **Where.** On the admin page, in the data and backup area (the page that has the backup export and restore), two new options: **DJ export** and **DJ import**. Owner only, like the rest of the admin page (session, CSRF on every change, maintenance refusal for the import).
2. **Export.** The DJ export page lists every DJ in the database (DJ name, Discord user name or ID, or "guest", links, whether a logo exists) with a checkbox each and **Select all**. At least one DJ must be chosen. **Export** downloads one file with the chosen DJs. Exporting only reads and changes nothing.
3. **What is in the file.** For each DJ exactly the profile an admin enters by hand: DJ name, VRChat name, stream link, backup link, the Discord identity (the Discord ID of a DJ who is a member, or the stored Discord user name of a guest) and the logo image. Not in the file: bookings, events, onboarding state, the automatic booking switch, conversations, reminders, internal guest IDs, anything about Notion. The file has a format version so the bot can refuse a file it does not understand, and it carries no secrets.
4. **Import, step 1: upload and check.** On the DJ import page the owner uploads a file. The bot checks the whole file before it shows anything and before anything is written: file format and version, size limits, and every DJ against the same rules as adding a DJ by hand (DJ name required and not too long, stream link required, VRChat name, backup link, Discord user name format, logo is a PNG or JPEG within the bot's logo limits). A DJ that fails a rule, or appears twice in the file, is listed with the reason and cannot be imported; the other DJs can. A file that is not a DJ export (for example a database backup) is refused with a clear message, and the backup restore refuses a DJ export the same way.
5. **Import, step 2: the preview.** The result of the check is one page with three groups:
   - **New:** DJs with no match in the bot. They will be added.
   - **Collisions:** see 6.
   - **Cannot be imported:** with the reason.
   The page shows the counts and a single **Import** button. Nothing is written until it is pressed.
6. **Collisions.** An imported DJ collides when it matches an existing DJ on any one of: the Discord ID, the stored Discord user name, or the DJ name (the name comparison ignores case and extra spaces, as the bot already does when it refuses a duplicate name). It could be the same person, so it is always the owner's decision. For each colliding DJ the page shows the bot's current data and the file's data side by side for every field (DJ name, VRChat name, stream link, backup link, Discord identity, logo as a picture), the fields that differ marked, and a choice **Keep old** (default) or **Use new**.
   - **Keep old:** the existing DJ stays untouched and the file's DJ is skipped.
   - **Use new:** the existing DJ's profile fields are overwritten with the file's values. An empty value in the file overwrites an existing value (for example no backup link, no VRChat name, no logo clears them), and the page shows "(empty)" so the owner sees what will be cleared. The DJ keeps their identity (their Discord ID or guest ID), their bookings and their onboarding state.
   - If one file DJ matches two different existing DJs (the name matches one and the Discord account another), both are shown and only **Keep old** is possible, because overwriting either would leave a duplicate.
   - The default is **Keep old** for every collision, so pressing Import without choosing never destroys data.
7. **Import, step 3: apply.** On **Import** the bot first writes a safety export (as backup restore does), then applies the choices through the same functions that add and edit a DJ by hand, so validation, Notion sync and every side effect of a DJ change are identical to a manual add or edit. New DJs are added like `/dj add` adds them: a file DJ with a Discord ID is added as that DJ; one with only a Discord user name or none is a guest, who keeps the stored name and is linked when that member joins. Each DJ is applied completely or not at all. If something fails for a DJ, the others still go through and the result page lists exactly what was added, overwritten, skipped by choice, and failed with the reason. The preview is checked again at apply time: a DJ whose situation changed since the preview (someone added a colliding DJ meanwhile) is not applied and is reported.
8. **Applying once.** The previewed file and the choices belong to one preview that expires after a short time and can be applied only once; reloading or double-clicking Import cannot apply it twice.
9. **Limits.** The upload has a size limit and a maximum number of DJs, the logos are checked like uploaded logos (size, pixels, format), and the file is read defensively: only the expected entries are read, nothing in it can write outside its own content, and a file that unpacks to a much larger size than it claims is refused.
10. **Discord admin log.** One summary note per import ("DJs imported: n added, m overwritten, k skipped") instead of one note per DJ, so a big import does not flood the log channel.
11. **Admin history.** The import is one history entry (area DJs, "imported DJs from a file: A added, O overwritten, S skipped", count = A + O); the export is read-only and exempt. The history registry and coverage tests are updated (standing rule).
12. **Admin rights.** The feature exists only on the admin page (owner only); there is no slash command and no button, so no new admin right. The admin rights coverage test must still pass and the developer guide states why no right is needed.

## Goals / non-goals / anti-goals

- Goals: the behaviour above in the existing style (string-built admin page, English texts, tests including real-SQL tests, user and developer guide, CHANGELOG, README line).
- Non-goals: exporting or importing events, bookings, onboarding state, the automatic booking switch or conversations; a Discord command; choosing field by field (the choice is per DJ); deleting DJs through an import; importing from CSV, spreadsheets or Notion; keeping two bots in sync automatically; merging DJs.
- Anti-goals: overwriting a DJ the owner did not choose to overwrite; any write before the owner confirms; creating a second DJ with the same name or Discord identity through an import; a half-written DJ; an import that removes or changes bookings; a file that can crash the bot or write outside its content.

## Constraints

- Python, disnake, aiohttp, string-built HTML, Postgres via asyncpg. The page script (if any) follows the CSP rule (`script-src 'self'`, static file); session, CSRF and maintenance rules as for the other backup routes.
- Adding and overwriting go through the DJ admin service (`DjAdminService.add_dj` / `edit_dj` or equivalents they are extended into), not through raw SQL, so manual and imported changes cannot drift apart. If the edit function cannot clear a logo or a Discord user name today, it is extended to, for every caller.
- Standing rules: the admin rights list and coverage tests (nothing new to add, see 12) and the admin history registry and `tests/test_history_coverage.py` (every new state-changing route is registered and records or is exempt).
- English texts everywhere, no em dash.

## Left to the builder

The file format (a ZIP with a JSON file and the logo images is the author's suggestion), the exact limits (file size, number of DJs), where the held preview lives and for how long, the layout of the preview and collision comparison, how Select all works without JavaScript, the structure of the new routes and modules, and how "applied completely or not at all" is done for one DJ.

## Decided by the owner

- A DJ collides on any one of Discord ID, stored Discord user name or DJ name.
- The choice is per imported DJ, keep old or use new.
- With use new, empty values in the file overwrite existing values.
- Importing is the same as adding or editing a DJ by hand; a DJ with future bookings who is overwritten is handled like a DJ who changed their own data.

## Calls made by the author (change on request)

1. The default for every collision is **Keep old**.
2. A file DJ that matches two different existing DJs only offers **Keep old**.
3. A file DJ without a DJ name or without a stream link cannot be imported (same rules as adding by hand), and is listed with the reason.
4. The file carries the DJ profile only, not the automatic booking switch or onboarding state.
5. Each DJ is applied atomically on its own, not the whole import in one transaction; the result lists everything. A safety export is written first so the owner can restore if the result is not what was wanted.
6. The Discord admin log gets one summary note per import.
7. The import is refused during maintenance; the export is a read like the backup export.
8. A DJ export file is refused by the backup restore and a database backup is refused by the DJ import.
9. Export is not recorded in the history; the import is one entry.
10. **Identity never changes by an overwrite.** Use new overwrites DJ name, VRChat name, stream link, backup link and logo. The Discord identity is shown in the comparison but is informational: a member keeps their Discord ID, a guest keeps their guest ID. The one exception is a guest who is overwritten by a file DJ that is also a guest: the stored Discord user name is overwritten like the other fields (an empty one clears it). A file Discord ID is used only to find collisions and to add new DJs.
11. **A member's Discord ID in the file is not checked against the server.** A new DJ with a Discord ID is added with that ID, the same as the add path does, whether or not the member is on this server.
12. **One summary instead of per-DJ notes.** The add and edit functions get a way to skip their own per-call Discord log note and history entry when the import calls them, so the import writes one summary note and one history entry. A Notion sync failure after a DJ was saved counts as "applied with a warning", not as failed.
13. **Clearing a logo is explicit.** The edit function gets an explicit "clear the logo" option (for every caller, so the admin page can use it as well), which also resets the logo's Notion sync state. "No new logo" and "clear the logo" are different.
14. **Stale preview.** The preview remembers a fingerprint of each matched existing DJ. If that DJ was changed between preview and Import, the overwrite is not applied and is reported as "changed since the preview"; new DJs whose name or Discord identity is taken meanwhile are reported the same way.
15. **Duplicates inside the file.** Two file DJs are duplicates if they share the DJ name (same comparison as above), the Discord ID or the stored Discord user name. Both entries are listed as "cannot be imported" with the reason.
16. **A rename that would clash.** If Use new would rename an existing DJ to a name that belongs to a third DJ, that overwrite is refused and reported; the same two-match logic applies.
17. **The safety export is a file in the backup folder**, written like backup restore does (the newest 10 are kept). If it cannot be written, the import does not start.
