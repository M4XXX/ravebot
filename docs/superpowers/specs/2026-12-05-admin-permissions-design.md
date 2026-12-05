# Per-admin command rights

Date: 2026-12-05. Status: draft for approval. Target: `output/ravebot` (bot commands, `bot/services/admin_registry.py`, admin page `bot/web/`).

## Intent

Today every admin can run every admin command, including `/setup`, schedule rules and other changes that touch many upcoming events. The owner wants to give each added admin only the commands that person needs: supporting staff post lineup updates and vote on posters, DJ management also books and cancels DJs and edits events, hosting staff can read everything but change nothing, and only a handful of trusted people change critical settings. The four staff types are examples; the owner switches individual commands on and off per admin.

## Behaviour

1. **Per-command switches.** Every admin-only slash command or sub-command has one right (one switch), except the owner-only commands `/admins add`, `/admins remove` and `/admins list`: those stay owner-only (as today), are not rights and are not shown on the page. Rights are grouped under headings (Setup, Schedule, Events, DJs, Posters, Announcements). Each group has "all on" and "all off" shortcuts.
2. **Buttons follow their command.** Buttons and views in Discord that perform an admin action (poster review vote, lineup post, setup wizard steps, log reply and similar) are covered by the right of the command they belong to or that opened them. A button never grants more than its command.
3. **Owners can do everything.** Owners (the environment list) are never restricted and have no rights page.
4. **Defaults tile.** A tile at the bottom of the admin page holds the default rights, with the same groups and switches. An admin without custom settings follows the current defaults live, including admins added earlier. A later change to the defaults applies to them at once.
5. **Per-admin edit.** Each added admin on the admin list gets an Edit button that opens a rights page with the same switches. Saving stores a custom set for that admin; from then on that admin ignores the defaults. The page marks switches that differ from the defaults and has a "Use defaults" button that deletes the custom set (the admin follows the defaults again).
6. **Rollout.** The defaults start with every existing command on, so nothing changes for current admins until the owner tightens them.
7. **New commands start off.** A command that has no stored value (new in a later version, or newly added to the list) counts as off for admins, with and without custom settings, until the owner switches it on. Owners are unaffected.
8. **Refusal.** A blocked admin gets a short ephemeral reply that they are not allowed to use this command. The refusal is the same for slash commands and buttons.
9. **Who changes rights.** Only the owner, on the admin page (existing login). Nothing in Discord changes rights. The design must not block a later Discord login for admins on the admin page (rights are keyed by the admin's Discord user ID, not by a page session).
10. **Admin changes are logged.** Saving rights or defaults, and "Use defaults", write an entry to the existing admin log with who (the admin page owner) and which admin.

## Coverage test and ongoing rule (required)

- **Coverage test.** A test enumerates every registered slash command and sub-command of the bot (from the loaded cogs, not from a hand-written list) and fails unless each admin-only one maps to exactly one right in the rights list, and each right in the list maps to a real command or documented button group. A newly added command therefore fails the test until it is listed. The same test, or a second one, checks that every right is shown on the admin page (defaults tile and edit page), that a blocked admin is refused for each right and an allowed admin is not, that an owner is never refused, and that a right with no stored value counts as off.
- **Button test.** Every admin-gated button or view class is listed with its right; a test fails if a class that calls the admin check is missing from the list.
- **Note for the assistant after finalisation.** When the feature is done, add to the project `CLAUDE.md` and to memory: every new command and every change to a command must check whether the admin rights list needs a change (new right, group, default) and whether every existing right still applies and works; the coverage test must pass.

## Goals / non-goals / anti-goals

- Goals: the behaviour above, with the coverage tests, in the existing style (server-rendered admin page, switches as elsewhere, CSRF on every change, maintenance refusals, English text).
- Non-goals: restricting the admin page itself, a Discord login on the admin page, role presets or named roles (the four staff types are examples only), rights for non-admin users such as DJs, an audit of who ran which command.
- Anti-goals: a new command silently usable by every admin; a button that works although its command is blocked; a restricted admin who can edit their own rights; rights that disagree between the slash command and its buttons.

## Constraints

- Admin page security stays as is: session and CSRF on every mutation, escaped output, per-path body limits, maintenance refusals.
- Python, disnake, aiohttp, string-built HTML, Postgres via asyncpg; schema change through an alembic migration; Postgres stays the source of truth.
- A blocked check must not break the existing admin check for the owner path or poster vote counting (`bot/poster/rules.py` counts admin votes).

## Left to the builder

Table layout and migration, the right keys and their grouping and labels, how the command tree is read for the coverage test, how buttons are mapped, how the check is wired into the cogs (one shared check), caching of rights, and the exact refusal and page wording. The poster vote count (`bot/poster/rules.py`) needs a decision: whether a vote by an admin whose poster right is off still counts.

## Calls made by the author (change on request)

1. Saving an admin's rights page stores the full explicit set for that admin (every right on or off); no stored set means "follow the defaults". A right missing from a stored set counts as off.
2. A missing value is off for admins (anti-goal above), so the defaults store explicit on/off per right.
3. `/admins add`, `/admins remove` and `/admins list` stay owner-only and are not rights (review finding: an admin able to add admins would escalate). The coverage test requires every command leaf to be either a right or in the owner-only list.
4. The poster right is checked when the button is pressed (vote, new background). Stored votes keep counting by current admin membership as today, so switching a right off never removes a block or an approval after the fact (review finding: it could publish a blocked poster).
5. Refusals are ephemeral and not logged.

## Rulings after the plan review (2026-12-05, change on request)

A review of the first plan against the code found these; each is decided here and carried into the plan.

1. **One choke point.** One helper `require_right(ctx, inter, key)` (in `bot/ui/gates.py`) is used by every view, modal and button; slash commands are checked once in the shared command check. A guard test allows `is_admin(` only in a named allowlist, so a new gate must use the helper.
2. **Leaf resolution.** The command check resolves the leaf command (top-level name plus sub-command group and sub-command names from the interaction) at the first check level and denies before any callback runs. Order: server only, home server, admin membership (with a retry load), rights, then the idle rule. The rights check comes before the idle exemption, so `/setup` and `/config show` are covered. `/setup` uses the shared check and the same refusal text.
3. **Autocompletes** run no cog check and see only the top-level command. Each autocomplete wrapper passes its leaf key explicitly and returns nothing for a blocked admin, including the `post lineup update` autocomplete. A test calls every autocomplete of every leaf with a blocked and an allowed admin.
4. **Loading.** Rights have their own loaded flag; a failed load keeps the previous cache and retries on the next check by an admin. The existing bug that a failed reload leaves added admins locked out until restart is fixed with it.
5. **Restoring an older backup** brings the rights back to "all on" through the migration. After such a restore the bot posts an admin-log attention entry that rights were reset and should be reviewed; documented in the user guide. (Copying the rights back from the safety export is a possible improvement, not required.)
6. **Overlapping rights.** Each right can carry `sensitive` (shown with a marker) and `includes` (a hint such as "also applies rules to events"). `setup`, `schedule default/apply/rule *`, `announcements channel/publish`, `poster channel`, `cancel event` and `dj remove` are sensitive. No dependency engine.
7. **Apply view.** The Apply buttons after a schedule change need the right of the command that opened them and `schedule apply`. `setup` includes applying.
8. **Form safety.** The edit form sends right keys (not positions) and a version hash of the ordered keys; a stale form is refused with "The page is out of date, reload it". `admin_rights` has a foreign key to `web_admins` with cascade, and saving checks in the same transaction that the admin still exists.
9. **Upgrades.** New rights need no migration (missing means off); renames need a migration or a rename map for both tables (developer guide). On start the bot posts one admin-log attention entry listing rights that have no stored default, and the page tags them "new".
10. **Admin DM** "Run /setup" goes only to owners and admins with the `setup` right.
11. **Denials** are logged at INFO (user id, key), not in the admin log. A blocked admin's refusal says an owner can switch the command on.
12. **Out of scope:** things admins do through Discord channel permissions (for example posting background images), and rights changes made while the bot is idle are logged only to the process log.
