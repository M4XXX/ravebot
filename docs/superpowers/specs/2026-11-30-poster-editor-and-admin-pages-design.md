# Poster Editor Improvements and Admin Page Reorganisation — Design

Date: 2026-11-30. Builds on the event poster feature (specs `2026-11-29-event-poster-design.md`, plans `2026-11-29-event-posters-1-engine.md` and `-2-editor.md`), all on branch `feat/event-posters`.

Two independent parts. Part A first, then Part B. Each gets its own plan.

## Why

The owner tried the poster editor on the test server and found it slow to work with: every change needs a click on "Real preview", boxes are hard to line up by hand, sample previews never show DJ logos, and a QR code on a busy club photo is hard to scan. Separately, the admin landing page has grown into a long column of cards and forms; the owner wants a clean landing page where each area is one click away, clearer forms with labels and live checks, and a faster way to add DJs with a preview of how they appear.

## Part A — Poster editor improvements

### A1. Sample DJ logos in the test preview

The test preview ("Test with N DJs", sample event) currently has no DJ logos, so the logo column of the lineup never shows. Sample DJs get sample logos so the logo side and size are visible. **(my call)** Generated placeholder logos: a coloured circle with the DJ's initials, colours varied per DJ, made with Pillow at preview time (no stored files). Real events keep using the real DJ logos.

### A2. Alignment guides and snapping while dragging

While a box is dragged on the canvas, guide lines appear when the box lines up with:

- the horizontal or vertical middle of the poster;
- an edge (left, right, top, bottom) or the middle of another enabled box.

Snapping rule (the owner's words): when the box comes close to a line it snaps to it the first time. If the user pulls it away from that line, the same line does not snap again during that drag. After releasing the mouse and grabbing again, every line can snap once more. So someone who does not want to align is only caught once.

- **(my call)** "Close" means within 8 screen pixels, converted to canvas pixels (of 1080x1920) by the current display scale. (Owner-facing correction 2026-11-30: this first said 8 canvas pixels, which is under 3 screen pixels at the default canvas size and too hard to hit.) Guides show while snapped; a released box keeps its snapped position.
- **(my call)** Resizing by the corner handle uses the same guides and rule for the moved edges.
- **(my call)** Arrow keys and the number fields never snap; they are for exact placement.

### A3. Live preview

Any change to text, font, colour, size, position, size of a box or any setting re-renders the preview automatically. **(my call)** About 500 ms after the last change (debounced), so typing or dragging does not fire one render per keystroke or pixel. Only one request is in flight; if more changes come while it renders, one more render follows with the newest state (older pending states are dropped). The "Real preview" button stays for an explicit refresh. Invalid states (server answers 400) show the message and keep the last good image.

Renders on the server stay one at a time (existing lock); the debounce keeps the load to roughly one render per pause.

### A4. Font for all elements

Under "Whole poster": a font picker plus "Apply to all". It sets the font of every element, including both lineup fonts (name and detail). Individual elements can still be changed afterwards. It is an editor action, not a stored setting.

### A5. Frosted glass behind an element

Every element (title, date, subtitle, lineup, club logo, QR code, footer, own text boxes) gets an option "Frosted glass behind the box":

- switch on/off (default off);
- blur strength;
- tone: a slider from darker to brighter (blends the blurred area towards black or white).

Purpose: a QR code PNG with a transparent background, or text, stays readable on a busy photo, like frosted glass. Rendered by the server renderer (Pillow): the background area under the box is blurred and toned before the element is drawn. **(my call)** Applied to the box area plus a small margin (about 12 px), with slightly rounded corners; the darken setting of the whole poster still applies to the rest. **(my call)** Ranges: blur 0–40 px radius (default 16), tone −100 (black) to +100 (white), default +30.

### A6. Lineup: time above the name

New lineup setting: "Time and genre: below the name / above the name". Default below (today's look).

### Constraints for Part A

- Adding the new template fields (frosted glass per element, lineup time position) must not change the content digest of posters whose template does not use them; otherwise every already approved poster would be sent to review again. Old stored templates without the fields must load with the defaults.
- Same rules as the editor so far: no external scripts, styles or fonts; no inline script; text only via `textContent`; the server validates every field; all POSTs refuse during maintenance.
- The renderer remains the single source of truth for what the poster looks like; the canvas shows boxes over the last preview image as today.

## Part B — Admin page reorganisation

### B1. Landing page

The landing page keeps, in this order:

1. The top bar (brand, Log out).
2. Warnings that need attention, as red bars at the top, each linking to the page where it is fixed. **(my call)** Covers what today appears as attention messages on the landing page: Notion databases not found, the one-time Notion import not run yet, open sync conflicts or warnings, sync errors.
3. The server panel as today (server icon, server name, server ID, "the server the bot works on", or "The bot is not on a server yet"), plus a **permission checklist** below it: each permission the bot needs, with ✓ or ✗ and a short purpose that fits one line (e.g. "Attach files · posters", "Manage messages · delete duplicated messages"). Two columns, one column on a phone. The exact list comes from what the code needs (send messages, embed links, attach files, read message history, manage messages, view channels, server members intent, …); where a permission is per channel and missing, the channel that lacks it is named on hover (tooltip), so the line keeps its short purpose text. **(my call)**
4. A grid of tiles, one per area. The whole tile is the link (not a button inside it), lit on hover and keyboard focus. Each tile shows its name and a short status line. **(my call)** Tiles and status lines:
   - Admins — number of admins with bot commands
   - DJs — number of DJs
   - Schedule — next event date
   - Booking rules — slot limit and cancel cutoff
   - Announcements — on/off
   - Poster — on/off
   - Notion sync — last sync time and number of open conflicts (tile hidden without Notion)
   - Data & backup — "Download or restore"

Every sub page starts with "← Back to the overview" (the DJ add page: "← Back to the DJ list").

### B2. Admins page (new, `/admins`)

Order: "Add an admin" first (Discord user ID field, a short explanation that admins can use the admin commands and log in here, owners are set with `ADMIN_USER_IDS`), then "Admins with bot commands" (owners shown as fixed, added admins with Remove). Existing routes (`/admins/add`, remove) keep working; after an action the user returns to `/admins`.

### B3. Data & backup page (new, `/data`)

Three cards: what a backup holds (and what it does not: environment keys, Discord itself), download a backup (nothing changes on the server), restore a backup (what it replaces, safety backup first, button to the existing restore confirmation). **(my call)** The Notion recreate action stays reachable from its warning bar.

### B4. Notion sync page (new, `/sync`)

An explanation card first: PostgreSQL is the bot's own database and wins for bookings; Notion is an optional mirror; hand edits in Notion are picked up on the next sync; what a conflict is (changed in both places, choose a side) and what a warning is (Notion holds something unusable, resync); a slow Notion never delays a booking. Then today's Notion sync card (status, last errors, open conflicts and warnings with their actions), moved as it is.

### B5. DJ pages

- `/djs`: an "+ Add a DJ" tile (link to the new add page) above the DJ list. The list has a search field that filters by DJ name while typing, shows "N of M DJs match", and has × to clear. No leading icon. **(my call)** Without JavaScript the search still works as a GET form (`?q=`).
- `/djs/add` (new page, the form moves here from `/djs`): the fields as today (DJ name, stream link, backup stream link, VRChat name, Discord user ID, logo) with labels and helpers (B6), then:
  - **Check** button next to the Discord user ID: looks the ID up before saving and shows the result in a box: found on the server (Discord name, avatar, whether they can see the DJ channel) → "Will be: Discord DJ"; not on the server → the ID can still be saved but the bot cannot message them until they join; no Discord user with this ID; empty field → "Will be: Guest".
  - **Poster lineup preview**: the DJ (name, logo) rendered by the poster renderer with the current template, between two dimmed sample DJs; updates when name or logo change.
  - **Discord lineup preview**: a mock of the bot's public lineup message (event title, date, Slot | DJ columns) with the new DJ highlighted; built in the page, nothing is sent.
  - **(my call)** Check and the previews use a small own script on the add page (fetch to new endpoints behind login and CSRF), so the picked logo file is not lost; without JavaScript the form still saves.
- The DJ list rows keep their look (name, link, Discord/Guest tag, Edit, Delete). **(my call, from the mockup suggestion, not confirmed)** no logo thumbnails in the rows unless the owner asks.

### B6. Input fields on every admin page

Every input gets a visible label above it (from today's placeholder text) and a helper line below. Where it makes sense:

- a trailing ✓ when the value is valid; a red ! with the helper turning red and saying what is wrong; an amber ! for a warning that does not block saving;
- a trailing × that clears informational text fields;
- character counters on long text areas; "max. N characters" in helpers (never "up to N").

Per field (mockup table is the reference: `docs/superpowers/specs/2026-11-30-admin-pages-mockup.html`):

| Page | Field | Check and helper | × | Other |
|---|---|---|---|---|
| Login | Admin password | — | — | show/hide toggle |
| Admins | Discord user ID | digits, 17–20 long | ✓ | — |
| DJs | Search | "N of M match" | ✓ | filters while typing |
| Add/edit DJ | DJ name | required, "max. 80 characters" | ✓ | — |
| | Stream link | see B7 | ✓ | — |
| | Backup stream link | see B7, only when filled | ✓ | — |
| | VRChat name | "max. 80 characters" | ✓ | — |
| | Discord user ID | digits | ✓ | Check button (add page) |
| | Logo | type and size on pick | — | thumbnail of the picked file |
| Booking rules | Slots per DJ, minutes before start | whole number in range | — | — |
| Schedule | every N weeks, value texts | range / length | on text values | selects get labels |
| | Note | — | — | counter "n / 300" |
| Announcements | Channel ID | digits | ✓ | — |
| | Days before, time | range; "Use HH:MM, e.g. 18:00" | — | — |
| | Template text | unknown placeholder named in red | — | counter |
| Poster | Image channel ID | digits | ✓ | — |
| | Upload file | type and size on pick | — | — |
| Data & backup | Backup file | ".gz file" on pick | — | — |
| Poster editor | number fields | red border when out of range | — | labels exist |

**(my call)** One shared static script for all admin pages does the live checks, × buttons and the DJ search; every page loads it under a CSP that allows `script-src 'self'`. The server still validates everything, and every page works without the script.

### B7. Stream links: warnings, saved as typed (behaviour change)

Owner decision: link checks never block. On the admin page and in the `/dj` commands (and DJs added in Notion, which share `check_link`), a stream link is saved as typed; problems are shown as amber warnings:

- not a Twitch, YouTube or VRCDN link → "Not a Twitch, YouTube or VRCDN link. It is saved as typed.";
- contains spaces, or nothing after the scheme → warning, still saved.

Still enforced: the stream link is required (empty is refused) and at most 500 characters (database limit). **(my call)** The existing rule "no scheme typed → `https://` is added in front" stays, and the helper shows the final link ("Saved as https://twitch.tv/name") so the stored value is visible before saving. The DJ's own DM conversation keeps its current "Use as is" flow.


### B8. Details settled during review **(my calls)**

1. **Permission checklist:** derived from what the bot uses, checked per configured channel: the public booking channel, the DJ management channel, the announcement channel and the poster image channel (each only when set). Lines: View channels, Send messages, Embed links, Attach files (announcement channel, when posters are on), Read message history (poster image channel), Manage messages (DJ management channel, purpose "delete duplicated messages"). A ✗ names the channel that lacks it in its tooltip. The server members intent is shown as its own line ("Members access"), from the gateway intents, not from channel permissions.
2. **Check button outcome:** "Will be: Discord DJ" whenever a valid Discord user ID is filled in, "Guest" when empty — the same rule as saving today. The lookup is information only: member of the server or not, and whether they can see the DJ management channel; "found but cannot see the channel" still says Discord DJ, with that fact as an amber note.
3. **Poster lineup preview on the add page:** uses the stored template and a sample event with the new DJ in the middle slot between two sample DJs (dimmed). The picked logo is sent with the preview request (multipart, same size and type limits as the logo upload, processed like a DJ logo) and goes through the same one-at-a-time render lock. It works even when the poster feature is switched off. Debounced like the editor's live preview.
4. **Relaxed link check for every caller:** the shared link check returns the cleaned link plus warnings instead of an error for format problems; the admin page shows them as amber hints, `/dj` commands mention them in their reply, Notion intake saves the link and logs nothing extra. Existing tests that expect a refusal for spaces or a missing host are updated to expect a warning; empty and over-long stay refusals.
5. **CSP:** every admin page gets `script-src 'self'; connect-src 'self'` and `img-src 'self' blob: https://cdn.discordapp.com` (the poster page policy) so the shared script, thumbnails and Check avatars work. Still no inline script.
6. **Notion tile:** hidden by the same condition that hides the Notion cards today (no Notion configured).
7. **`/sync`:** a new `GET /sync` page next to the existing `/sync/*` POST routes; their redirects go to `/sync` instead of `/`.

### Constraints for Part B

- Login, CSRF and maintenance behaviour unchanged; every moved form keeps its route and protection, only the page that shows it and the redirect target change.
- No inline script and no on* attributes; tiles are plain links (`<a>` blocks), so they work with keyboard and without JavaScript.
- New endpoints (DJ check, DJ previews, any search endpoint) behind login and CSRF, refused during maintenance where they write.
- `tests/test_security_guard.py` lists any new routes.
- Phone width: tiles and permission list wrap to one column.

## Out of scope

- Live text rendering in the browser (the canvas stays boxes over the server preview).
- Moving uploads into the element list.
- Any change to who can be an admin or how owners are defined.

## Testing

Unit tests for the new template fields (load old templates, validation, digest unchanged when unused), frosted glass rendering (area changes, tone direction), time-above layout, sample logos present in the sample preview. Route tests for the new pages and moved forms (redirects, CSRF, maintenance). Unit tests for the relaxed link check (warnings returned, value saved as typed, empty and over-long still refused). A Playwright check of snapping (snap once, no re-snap after pulling away, snaps again after re-grab), live preview after a change, font for all, the landing page tiles, DJ search while typing, the Check button and both DJ previews, and the field states (✓, red, amber, ×).

## Addendum (2026-12-01, owner review on the test server)

### B9. Edit a DJ uses the Add a DJ page

Owner request: editing a DJ looks the same as adding one, with both previews, and the form is not duplicated.

- One form renderer `render_dj_form(csrf, *, row=None, message=None, values=None, checks=None)` in `bot/web/pages.py` replaces `render_dj_add` and `render_edit_dj`; `row=None` is add mode, a DJ row is edit mode. Routes stay: `GET/POST /djs/add`, `GET/POST /djs/edit` (hidden `id`).
- Add mode: unchanged (Discord user ID field, Check button, "Add DJ").
- Edit mode: title "Edit a DJ", fields prefilled from the row, Discord user ID shown read-only (not editable, as today) with its status box loaded on page open through `POST /djs/check` (a guest shows "Guest"); no Check button; logo note "A logo is saved. Choose a file to replace it." when one exists; buttons "Save" and "Cancel"; back link "← Back to the DJ list".
- One page script for both modes (rename `dj-add.js` to `dj-form.js`). Previews start with the saved name and logo: `POST /djs/preview/poster` accepts an optional `id`; with no picked file and a valid DJ id, the server uses that DJ's stored logo.
- Tests: edit page has the previews and labelled fields; the edit form still saves through the existing route; preview with `id` uses the stored logo; add page unchanged.

### B10. Announcements sub pages

- `/announcements` keeps the settings card (channel, general and start switches, publish) and shows two tiles: "General announcement" → `/announcements/general` (posting rules list/add/edit/remove and the general template editor) and "Start announcement" → `/announcements/start` (start template editor). Tile status lines: "On · N rules" / "Off" for general, "On" / "Off" for start.
- Both sub pages start with "← Back to announcements" (link to `/announcements`) and the shared top bar.
- Existing POST routes keep their addresses; after a rule or template action the result shows on the sub page it belongs to (rules and general template → general; start template → start; settings → `/announcements`). Edit/remove rule confirmation Cancel links go to `/announcements/general`.
- New GET routes in `tests/test_security_guard.py`.

### B11. Rule lists redesign (owner chose design A, 2026-12-01)

Applies to the posting rules on `/announcements/general` and the rules on `/schedule`. Mockup: `docs/superpowers/specs/2026-12-01-rules-and-fullscreen-mockup.html` (frames "A").

- Card heading with a count badge: "Posting rules · N rules" / "Rules · N rules" ("1 rule" singular).
- Rules in one framed list (`<ol>`), one row per rule, alternating row shading: a number chip (the rule's position, 1-based), the rule in plain words as the main line, a short second line, small Edit and Remove buttons on the right (existing routes).
  - Announcement rule: main "N days before · HH:MM" ("On the day · HH:MM" for 0, "1 day before" singular); second line **(my call, kept by the owner)** when it posts for the next upcoming event, e.g. "Rave Night 05.12. → posted Wed 02.12. 18:00", in the bot's time zone; without an upcoming event the line is "No upcoming event".
  - Schedule rule: main "Genre → Techno" / "Location → Warehouse 9"; second line "every 2nd event · starting with <event name and date>" (ordinal: every event / every 2nd / 3rd / 4th …).
- Empty state: a dashed box with a short sentence of what no rules means (announcements: nothing is posted before events; schedule: events keep the defaults).
- "Add a rule" in its own box with a header (title + the existing explanation), the existing labelled fields, and a footer bar with the "Add rule" button on the right, padded like the rest of the card. Field names, routes, checks and error handling unchanged.
- Phone width: rows wrap, buttons go below the text.

### A7. Poster editor full screen

- A "⛶ Full screen" button above the canvas toggles full screen for the whole editor block (element list, canvas, settings) using the browser Fullscreen API on the editor container; where the API is unavailable, the same layout is shown as a fixed overlay covering the window.
- In full screen the canvas is sized to the available height (keeping 9:16) with both side panels visible; a top bar holds "Real preview", "Save" and "✕ Exit full screen"; Esc exits.
- Drag, resize, snapping (8 screen px, converted with the current scale), arrow keys and live preview work the same; the scale is recomputed on entering/leaving full screen and on window resize.
- No inline script; DOM via createElement/textContent.

### B12. Equal tiles on the landing page

All tiles in the landing page grid have the same width and height (equal columns, every row as tall as the tallest tile; title at the top, status line below). Same on phone width (one column, equal heights not required there). The same tile style is used for the "+ Add a DJ" tile and the announcement tiles, which keep their own width.

### B13. Button placement, stacked announcement tiles, poster uploads (owner review, 2026-12-01)

- Every action row puts its main button (Save, Add, Upload, Confirm, Remove …) at the bottom right; a Cancel sits at the bottom left of the same row. The poster save confirmation shows Cancel and Confirm in one row.
- `/announcements`: the "General announcement" and "Start announcement" tiles are stacked, each as wide as the settings card.
- Poster editor: the **Real preview** buttons (side panel and full-screen bar) are removed; the live preview covers it.
- Poster uploads: three cards side by side (one column on phones) — "Club logo", "QR code", "Fonts" — each with its own list, file field (accept limited to its type), hint and **Upload**; no Type picker. The font licence note is only on the Fonts card. Route and field names unchanged (`kind` is a hidden field).
- Uploaded club logo and QR code show as a thumbnail (max. 160×120, checkerboard behind transparency, alt text "<card title>: <file name>") instead of the file name; fonts keep the name. The image comes from `GET /poster/assets/image?id=N` (login required, PNG, `Cache-Control: no-store` because a replaced logo keeps its id; 404 for fonts, other guilds, unknown or invalid ids).
- Every sub page (one with the top back link from `_sub_head`) also ends with a "← Back" button at the bottom left to the same target; `_page` adds it, so pages without the top link (overview, login, confirmations) get none.
