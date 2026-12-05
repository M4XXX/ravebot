# Per-admin command rights

Date: 2026-12-05. Status: draft for approval. Target: `output/ravebot` (bot commands, `bot/services/admin_registry.py`, admin page `bot/web/`).

## Intent

Today every admin can run every admin command, including `/setup`, schedule rules and other changes that touch many upcoming events. The owner wants to give each added admin only the commands that person needs: supporting staff post lineup updates and vote on posters, DJ management also books and cancels DJs and edits events, hosting staff can read everything but change nothing, and only a handful of trusted people change critical settings. The four staff types are examples; the owner switches individual commands on and off per admin.

## Behaviour

1. **Per-command switches.** Every slash command or sub-command that is admin-only has one right (one switch). Rights are grouped under headings (Setup, Schedule, Events, DJs, Posters, Announcements, Admins, and further groups as needed). Each group has "all on" and "all off" shortcuts.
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
3. `/admins add` and `/admins remove` are rights in the Admins group like any other (default on at rollout); a new admin follows the defaults.
4. The poster review vote counts only when the voter's poster right is on (provisional, the builder confirms against `bot/poster/rules.py`).
5. Refusals are ephemeral and not logged.
