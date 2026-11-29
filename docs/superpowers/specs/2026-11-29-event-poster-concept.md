# Event posters: working concept

Working notes for the design discussion. Not an approved spec.

## 1. Request (owner, 2026-11-29)

- Rebuild only the poster creation of VrcPosterCreator inside the bot (no DJ manager, app settings, session handling).
- DJ count, names and logos come from the lineup.
- The background is an image from a Discord "poster image" channel that an admin sets up.
- Optional feature, switched on in `/setup` or on the admin page.
- The bot collects all images posted in that channel, uses new or unused ones first, and reuses an old one only when there is no new one.
- A template page on the admin webpage edits information, text, layout and sizes.
- Announcements attach the poster (request of 2026-11-23).
- One automatic poster per event, created as soon as the event is fully booked.
- The poster is posted in the DJ management channel with the question whether it is accepted for public announcements. Only after an admin accepts it by button do the following announcements of that event carry it.
- The font can be changed on the admin page, with free fonts.

## 2. Source analysed

`VrcPosterCreator/output/vrc-poster-creator`: `renderer/PosterRenderer.java`, `PosterSnapshot.java`, `model/*`, `util/ImageIngester.java`, `service/PosterExportService.java`, BMAD PRD (FR9-FR34), architecture, stories 1.4, 3.1-3.5, 5.4, tech spec "genre and reorder", git history of the renderer.

Where documents and code differ, the code is the reference:

| Topic | Documents | Code |
|---|---|---|
| Background | scale to fit, no crop | cover scale, centred, cropped |
| Row layout | time left, name centre, logo right | name over "time - genre", logo right |
| Row order | sorted by time | list order |

## 3. Render rules (canvas 1080 x 1920)

Layers: fill `#1a1a2e`, background, title zone, lineup zone, bottom zone.

General: padding = 3% of width (32). Title zone ends at 22% of height (422). Bottom zone starts at 75% (1440). One text colour for everything (default white). No shadow, outline or darkening layer.

**Background:** scale = max(W/w, H/h), centred, overflow cropped.

**Title zone** (all centred), start y = 20% of 422 + padding (116), line spacing 1.5% of height (28):
1. title: bold, 7% of width (75)
2. date: plain, 4% of width (43)
3. subtitle: bold, 43

Empty lines are skipped.

**Lineup zone** (n slots):
- row height = min(1018 / n, 12% of height = 230); block centred vertically in the zone
- info size = max(22% of row height, 7); name size = 2 x info size
- left aligned at padding: name (bold) at top + 4 px, then "time – genre" (plain) 2 px below; no dash without genre
- logo: box = row height - 16, fitted with aspect ratio, never upscaled, right aligned, centred in the row
- an empty slot shows only its time line

| n | row | name | info | logo box |
|---|---|---|---|---|
| 4 | 230 | 100 | 50 | 214 |
| 6 | 169 | 74 | 37 | 153 |
| 8 | 127 | 54 | 27 | 111 |
| 12 | 84 | 36 | 18 | 68 |

**Bottom zone:**
- club logo bottom left, QR code bottom right, each fitted into 18% of width (194), never upscaled
- footer text "Please use an optimized Avatar" centred at the bottom, 3.4% of width (36), optional; when shown, logo and QR move up by line height + 16

Export: PNG or JPEG. Font: Ethnocentric for all text; Java synthesises bold.

## 4. Weaknesses to fix in the rebuild

- Long names run into the logo or off the canvas: shrink to fit, then ellipsis.
- No contrast protection on unknown backgrounds: adjustable darkening layer and text shadow or outline.
- No limit for many slots: the bot allows 100. Needs a minimum row height, then two columns or a refusal above a limit.
- Small logos stay small: allow upscaling.
- Characters missing in the font (Japanese, emoji, symbols) render as boxes: fallback font chosen per character.

## 5. Data mapping

| Poster field | Bot source |
|---|---|
| Title | template text with placeholders (default: event title) |
| Date | `event.date`, format set in the template |
| Subtitle | template text (default: location) |
| Slot time | `event.slot_start(i)` in the configured time zone; no Discord timestamps in an image, so show the zone name |
| DJ name | slot `dj_name` |
| DJ logo | `djs.logo_image` (PNG, max 1024 px); guests or DJs without logo: nothing or placeholder |
| Genre | event genre only; the bot has no per-slot or per-DJ genre |
| Club logo, QR code | new uploads on the admin page |
| Background | poster image channel |

## 6. Architecture options

- A. **Python renderer with Pillow (recommended).** Pillow is already a dependency; same container; template values map directly to code.
- B. Java renderer as a second service: reuses the code, but adds a JRE, an API and a second image, and the template editing still needs Java changes.
- C. HTML rendered by a headless browser: flexible layout, very large image and memory use.

Proposed parts for A:
- `bot/poster/render.py`: pure function (data, template, images) -> JPEG bytes; runs in a worker thread, one at a time (memory).
- `bot/poster/template.py`: settings with defaults from section 3, validation with ranges.
- `bot/services/poster_backgrounds.py`: channel collection and selection.
- `bot/db/posters.py` and a migration.
- Admin page "Poster": switch, channel, template form, asset uploads, preview.
- Wizard step and `/poster` commands (switch, channel, preview, new background).

## 7. Backgrounds

- **Discord requirement:** reading attachments of other users' messages needs the privileged **Message Content intent** (live events and history). The bot does not request it today (`bot/main.py`: default + members). The owner must enable it in the Developer Portal; requesting it without that stops the login, so the bot must handle this. Permissions: View Channel, Read Message History.
- Collect: scan the history at activation and periodically, plus new messages live. PNG/JPEG, size and pixel limits as in `services/logo.py` (higher for backgrounds).
- Table `poster_backgrounds`: message id, attachment id, posted at, size, use count, last used, state (ok, rejected, removed).
- Selection: unused first (newest first, proposed); otherwise the least recently used. A deleted message drops out. No image at all: plain colour fill or no poster, plus an admin log entry.
- One background per event, chosen once and kept, so edits do not change the picture. Store the processed 1080 x 1920 copy: Discord attachment links expire and the source may be deleted.

## 8. Announcement integration

- All sends use `AnnouncementService._send(channel, text, file)`.
- Posts are edited when the event changes. The digest must include the poster inputs, and the edit must replace the attachment.
- The start announcement edits the "now playing" text per slot; the image stays unless poster data changed.
- A render failure must not block the announcement: post without poster and log it.
- Open slots can occur after posting (a freed slot): decide what the row shows.

## 9. Admin page template

- Texts: title, date format, subtitle, time format (21:00 or 9pm), footer text and switch, open slot text.
- Style: font, text colour, sizes, zone borders, padding, darkening, shadow or outline.
- Elements: show or hide club logo, QR, DJ logos, genre.
- Preview with a real or sample event, using the same renderer; reset to defaults.
- The page's security header allows images only from `cdn.discordapp.com`; the preview and thumbnails need `'self'`.
- Owner decision (2026-11-29): drag and drop editor (not a plain form).
- Proposed editor: each element is a box that is moved and resized on a 1080 x 1920 canvas, with its own settings and numeric position fields. The lineup is one box; rows share its height, so any DJ count fits. "Real preview" renders on the server. The admin page currently allows no scripts: serve one own script file (`script-src 'self'`), no external libraries.
- The editor can test the layout with any number of DJs, for example 2 or 20 (owner, 2026-11-29), using sample names.
- Long lineups use two columns, by default above 8 DJs; the number is adjustable (owner, 2026-11-29). Proposed: columns fill top to bottom, left first, inside the same lineup box.

## 10. Other constraints

- **Fonts:** see section 11.
- Backup export/restore must include the new settings, assets and tables; decide whether Notion's Bot data does (images are large).
- Upload size limits on the admin page and Discord attachment limits.
- The container needs the font files and their licence texts.

## 11. Fonts

**Ethnocentric cannot be used in the bot** under the free licence (checked 2026-11-29, [Typodermic licence page](https://typodermicfonts.com/license/), [dafont](https://www.dafont.com/ethnocentric.font)):
- not covered: "Embedding in websites, software, apps, games, devices, or commercial electronic publications" and "Shared servers, network font folders, cloud font services, or digital asset management systems"
- "Explicit rights are required for using working font software in the following contexts: server-side rendering, SaaS, automated document or image generation"
- covered: finished artwork without font software (posters designed by hand on a workstation)
- paid rights: ask Monotype/MyFonts for written permission naming this workflow; no price is published and availability is not guaranteed

Plan:
- Ship open-licensed fonts (proposed: Michroma, Orbitron, Audiowide, Russo One under the OFL, default Michroma after a visual comparison; Noto Sans as fallback). Take the files and licence texts from the official Google Fonts repository and verify each licence then.
- Admin page: choose the font (separately for title, DJ names, details) with preview; upload further TTF/OTF files, with a notice that the uploader is responsible for the licence. Uploads need size limits and validation.

## 12. Approval flow

1. Event becomes fully booked (same trigger as the DJ management lineup message).
2. The bot picks the background, renders the poster and posts it in the DJ management channel: "Use this poster for the public announcements?"
3. Buttons **Accept** and **Block**, admins only; they keep working after a restart.
4. Votes (owner, 2026-11-29): the poster is attached only while there is at least one accept and no block. Any remaining block wins over any number of accepts. Without that state announcements go out without a poster.
5. Proposed: one vote per admin, changed by pressing the other button; only votes of current admins count; the review message lists who accepted and who blocks.

Requires the DJ management channel; without it the poster feature cannot post for review. State per event: poster inputs digest, background, review message, one vote per admin and time. The status is derived from the votes.

6. An admin can request a new poster with a different background image (owner, 2026-11-29). Proposed: a **New background** button on the review message; the new poster starts without votes; backgrounds already tried for the event are not offered again while others exist; selection follows section 7; if there is no other image the admin is told privately.
7. After any lineup change the poster is reviewed again, but only if the lineup is completely booked after the change (owner, 2026-11-29). Proposed: while it is not fully booked no new poster is created and the old one is not attached to new announcements; the new poster keeps the same background and starts without votes; a changed DJ name or logo counts as a lineup change.
8. An already posted announcement keeps its old picture until the new poster is accepted; then the picture in that message is replaced (owner, 2026-11-29).
9. General and start announcements both carry the poster; each has its own switch on the admin page to disable attaching it (owner, 2026-11-29). Proposed: both switches on by default, also available as commands like the other announcement settings; an announcement posted before the first accept gets the picture added once the poster is accepted.
10. Changes of title, date, genre, location or the template also require a new review (owner, 2026-11-29).

## 13. Open decisions

1. Whether a rejected background stays available for other events (proposed: yes, it counts as unused until a poster with it is attached to an announcement).
3. Template settings and template page layout in the first version.
