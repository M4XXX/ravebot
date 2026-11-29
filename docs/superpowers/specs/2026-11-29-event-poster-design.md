# Event posters: design

Date: 2026-11-29. Approved by the owner on 2026-11-29. Sections marked **(my call)** were settled while writing and need the owner's check. Everything else is the owner's decision or a default the owner saw and accepted.

Background analysis (source renderer, font licence): [concept notes](2026-11-29-event-poster-concept.md). This document wins where they differ.

## Intent

The bot creates one lineup poster per event from the booking data, admins review it in Discord, and public announcements carry the approved picture. It replaces the manual work in the separate Java app VrcPosterCreator. Only that app's poster creation is rebuilt; DJ management, app settings and sessions are not.

## Goals

- One automatic poster per event, created when the lineup is fully booked.
- Nothing becomes public without admin approval.
- Backgrounds come from a Discord channel, new images first.
- Admins edit the layout by drag and drop on the admin page and test it with any number of DJs.

## Non-goals

- A template per event, or several templates.
- Editing a single event's poster texts (only the background can be changed).
- Posters for lineups that are not fully booked.
- Exporting from the Java app, or sharing code with it.

## Anti-goals

- A blocked or unapproved poster appears in a public message.
- A poster failure delays or prevents an announcement.
- Overlapping or unreadable lineup rows when the DJ count changes.
- Shipping a font whose licence does not allow it (Ethnocentric is excluded).

## Switching on

- Optional, off by default. Switchable in a setup wizard step, on the admin page and by command.
- Requires: DJ management channel, poster image channel, Discord **Message Content Intent** (Developer Portal), and the bot permissions View Channel and Read Message History in the image channel, Send Messages and Attach Files where it posts.
- Missing requirements are named to the admin; the feature stays inactive until they are met.
- **(my call)** The bot requests the intent at startup; if Discord refuses it, the bot starts without it, reports that posters need it, and everything else keeps working. After enabling it in the portal a restart is needed.
- **(my call)** Commands: `/poster show`, `/poster enable`, `/poster disable`, `/poster channel`, and the per-announcement switches under `/announcements`.
- **(my call)** Enabling creates posters for all upcoming fully booked events. Disabling stops new posters, review changes and attaching; pictures already posted stay.

## Backgrounds

- Source: all PNG and JPEG attachments in the poster image channel, existing history and new messages. Images in the bot's own messages are not used.
- Selection: the newest unused image first; if every image is used, the least recently used one. No image: no poster, one admin log entry.
- **(my call)** "Used" means a poster with that image was attached to a public announcement. An image on another upcoming event's current poster is also skipped while others exist.
- Each event keeps its background across re-renders. A processed copy is stored with the poster, so deleting the source message does not change existing posters. A deleted source is not selected again.
- **(my call)** Limits: 20 MB and 36 megapixels per image; one image processed at a time; unusable files are skipped and logged once. Videos, GIFs and links are ignored. Every attachment of a message counts.
- Cover scaling: fill 1080 x 1920, centred, overflow cropped.

## When a poster is created or renewed

- Created when the event becomes fully booked.
- A new review is needed after any change of: lineup (DJ, DJ name, DJ logo, slot times, slot count), title, date, genre, location, or the template (including fonts, club logo, QR code). The new poster is rendered only when the lineup is fully booked after the change, keeps the same background and starts without votes.
- **(my call)** A change that does not alter the poster's content (for example a note the template does not use) triggers nothing. Quick successive changes are collected for a short time before rendering.
- Template change: before saving, the page shows how many upcoming fully booked events will get a new review and asks for confirmation.
- Past and canceled events get no new posters and their buttons stop working.

## Review in the DJ management channel

- The bot posts the poster with the question whether it may be used for public announcements, with the buttons **Accept**, **Block** and **New background**. They keep working after a restart.
- Admins only, meaning the bot's admins **(my call)**; others get a private refusal.
- One vote per admin, changed by pressing the other button. Only current admins' votes count. The message lists who accepted and who blocks.
- Approved = at least one accept **and** no block. Any block wins over any number of accepts.
- **New background** renders a new poster with another image; it starts without votes. Backgrounds already tried for this event are not offered again while others exist. A rejected image stays available for other events. If there is no other image, the admin is told privately.
- **(my call)** Each new version is a new message; the previous one loses its buttons and says it is outdated. Exception: while a newer version is pending or cannot be rendered, the version that is still publicly visible keeps Accept and Block, so it can be blocked.
- **(my call)** The review message is separate from the DJ management lineup message. A deleted review message is posted again; a changed management channel applies to new versions.

## Announcements

- General and start announcements both carry the poster. Each has its own switch to disable attaching it, on the admin page and by command. **(my call)** Both switches default to on and affect posts made after the change.
- Only an approved poster is attached. Without one, the announcement is posted without a picture, on time.
- New version pending: posted announcements keep the old picture until the new one is approved, then the picture is replaced. Announcements posted in between have no picture.
- A block added to an approved poster stops attaching it and removes it from posted announcements. If the block is withdrawn and the poster is approved again, it is attached again.
- An announcement that went out without a picture gets it added when the poster is approved afterwards (subject to the switch for its type).
- **(my call)** Pictures are changed only on announcements the bot still edits (general: until the event starts; start: until it ends). A canceled event's announcement loses the picture.
- Sending stays in `AnnouncementService._send(channel, text, file)`; edits must be able to add, replace and remove the attachment, and the post digest must include the attached poster version.

## Poster content and default layout

Canvas 1080 x 1920, JPEG output (quality 92, **my call**). The default template reproduces the Java layout:

- Padding 32. Title zone to y 422, lineup zone 422 to 1440, bottom zone below.
- Centred: title (75 px), date (43 px), subtitle (43 px), starting at y 116, spacing 28. Empty texts are skipped.
- Lineup: block centred in its box; row height = box height / rows, at most 230; detail size = 22% of row height, name size twice that; name above "time – genre" at the left, DJ logo at the right (box = row height - 16).
- Club logo bottom left and QR code bottom right (194 px boxes), footer "Please use an optimized Avatar" (36 px) centred below. **(my call)** In the editor these are independent boxes with these default positions; hiding the footer does not move the others.
- White text.

Changes from the Java app:

- Above **8 DJs** (default, adjustable) the lineup uses two columns inside the same box, filled top to bottom, left first.
- Long names shrink to fit, then end with an ellipsis. Texts never overlap logos.
- Adjustable darkening of the background and text outline. **(my call)** Defaults 20% and on.
- Logos are fitted to their box, also upscaled. A DJ without logo leaves the space empty.
- Times are in the bot's time zone, with the zone name on the poster. **(my call)** Default date text `{date} · {timezone}`.
- Genre is the event's genre (the bot has none per slot). **(my call)** Shown per row by default.
- **(my call)** Defaults: title `{title}` (event name without the leading date), subtitle `{location}`. Placeholders: `{title}`, `{date}`, `{start_time}`, `{location}`, `{genre}`, `{notes}`, `{timezone}`, `{dj_count}`. Date and time format are selectable (default `Saturday 14.11.2026`, `21:00`).
- **(my call)** Up to 100 slots render in two columns without a hard limit; the preview shows how small it gets.

## Fonts

- A few open-licensed fonts are shipped with their licence texts (candidates: Michroma as default, Orbitron, Audiowide, Russo One). Verify each licence and take the files from the official Google Fonts repository.
- Admins can upload TTF or OTF files, with a notice that they are responsible for the licence. Uploads are validated and size limited.
- **(my call)** Font per element (lineup: names and details separately). Missing characters fall back per character to Noto Sans, including Japanese; emoji may not render. A deleted font in use falls back to the default.

## Template editor (admin page "Poster")

- Chosen by the owner over a plain form: elements are boxes that are moved and resized with the mouse on a 9:16 canvas, with numeric position fields.
- Elements: title, date, subtitle, DJ lineup (one box), club logo, QR code, footer, and own text boxes. Each can be switched off. Own text boxes can be added and removed **(my call: at most 10)**.
- Per element: text, font, colour, size. Lineup: name and detail fonts, largest name size, time format, genre, logos on or off, logo side, two-column threshold.
- Whole poster: darkening, text outline. Uploads: club logo, QR code, fonts.
- **Test with N DJs:** any number, for example 2 or 20, with sample names **(my call: 1 to 100)**.
- **Real preview** renders on the server with the same renderer, using a real or sample event and a channel or neutral background.
- **Reset** restores the default layout. Saving applies to all events.
- The page needs one own script file and images from the bot (`script-src 'self'`, `img-src 'self'` in addition to today's policy). No external libraries. Existing login and request protection apply.
- Also on this page: feature switch, image channel, announcement switches.

## Technical direction

- Renderer in Python with Pillow: a pure function from event data, template and images to JPEG bytes, run outside the event loop, one at a time.
- **(my call)** New modules for rendering, template, backgrounds, review and database access; one migration. State per poster version: event, input digest, background, rendered image, review message, status; votes per admin.
- **(my call)** Rendered images of ended events are removed after 7 days. The new tables are part of the backup export (check the upload size limit); images are not copied to Notion.
- Failures (render, download, permissions) are logged to the admin log once per cause and never block other features.
- Documentation: user guide, developer guide, changelog.

## Testing

Unit tests for layout (1, 2, 8, 9, 20 DJs, long names, missing logos and characters), selection order, approval rule, re-review triggers, announcement attach, replace and remove, editor validation, permissions. Real-SQL tests for the migration. A manual check of the editor and one live run on a Discord server.

## Suggested order

1. Renderer, default template, fonts.
2. Backgrounds and the intent.
3. Review flow.
4. Announcement attachments.
5. Admin editor.
