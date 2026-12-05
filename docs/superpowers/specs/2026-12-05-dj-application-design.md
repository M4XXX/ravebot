# DJ application button

Date: 2026-12-05. Status: draft for approval. Target: `output/ravebot` (setup wizard, admin page `bot/web/`, a new cog and persistent views, poster review as the pattern).

## Intent

Today an owner or admin has to hand out the DJ role by hand. The owner wants members to apply themselves: the bot posts one message with an **Apply as DJ** button in a channel the bot can see, any member who can see that channel can press it, and the admins either approve each application or, if the owner prefers, nobody reviews and the button grants the role at once. Getting the DJ role already starts the bot's DJ onboarding (the role-added handler in `bot/cogs/onboarding.py`), so the feature only has to give the role.

## Behaviour

1. **Optional feature.** Off by default. A switch on a new admin page tile and a step in the setup wizard turn it on. Settings: the application channel (where the bot posts the Apply message), a **Require admin review** switch (default on). The DJ role is the existing DJ role setting (`dj_role_id`, setup wizard). Reviews are posted in the existing DJ management channel, the same channel where poster reviews are posted. Turning the feature on is refused with a clear message while the DJ role, the application channel or (with review on) the DJ management channel is missing.
2. **The Apply message.** The bot keeps one message with an **Apply as DJ** button in the application channel (posted when the feature is turned on or the channel changes, re-created if deleted, old one removed when the channel changes or the feature is turned off). The button is a persistent view that survives restarts.
3. **A press, in order.** (a) The member already has the DJ role: ephemeral reply that they already are a DJ, nothing else happens. (b) The member is declined (see 6): ephemeral reply that the application cannot be submitted right now, no hint of who declined. (c) The member already has an open application: ephemeral reply that it is still in review. (d) Review off: the bot gives the role at once, the member is told they are a DJ now, the admin log records it ("X became a DJ through the Apply button"); onboarding starts through the existing role handler. (e) Review on: the bot stores an open application, replies ephemerally that the application is in review, and posts one review message in the DJ management channel.
4. **No spam.** There is at most one open application per member, enforced in the database (unique per guild and member while open), so repeated presses, parallel presses and restarts never create a second review message. Repeated presses get the same "still in review" reply.
5. **Review.** The review message names the applicant (mention and name) and has **Accept** and **Decline** buttons. The rule is the poster rule (`is_approved` in `bot/poster/rules.py`): at least one accept and no decline, counted from current admins only. As soon as it is approved the bot gives the DJ role. Once decided the message shows the result and who decided and loses its Accept/Decline buttons.
6. **Decline is final until cleared.** A decline is silent for the applicant (no DM). The declined review message shows who declined and has a **Clear decline** button. Clearing removes the block, so the member can apply again. The admin page has a **Declined applicants** list with a **Clear** button per entry, which does the same.
7. **After the role.** No extra DM from this feature; the onboarding DM that the role triggers is the notice. If the role cannot be given (missing Manage Roles, role above the bot's top role, member gone), the review message says so and stays open for a retry, and the admin log gets an entry. If the applicant left the server the application closes and is marked as left.
8. **Switching review off or on** while applications are open leaves the open ones reviewable. Turning the feature off removes the Apply message but keeps open applications and declines.
9. **Who does what.** Owners and admins with the right. New admin rights (rights list in `bot/services/admin_rights.py`, standing rule in the project `CLAUDE.md`): the application setup (setup wizard step), the review buttons (Accept, Decline) as one right, and **Clear decline** (button and slash command if any) as its own separate right. The admin page is owner-only and needs no right. **Nobody decides their own application:** an applicant's own Accept or Decline is refused, so another admin or an owner must decide; an owner who applies can give themselves the role by hand. The admin page tile and list are owner-only like the rest of the page.
10. **Admin page.** One tile with the switch, the application channel, the Require admin review switch, a count of open applications, and a link to a page with the declined list. Switches look and behave like the others (instant or with Save as elsewhere), CSRF on every change, maintenance refusals.

## Goals / non-goals / anti-goals

- Goals: the behaviour above in the existing style (persistent views, string-built admin page, English texts, rights coverage tests, migration for new tables).
- Non-goals: applications with a form or questions, a waiting list view in Discord, rights for DJs themselves, changing the onboarding flow, handing out any role other than the existing DJ role, a decline reason.
- Anti-goals: a second review message for the same member; a declined member who can bypass the block; the role granted without the review rule being met while review is on; a button or command that bypasses the admin rights list; breaking poster reviews that share the DJ management channel and their persistent views.

## Constraints

- Python, disnake, aiohttp, Postgres via asyncpg, alembic migration for the new tables and settings, Postgres stays the source of truth (check whether settings have to be mirrored to Notion like other settings and follow the pattern).
- Persistent views are registered at start in `bot/main.py`; the idle and maintenance modes of the bot are respected as in the other cogs.
- Every new command, button and view follows the admin rights standing rule; the coverage tests must pass.

## Left to the builder

Table layout, setting names, wording of all texts, the exact place of the wizard step, how the Apply message is tracked and re-created, how the application stays consistent with a role given or removed by hand, whether Clear decline also exists as a slash command, the layout of the declined list page.

## Decided by the owner

- An applicant cannot decide their own application.
- Clear decline is its own admin right, separate from Accept and Decline.

## Calls made by the author (change on request)

1. No separate acceptance DM (onboarding is the notice).
2. Role failure keeps the review open and logs it; an applicant who left closes the application.
3. Open applications stay reviewable when review is switched off or the feature is turned off.
4. Turning the feature on is refused while required settings are missing.
5. Reviews go to the existing DJ management channel, not a new channel.
6. Voting counts like poster votes: `is_approved` with the same admin check (owners and added admins by membership), and the right is checked when the button is pressed, not when votes are counted.
7. Role given by hand while an application is open: the application closes as "already a DJ" on the next press, accept or sweep. A DJ role removed later lets the member apply again (closed rows never block; only an uncleared decline blocks).
8. If the DJ role or DJ management channel setting is removed while the feature is on, the feature behaves as off for new presses (the Apply message answers "not available right now") and the admin page tile shows the missing setting; stored applications and declines stay.
9. A declined member who leaves the server keeps the decline (it is cleared on the admin page like any other).
10. Switching Require admin review needs no change to the Apply message.
11. Notion: these settings and tables are Postgres only unless the existing settings pattern requires mirroring; the builder checks the pattern and follows it, and says so in the plan.
