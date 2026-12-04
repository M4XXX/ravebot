# Poster layout presets and independent lineup parts: design

Date: 2026-12-04

Sections marked **(my call)** were settled while writing and need the owner's check. Everything else is the owner's decision or a default the owner saw and accepted.

## Intent

Today a server has one poster template, edited element by element on the admin page. Real event posters from VRChat clubs use quite different arrangements: where the time, name, genre and DJ logo sit, how text is aligned, divider lines, framed boxes. Admins should be able to start from a ready-made arrangement, change anything, and keep their own versions under their own names.

The examples the owner supplied (four layouts, called main, a, b and c) are the reference. Only positions, alignment, colours and fonts are taken from them, never a club's artwork or text.

## Goals

- Built-in layout presets, picked in the poster editor. Picking one sets the whole template (positions, alignment, colours, fonts, lineup style, darken, outline, formats).
- The admin can customize any preset, save the result under their own name as a custom preset, update a custom preset later, delete it, and reset the editor to the preset it started from.
- The lineup element gets independent parts: time, name, genre and DJ logo can each be placed (column position and width inside the row), aligned (left, centre, right) and coloured separately. The genre can sit in its own column or under the name.
- The DJ logo column can sit anywhere in the row. In all four built-in layouts it is a column at the right edge of the row (owner's choice).
- Two new element types for the editor: divider line and frame (outlined box), needed for the b and c looks.
- Text effects as options: glow (neon), drop shadow and gradient fill. Glow and shadow also work on frames and divider lines.
- Time colours that change along the lineup (for example red for a few slots, then blue, then red again), and an option that lets the genre line follow the time colour.
- A more compact "Event posters" settings card at the top of the Poster page (about 40% of today's height, same fields and checks).
- Uploaded images: the title can be an image instead of text, and a template can hold further image elements (mascot, badge and so on) from a library of the server's uploaded images.

## Built-in presets

Names are **(my call)**; the owner's file names were main, a, b, c, mapped by order **(my call)**.

| Preset | Owner's name | Reference look |
|---|---|---|
| Logo column | main | Dark Side: title top centre, date below, badge top-right, time above name on the left, DJ logo column on the right, big club logo bottom-left, QR bottom-right, footer line |
| Centred columns | a | Verrückter Freitag: title and club logo on top, centred heading with divider lines, names right-aligned in the left column, times in a column on the right, free text block, link and QR at the bottom |
| Time and genre | b | Placeholder club: wide title, date and timezone under it, time column left, name with genre line below, divider lines between blocks, socials and link at the bottom |
| Framed boxes | c | Club Neon: title, tagline, event name, date and the lineup each in a frame, lineup rows with time, bullet, name and genre line, closing line in a frame |
| Standard | (none) | Exactly today's default template **(my call, see Compatibility)** |

- Every built-in preset is a complete `Template`. Text boxes use placeholders (`{title}`, `{date}`, `{timezone}`, `{location}`, `{genre}`) and neutral wording, no club names or slogans.
- A preset positions the club logo, QR and DJ logo elements; the images themselves stay the server's own assets. Fonts are only bundled ones.
- The builder traces the coordinates from the reference look, in the order of the table, on the 1080 x 1920 canvas; each preset must render a lineup of 1 to 12 DJs without overlapping text.

## Behaviour

### Picking and resetting
- The poster editor gets a preset selector above the element editor, listing built-in presets, then the server's custom presets.
- Picking one loads its full template into the editor and the preview. Nothing is stored and no poster changes until the admin saves the template. If the editor holds unsaved edits, the page asks before replacing them **(my call)**.
- The editor shows "Based on: <preset>" and a "modified" marker once the template differs from that preset.
- "Reset to preset" reloads the preset the editor is based on (for a built-in one, the shipped version) into the editor, unsaved. The existing "reset to default template" action keeps its meaning.

### Saving
- "Save template" is today's action and keeps today's confirmation: before saving, the page shows how many upcoming fully booked events get a new poster review.
- "Save as preset" asks for a name and stores the editor's current state as a custom preset of this server. It does not change the template that posters use.
- "Update preset" overwrites the custom preset the editor is based on. It is not offered for built-in presets **(my call)**: they are never overwritten.
- "Delete preset" removes a custom preset. Templates that were based on it keep working; their "Based on" shows the name as removed **(my call)**.
- Names: 1 to 40 characters, unique per server ignoring case, not equal to a built-in name, no control characters; at most 20 custom presets per server **(my call)**.

### Lineup parts
- A row is a horizontal strip. The parts time, name, genre and logo each have: enabled, left edge and width as a percentage of the row width, text alignment (left, centre, right) and a colour (default: the lineup element colour).
- The genre part can be set to "under the name": it then shares the name's column and is drawn below it.
- The two-column mode, row height, font choices and maximum name size stay as today.
- The editor's lineup panel offers these settings with number fields or sliders and the existing preview; direct dragging inside the row preview is optional.
- The old settings (`show_genre`, `show_logos`, `logo_side`, `detail_above`) keep working for templates that have no part settings: such a template renders exactly as before.

### New element types
- `line`: x, y, width, thickness, colour. `frame`: x, y, width, height, thickness, corner radius, colour, no text.
- Both are placed, resized and coloured in the editor like the other elements; a template may hold at most 10 of each **(my call)**.

### Poster page settings card
- The "Event posters" card at the top of the Poster page becomes three compact rows instead of a tall form. The owner chose this layout from mockups ("A, compact rows").
- Row 1: the title, a status pill ("All requirements met" in green, or a red pill with the number of problems), and the on/off switch for event posters on the right.
- Row 2: the label "Image channel", the channel ID input, the resolved channel name (or "not found on the server"), and the Clear button.
- Row 3: the checkboxes "Attach to general announcements" and "Attach to start announcements", with "Save settings" on the right.
- When requirements are missing the pill is red and the list of problems ("Posters stay inactive until this is fixed") appears directly below row 1. The input hints (digits only, what the channel is for, empty clears it) stay available as a short hint line or a tooltip **(my call)**.
- Rows wrap on narrow screens. Same route, fields, validation and messages as today (`POST /poster/settings`); only the markup and CSS change, and all existing behaviour and tests stay valid apart from markup assertions.

### Effects
- Effects are options on every text element, on the lineup text, and where it makes sense on `frame` and `line`. All are off by default and capped so the render stays fast.
- **Gradient fill** (text elements and lineup text): two colours and an angle (0 to 360 degrees) across the text's box.
- **Drop shadow** (text elements, lineup text, frames, lines): offset x and y (-20 to 20 pixels), blur (0 to 20), colour, opacity.
- A text may use gradient and shadow and glow together; the drawing order is shadow, glow, text (with gradient), then the outline setting as today **(my call)**.

### Glow
- Every text element, the lineup text, every `frame` and every `line` has an optional glow: off by default, a colour (default: the element's own colour) and a strength (blur radius, 2 to 40 pixels, **(my call)**).
- The glow is drawn behind the sharp shape or text, brightening the background (additive or screen blend, builder's choice), so it reads as neon on dark backgrounds. The sharp text keeps its outline setting.
- For the lineup, one glow setting applies to all lineup text parts, and the glow colour follows each part's own colour unless set **(my call)**.
- The Club Neon preset (Framed boxes) uses glow on its frames and texts; the other presets have it off.

### Time colours along the lineup
- The lineup's time part can take a list of 1 to 4 colours and a run length N (rows per colour, 1 to 12, default: the single colour as today). Row i uses colour `(i // N) mod count` **(my call, a simple rule that approximates the Placeholder club look)**.
- "Genre follows the time colour" makes the genre part use the same colour as the time of its row.
- With two columns the rule counts rows in reading order down the first column, then the second **(my call)**.

### Images
- A new asset kind `image` holds the server's uploaded images (many per server, each with a name; up to 20 per server, same format and size limits as the logo uploads **(my call)**), managed on the poster page next to the club logo and QR.
- A new element type `image` places one of those images (aspect ratio kept, fitted into its box, like the club logo); a template may hold at most 10 image elements **(my call)**.
- The title element gets a source: text (today) or image. In image mode it shows a chosen image asset fitted into the title box, and its text is ignored. Without a chosen or still existing image, it falls back to the text title **(my call)**.
- Image elements and the title's image choice keep the asset id inside the template. Presets set position and size but never an image: an image element from a preset stays empty until the admin picks an image **(my call)**. An image element without an image draws nothing and shows a placeholder only in the editor.
- Deleting an image asset that a template uses clears it from that template at the next render (the element draws nothing, the title falls back to text) and the page says which template parts used it **(my call)**.
- The Dark Side and Verrückter Freitag looks work with an image title and image elements for the big club logo or mascot.

## Delivery order

Three releases, each usable and tested on its own, in this order **(my call)**:
1. **Lineup parts, time colours, new elements and effects.** The compact settings card (small and independent, done first), then template model, renderer and editor panels for: lineup parts, time colours, `line` and `frame`, gradient, shadow, glow.
2. **Images.** Image assets, `image` elements, the image title.
3. **Presets.** Built-in and custom presets, the preset selector and actions, the five built-in layouts (which use everything above).

Each release follows the Compatibility rules. The implementation plan is written per release.

## Compatibility

- The default template is not changed: servers that never stored a template must not see any poster change, and no event may get a new review only because this release was installed.
- All new template keys (effects, time colours, image elements, title source, line and frame elements, lineup parts) are optional. `to_json` leaves a key out while it has its default value, so the digest of every existing template and poster stays identical (as it does for `frost` and `detail_above` today).
- A stored template that predates the new keys loads and renders exactly as before; existing tests for the renderer and digests pass unchanged.
- Custom presets are stored in Postgres per server and follow the existing handling of the poster template table in backup and restore (the builder checks what `poster_templates` does and does the same).

## Non-goals

- Other effects beyond glow, shadow and gradient (bevels, textures, animation); exact reproduction of an arbitrary colour pattern per slot (the colour rule above is simple on purpose).
- Image editing in the bot (cropping, recolouring, background removal).
- Different layouts per DJ, per event or per day.
- Sharing, importing or exporting presets between servers.
- Reproducing any club's artwork, fonts or texts.

## Anti-goals

- A poster of an existing event changes or needs a new review only because of the upgrade.
- Choosing a preset or saving a custom preset changes what posters use without the confirmation that tells the admin how many events are affected.
- A preset that breaks the renderer (overlapping or unreadable lineup rows, text outside the canvas) for 1 to 12 DJs.
- A custom preset that can break the editor or the renderer (all input validated as templates are today).
- Glow that makes a poster unreadable or slow to render (strength is capped; the render stays within today's order of magnitude for 12 DJs).

## Constraints

- Python, Postgres, Alembic migration for the custom presets table; the admin page JavaScript lives in `bot/web/static/poster-editor.js`.
- Web security as for the other poster routes: session, CSRF, escaped output, body limits for template text.
- Fonts: only the bundled, licence-checked ones.
- Uploaded images are untrusted input: the same decoding limits, size caps and format checks as the existing logo and background uploads.
- English texts. No em dashes in any file.

## Left to the builder

- JSON shape for the lineup parts and the new element types, validation limits.
- Table and column names, route names.
- Exact built-in coordinates, colours and fonts (traced from the reference looks).
- UI details of the preset selector and the lineup panel; tests in the style of the existing ones.
