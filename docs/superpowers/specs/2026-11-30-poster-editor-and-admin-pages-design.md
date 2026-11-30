# Poster Editor Improvements and Admin Page Reorganisation — Design

Date: 2026-11-30. Builds on the event poster feature (specs `2026-11-29-event-poster-design.md`, plans `2026-11-29-event-posters-1-engine.md` and `-2-editor.md`), all on branch `feat/event-posters`.

Two independent parts. Part A first, then Part B. Each gets its own plan.

## Why

The owner tried the poster editor on the test server and found it slow to work with: every change needs a click on "Real preview", boxes are hard to line up by hand, sample previews never show DJ logos, and a QR code on a busy club photo is hard to scan. Separately, the admin landing page has grown into a long column of cards and forms; the owner wants a clean landing page where each area is one click away.

## Part A — Poster editor improvements

### A1. Sample DJ logos in the test preview

The test preview ("Test with N DJs", sample event) currently has no DJ logos, so the logo column of the lineup never shows. Sample DJs get sample logos so the logo side and size are visible. **(my call)** Generated placeholder logos: a coloured circle with the DJ's initials, colours varied per DJ, made with Pillow at preview time (no stored files). Real events keep using the real DJ logos.

### A2. Alignment guides and snapping while dragging

While a box is dragged on the canvas, guide lines appear when the box lines up with:

- the horizontal or vertical middle of the poster;
- an edge (left, right, top, bottom) or the middle of another enabled box.

Snapping rule (the owner's words): when the box comes close to a line it snaps to it the first time. If the user pulls it away from that line, the same line does not snap again during that drag. After releasing the mouse and grabbing again, every line can snap once more. So someone who does not want to align is only caught once.

- **(my call)** "Close" means within 8 canvas pixels (of 1080x1920). Guides show while snapped; a released box keeps its snapped position.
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
3. The server panel as today: server icon, server name, server ID ("the server the bot works on"), or "The bot is not on a server yet."
4. A grid of tiles, one per area. The whole tile is the link (not a button inside it). Each tile shows its name and a short status line. **(my call)** Tiles and status lines:
   - Admins — number of admins with bot commands
   - DJs — number of DJs
   - Schedule — next event date
   - Booking rules — slot limit and cancel cutoff
   - Announcements — on/off
   - Poster — on/off
   - Notion sync — last sync time and number of open conflicts
   - Data & backup — "Download or restore"

### B2. Admins page (new, `/admins`)

Moves here from the landing page: "Admins with bot commands" (owners from `ADMIN_USER_IDS` shown as fixed, added admins with Remove) and "Add an admin". Existing routes (`/admins/add`, remove) keep working; after an action the user returns to `/admins`.

### B3. Data & backup page (new, `/data`)

Moves here from the landing page: download a backup and restore a backup, with an explanation of what the backup contains and what a restore replaces. The existing restore confirmation flow stays. **(my call)** The Notion recreate action stays reachable from its warning bar.

### B4. Notion sync page (new) **(my call)**

The current "Notion sync" card (status, last errors, open conflicts and warnings with their actions) moves to its own page, reached by its tile and by the warning bar.

### Constraints for Part B

- Login, CSRF and maintenance behaviour unchanged; every moved form keeps its route and protection, only the page that shows it and the redirect target change.
- No inline script; tiles are plain links (`<a>` blocks), so they work without JavaScript and with keyboard.
- `tests/test_security_guard.py` lists any new routes.
- Phone width: tiles wrap to one column.

## Out of scope

- Live text rendering in the browser (the canvas stays boxes over the server preview).
- Moving uploads into the element list.
- Any change to who can be an admin or how owners are defined.

## Testing

Unit tests for the new template fields (load old templates, validation, digest unchanged when unused), frosted glass rendering (area changes, tone direction), time-above layout, sample logos present in the sample preview. Route tests for the new pages and moved forms (redirects, CSRF, maintenance). A Playwright check of snapping (snap once, no re-snap after pulling away, snaps again after re-grab), live preview after a change, font for all, and the landing page tiles.
