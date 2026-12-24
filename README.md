<p align="center">
  <img src="docs/assets/banner.svg" alt="RaveBot: DJ booking on autopilot for your Discord rave" width="100%">
</p>

<p align="center">
  <a href="https://github.com/M4XXX/ravebot/releases"><img alt="Release" src="https://img.shields.io/github/v/release/M4XXX/ravebot?include_prereleases&style=flat-square&color=7c5cff&label=release"></a>
  <a href="https://github.com/M4XXX/ravebot/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/M4XXX/ravebot/ci.yml?branch=main&style=flat-square&label=tests"></a>
  <a href="https://github.com/M4XXX/ravebot/pkgs/container/ravebot"><img alt="Docker image" src="https://img.shields.io/badge/ghcr.io-m4xxx%2Fravebot-2ad4ff?style=flat-square&logo=docker&logoColor=white"></a>
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blueviolet?style=flat-square"></a>
  <img alt="Python 3.15" src="https://img.shields.io/badge/python-3.15-3776ab?style=flat-square&logo=python&logoColor=white">
  <img alt="disnake" src="https://img.shields.io/badge/discord-disnake-5865f2?style=flat-square&logo=discord&logoColor=white">
  <img alt="Notion" src="https://img.shields.io/badge/notion-API-000000?style=flat-square&logo=notion&logoColor=white">
  <img alt="PostgreSQL 16" src="https://img.shields.io/badge/postgresql-16-336791?style=flat-square&logo=postgresql&logoColor=white">
</p>

<p align="center">
  <b>Run a weekly online rave without chasing DJs.</b><br>
  RaveBot onboards DJs, lets them book slots by themselves, invites them when slots stay open,<br>
  keeps a live lineup in your Discord and tells you about everything that matters.
</p>

<p align="center">
  <a href="#-quick-start">Quick start</a> ·
  <a href="#-how-it-works">How it works</a> ·
  <a href="#-screenshots">Screenshots</a> ·
  <a href="#-commands">Commands</a> ·
  <a href="#-backups-and-recovery">Backups</a> ·
  <a href="#-updating">Updating</a> ·
  <a href="docs/user-guide.md">User guide</a> ·
  <a href="docs/developer-guide.md">Developer guide</a>
</p>

---

## ✨ Highlights

| | |
|---|---|
| 🎼 **Genre, location and notes** | Every event can have a genre, a location and a note, shown in the lineup only when set. Rules such as "every second event is in Hall B" fill scheduled events by themselves; a value you set by hand always wins. |
| 🕒 **Times in your own time zone** | The lineup, bookings and reminders show times as Discord timestamps, so everyone sees their own local time. Buttons only carry numbers (*Slot 2*, *Event 1*), never a time a DJ could misread. |
| 🎧 **DJ onboarding by chat** | A DJ gets the DJ role and the bot asks five short questions in the DMs: name, VRChat name, logo (an image they just send), stream links. No forms, no popups. |
| 🏷️ **Event names** | A default name for a normal night, and an own name for a special one (collaboration, brand event), shown in Discord events, announcements and invites. |
| 🗓️ **Self-service booking** | DJs book and cancel slots with buttons. Two DJs can never take the same slot. |
| 📨 **Automatic invites** | DJs in the *Active DJ Booking Group* get a message when slots stay open. Cooldowns keep it friendly, reminders go out the day before. |
| 📋 **Live lineup post** | A new *Lineup Update* appears in your DJ channel whenever the lineup changes, with a *Book a slot* button. Each slot is one line (slot, time, DJ), so the post is easy to read on a phone. Old lineup posts can be cleaned up automatically. |
| 🗂️ **Postgres first, Notion optional** | Events, slots, DJs and settings live in PostgreSQL, and no Discord reply ever waits for Notion. With a Notion integration the bot mirrors everything into Notion databases it creates itself; hand edits there are checked and synced back, conflicts wait for your choice. |
| 🛰️ **Guided setup** | `/setup` walks you through channels, roles, event defaults, the schedule with default genre, location and rules, time zone and invites. The bot stays idle until you press *Activate*. |
| 🙋 **DJ applications** | Members press an *Apply as DJ* button. An admin accepts or declines in the DJ management channel, or the role is given at once with review off. A decline is silent until an admin clears it. Optionally applicants fill in a short form first (about them and their experience, main genre, live or presets), shown to the reviewing admin. Accepted members start the DJ onboarding. |
| 🖼️ **Event posters** | A fully booked event gets a poster: a background picture from a channel you choose, with the title, date and lineup on top. Design the layout in a drag and drop editor on the admin page (snapping guides, live preview, full screen) and upload your club logo, QR code and fonts. Admins accept or block each poster in the DJ management channel, and announcements carry only approved posters. Needs the Message Content Intent. |
| 📣 **Event announcements** | A general announcement before the event, posted by rules such as "3 days before at 18:00", and a start announcement that shows who plays now and who is next. Both use templates you can edit and check on the admin page. |
| 🔔 **Quiet admin log** | Only what matters: bookings, new DJs, problems and the DMs people send the bot, with a *Reply* button. |
| 💾 **Backups and recovery** | Download a backup of the whole database from the admin page and restore it later. The bot saves a safety backup before every restore, rebuild or import, and can rebuild PostgreSQL from Notion after a data loss. |
| 🪐 **Admin page** | An optional password protected web page with a tile for every area: admins (with per-admin command rights and defaults), DJs (with a Discord check by ID or user name and live poster and lineup previews), the editable schedule, an event overview where you book or free slots and cancel events with a click, booking rules, announcements, Discord events with a live preview, the poster editor, a history of every admin change (kept for 3 months), backups, DJ export and import between bots, and the Notion sync with conflicts, resync and rebuild. Every field shows its limits and checks your input while you type. |

---

## 🧭 How it works

```mermaid
flowchart LR
    DJ([🎧 DJ]) -- "gets the DJ role" --> ONB["Welcome DM<br/>5 questions + logo"]
    ONB --> N[("🗄️ PostgreSQL<br/>Events · Slots · DJs")]
    DJ -- "buttons in DMs" --> BOOK["Book / cancel a slot"]
    BOOK --> N
    N -- "open slots" --> INV["Automatic invites<br/>+ day-before reminders"]
    INV --> DJ
    N -- "every change" --> LINE["📋 Lineup Update<br/>#dj-lineup"]
    BOOK --> LOG["🔔 #rave-log<br/>bookings · new DJs · problems"]
    N -. "optional mirror<br/>(in the background)" .-> NO[("🗂️ Notion")]
    NO -. "checked hand edits" .-> N
    ORG([🛠️ Organizer]) -- "/setup · commands · admin page" --> N
```

1. **A DJ joins.** The DJ role triggers a welcome DM. The DJ answers a few questions and joins the *Active DJ Booking Group*, or books alone.
2. **They book.** A button menu in the DMs shows events and slots. Booking is race-condition safe.
3. **Gaps get filled.** Before each event the bot invites DJs who have not been asked recently and sends reminders the day before.
4. **You stay in control.** The lineup post, the log channel and the optional Notion mirror show the same truth. Organizers can force-book or free any slot with a command.

PostgreSQL is the source of truth. Every change is written there first and the DJ gets the answer right away; a background worker then writes it to Notion. Every 5 minutes the bot reads Notion: a hand edit is checked like the matching command and applied, a risky one (a deleted page, many missing records) only becomes a warning, and an edit that clashes with an unsynced bot change waits on the admin page for *Keep Postgres* or *Keep Notion* (after 24 hours the bot's version wins).

---

## 📸 Screenshots

<table>
  <tr>
    <td width="50%" valign="top"><b>DJ onboarding in the DMs</b><br><img src="docs/assets/onboarding.png" alt="DJ onboarding conversation in Discord DMs"></td>
    <td width="50%" valign="top"><b>Lineup post with a booking button</b><br><img src="docs/assets/lineup-post.png" alt="Lineup Update post"><br><br><b>Guided setup</b><br><img src="docs/assets/setup-wizard.png" alt="Setup wizard"></td>
  </tr>
  <tr>
    <td width="50%" valign="top"><b>Admin log channel</b><br><img src="docs/assets/admin-log.png" alt="Admin log channel"></td>
    <td width="50%" valign="top"><b>Admin page (space themed, local network)</b><br><img src="docs/assets/admin-page.png" alt="Admin page"></td>
  </tr>
  <tr>
    <td width="50%" valign="top"><b>Schedule on the admin page: editable settings, defaults, rules, next events</b><br><img src="docs/assets/admin-schedule.png" alt="Schedule page of the admin page"></td>
    <td width="50%" valign="top"><b>Event poster for a fully booked event</b><br><img src="docs/assets/poster.jpg" alt="Event poster with the lineup of six DJs"></td>
  </tr>
  <tr>
    <td width="50%" valign="top"><b>Per-admin command rights: one switch per command</b><br><img src="docs/assets/admin-rights.png" alt="Rights page of one admin with a switch per command"></td>
    <td width="50%" valign="top"></td>
  </tr>
</table>

<sub>The screenshots show the real texts and layouts, rendered from the sources in <code>docs/assets/src</code>. The poster is drawn by the bot's own poster renderer with sample DJs and a generated background.</sub>

---

## 🚀 Quick start

> **TL;DR** Create a Discord bot and a PostgreSQL 16 database, start the container `ghcr.io/m4xxx/ravebot:latest` with three variables, then run `/setup` in your server. A Notion integration is optional.

You need about 20 minutes. The steps below use Unraid; Docker, Docker Compose and Podman work the same way (see the [user guide](docs/user-guide.md#5-deployment-docker-compose)).

### Step 1: Create the Discord bot

1. Open the [Discord Developer Portal](https://discord.com/developers/applications) → **New Application**.
2. **Bot** → **Reset Token** → copy the token. This is your `DISCORD_BOT_TOKEN`.
3. On the same page, under **Privileged Gateway Intents**, turn on **Server Members Intent**. Without it DJ onboarding never starts. Also turn **Public Bot** off: RaveBot works on exactly one server (set `GUILD_ID`, see step 4), and only you should be able to add it.
4. **Installation** (or **OAuth2 → URL Generator**): scopes `bot` and `applications.commands`. Use this invite link and replace `YOUR_APP_ID` with the **Application ID** from **General Information**:

   ```
   https://discord.com/oauth2/authorize?client_id=YOUR_APP_ID&scope=bot+applications.commands&permissions=268520448
   ```

   The permissions are *View Channels, Send Messages, Embed Links, Read Message History* and *Manage Roles*.
5. Open the link and add the bot to your server.
6. In Discord, turn on **Settings → Advanced → Developer Mode**, right-click your name → **Copy User ID**. This is your `ADMIN_USER_IDS`.

### Step 2: Create the Notion integration (optional)

Skip this step to run on PostgreSQL alone: without `NOTION_API_KEY` and `NOTION_PARENT_PAGE_ID` the bot makes no Notion calls and starts normally.

1. Go to [notion.so/my-integrations](https://www.notion.so/my-integrations) → **New integration** (type **Internal**, capabilities *Read*, *Insert* and *Update content*). Copy the secret. This is your `NOTION_API_KEY`.
2. Create one **empty page** (for example "RaveBot"), open `...` → **Connections** and add your integration.
3. Copy the page link. The 32 characters at the end of the URL are your `NOTION_PARENT_PAGE_ID`.

The bot creates the Events, Slots, DJs and Bot data databases under that page by itself and keeps them in line with PostgreSQL. PostgreSQL stays the source of truth.

### Step 3: Prepare the database

Install a **PostgreSQL 16** container (on Unraid: **Apps** → search *PostgreSQL 16*) and create a database and a user, for example `ravebot` / `ravebot`. Your connection string looks like this, with the IP of your Unraid server (not `localhost`):

```
postgresql://ravebot:YOUR_PASSWORD@192.168.1.100:5432/ravebot
```

### Step 4: Add the RaveBot container

**Unraid, with the ready-made template (easiest)**

1. Open a terminal on Unraid (or use the web terminal) and run:

   ```bash
   wget -O /boot/config/plugins/dockerMan/templates-user/ravebot.xml \
     https://raw.githubusercontent.com/M4XXX/ravebot/main/unraid/ravebot.xml
   ```
2. **Docker** → **Add Container** → **Template** → pick **RaveBot** under *User templates*.
3. Fill in the variables from the table below and click **Apply**.

**Unraid, by hand**

1. **Docker** → **Add Container**.
2. **Name** `ravebot`, **Repository** `ghcr.io/m4xxx/ravebot:latest`, **Network Type** `bridge`.
3. **Add another Path, Port, Variable…** → **Variable** for each row of the table below.
4. Optional, for the admin page: add a **Port** (container port `8080`, any free host port) and the variable `ADMIN_PAGE_PASSWORD`.
5. **Add another Path, Port, Variable…** → **Path**: container path `/data/backups`, host path for example `/mnt/user/appdata/ravebot/backups`. It keeps the safety backups across container updates. The container makes the folder writable for its own user (ID 1000) at every start, so a folder Unraid creates as root works as it is.
6. Click **Apply**.

**Anywhere else (plain Docker)**

```bash
docker run -d --name ravebot --restart unless-stopped \
  -e DISCORD_BOT_TOKEN=... \
  -e POSTGRES_URL=postgresql://ravebot:PASSWORD@HOST:5432/ravebot \
  -e ADMIN_USER_IDS=123456789012345678 \
  -v ravebot-backups:/data/backups \
  ghcr.io/m4xxx/ravebot:latest
```

The volume keeps the safety backups the bot saves before a restore, a rebuild or the one-time import from Notion. Without it they are lost when the container is recreated.

The container starts as root only to hand the backup folder to its own user (ID 1000), then runs the bot as that user. Started with `--user 1000`, it skips that step; the folder must then already be writable for user 1000.

For the optional Notion mirror add `-e NOTION_API_KEY=...` and `-e NOTION_PARENT_PAGE_ID=...` before the image name.

| Variable | Required | What to put in |
|---|:---:|---|
| `DISCORD_BOT_TOKEN` | ✅ | Bot token from step 1 |
| `POSTGRES_URL` | ✅ | Connection string from step 3 |
| `NOTION_API_KEY` | – | Integration secret from step 2. Set together with `NOTION_PARENT_PAGE_ID` to turn the Notion mirror on |
| `NOTION_PARENT_PAGE_ID` | – | Page ID from step 2 |
| `ADMIN_USER_IDS` | ✅ | Your Discord user ID (several: separated by commas) |
| `GUILD_ID` | – | ID of your Discord server (right-click the server icon → **Copy Server ID**). Recommended: the bot then works only on this server and ignores any other. Without it the bot uses the only server it is on |
| `ADMIN_PAGE_PASSWORD` | – | Turns the [admin page](#-admin-page) on. A long random password |
| `ADMIN_PAGE_PORT` | – | Port of the admin page inside the container, default `8080` |
| `ADMIN_PAGE_HTTPS` | – | `true` serves the admin page over HTTPS only, with a certificate the bot creates and renews itself. Default `false` |
| `LOG_LEVEL` | – | `INFO` (default), `DEBUG`, `WARNING`, `ERROR` |
| `BACKUP_DIR` | – | Folder for the safety backups inside the container, default `/data/backups` (map it to a host folder or volume). The newest 10 are kept |

> The package `ghcr.io/m4xxx/ravebot` must be **public** for Unraid to pull it without a login. The repository owner sets this once under *GitHub → Packages → ravebot → Package settings → Change visibility*.

### Step 5: Check that it runs

Open the container log (**Docker** → container icon → **Logs**). A healthy start ends with:

```
Migrations complete.
asyncpg pool opened successfully.
Bot ready
```

If the bot exits instead, the log says why (a missing variable, an unreachable database or, with Notion turned on, a page that is not shared with the integration). See [Troubleshooting](docs/user-guide.md#8-troubleshooting).

With Notion turned on, the log also says when the bot finds its Notion databases again under your page (`Found existing Notion databases`). If the bot finds an empty database but filled Notion databases (for example after a lost database volume), it rebuilds PostgreSQL from Notion by itself and says so in the log channel.

### Step 6: Set it up in Discord

1. In your server run **`/setup`** in a channel only you can see.
2. Follow the steps: DJ channel, log channel, roles, event defaults (slots, start time, slot length), the schedule (interval, first date, events kept ready, default genre and location, rules), time zone and automatic invites.
3. Press **Activate**. The bot creates your first events and posts the first Lineup Update.

Until you press *Activate* the bot stays idle on purpose: no posts, no invites, no events. Give someone the DJ role to try the onboarding.

---

## 💾 Backups and recovery

| Situation | What to do |
|---|---|
| Keep a copy of everything | Admin page → **Data and backup** → **Download a backup**. One `.ravebot.json.gz` file with every table, including the admin accounts. |
| Go back to a backup | Admin page → **Data and backup** → **Restore a backup**. The file must come from the same RaveBot version. The bot saves a safety backup first, pauses bookings while it restores and then writes everything to Notion again. Notion pages made after the backup go to the Notion trash. |
| The database is lost, Notion still has the data | Start the bot on an empty database: it finds the Notion databases under `NOTION_PARENT_PAGE_ID` and rebuilds events, slots, DJs, logos and settings by itself. The admin page also has **Rebuild from Notion**. Admin accounts are not in Notion: the owners from `ADMIN_USER_IDS` work at once, other admins come back only from a backup file. |
| Notion is lost, the database is fine | The bot keeps working and the admin page shows **Notion databases not found**. If the integration only lost access, share the page again and restart the bot. If the databases are really gone, press **Create new databases**: the bot creates a new set and fills it from PostgreSQL. |
| A conflict or warning on the admin page | **Keep Postgres** or **Keep Notion** for a conflict, **Resync Postgres to Notion** for a warning. |

Safety backups land in `BACKUP_DIR` (default `/data/backups`, the newest 10 are kept). Only one restore, rebuild or import runs at a time, and bookings are paused while it runs.

---

## 🔄 Updating

Every release publishes a new image to GitHub Container Registry and a GitHub release with the changes.

| You want | Set the repository to | Update by |
|---|---|---|
| Always the newest release | `ghcr.io/m4xxx/ravebot:latest` | Unraid **Docker** tab → **Check for Updates** → **apply update** |
| A fixed version | `ghcr.io/m4xxx/ravebot:1.5.0` | Change the version number in the container and **Apply** |

The database updates itself: migrations run at every start. Read the [release notes](https://github.com/M4XXX/ravebot/releases) before you update. To go back to an older version, undo the database changes with the newer image first: see [Going back to an older version](docs/user-guide.md#going-back-to-an-older-version).

**Updating from a version that kept its data in Notion (1.1 and older):** map the backup folder first (see step 4). The first start saves a safety backup and copies events, slots and DJs from Notion into PostgreSQL once. Booking and edits are paused until that worked. If it fails (for example two events with the same title in Notion), the log channel says why: fix it in Notion, then press **Retry the import from Notion** on the admin page or restart the bot.

**Making a release (maintainers):** `scripts/release.sh 1.5.0` bumps the version, closes the changelog section, commits and tags. Then `git push origin main v1.5.0` starts the build. A version with a suffix such as `1.3.0-rc1` becomes a pre-release. Details are in the [developer guide](docs/developer-guide.md#7-automated-releases).

---

## 🪐 Admin page

Set `ADMIN_PAGE_PASSWORD` and open `http://YOUR-SERVER:PORT/`.

The landing page shows the server, a checklist of the bot's permissions and a tile with a status line for every area, with the event overview on top. Each area has its own page with a back link at the top and a **Back** button at the bottom.

- **Admins:** add admins by Discord user ID, remove them again, see who can use the commands. Each added admin has an **Edit** button with one switch per command (owners can always do everything); a **Default rights** tile covers admins without custom rights.
- **DJs:** search the list, add, edit and remove DJs, also guests without Discord, with logo upload. Enter either a Discord user ID or the unique Discord user name (never both); **Check** asks Discord whether the member is on the server. A name that is not on the server is saved as a guest and linked automatically when that member joins. Live previews show the DJ on the poster and in the lineup post.
- **Schedule:** switch scheduled events on or off, change the interval, the first date (date picker) and the number of future events (a new interval or first date shows its effects and rule conflicts first, with a choice per conflict or *Resolve all: keep the earlier rule*), set the default event name, genre and location, add, edit and remove rules, edit name, genre, location and note of upcoming events, switch on the clean-up of old lineup posts, and apply rule changes to upcoming events (**Apply to all**, **Apply selected** or **Keep all as they are**).
- **Event overview:** all upcoming events in one table (date, event, status, genre, location, one column per slot with its time, notes), hand-made events in a second table. Click an open slot to book a DJ from a searchable list, a DJ name to see the DJ's bookings and cancel the booking, or the status to cancel the whole event like `/cancel event`. **Show past events** and **Soonest first** / **Latest first** are remembered in the browser; past events are read only.
- **Booking rules:** the slot limit per DJ and the cancellation cutoff, each with an on/off switch.
- **Announcements:** channel and on/off switches, then a page each for the general announcement (posting rules and template) and the start announcement (template), with a check and a preview as Discord shows it before saving.
- **Discord events:** an on/off switch that applies at once (no Save button), the event description template, the font of the event pictures, and a live preview of a Discord event that updates while you type.
- **DJ applications:** the on/off switch, the application channel, the review switch, the switch for the application form, the open count and the declined applicants with a Clear button.
- **Poster:** settings, the drag and drop template editor with snapping guides, five poster formats, DJ logo size and balanced logo sizes, lineup parts placed independently, time colours, lines, frames and glow, shadow and gradient effects, a live preview with sample DJs or a real event and a full screen mode, and upload cards for the club logo, the QR code and fonts.
- **Data and backup:** download a backup, restore one from a file, and export chosen DJs to a file or import such a file from another RaveBot (a preview per DJ with Keep old or Use new; bookings are never touched).
- **Notion sync** (with Notion turned on): last sync, changes waiting for Notion, errors, open conflicts and warnings with their choices, **Resync all to Notion**, **Rebuild from Notion**, and **Retry the import from Notion** while the bot is paused after a failed one-time import.

Every field shows its limit and checks your input while you type; the page works without JavaScript, except the instant Discord events switch and the live previews. Restore, rebuild, resync, new databases, poster template changes, cancelling a booking or an event and the conflict choices each have a confirm step. The page uses plain HTTP unless you set `ADMIN_PAGE_HTTPS=true`. Either way, use it on your local network only and never expose it to the internet. Details: [user guide](docs/user-guide.md#77-the-admin-page).

---

## ⌨️ Commands

All admin commands work on the server only (not in DMs).

| Command | Who | What it does |
|---|---|---|
| `/setup` | Admin | Guided setup; run it again to change settings |
| `/config show` | Admin | Show all settings and the bot status |
| `/create event` | Admin | Create an event for a date, optionally with its own name, genre, location and note |
| `/edit event` | Admin | Set or clear the genre, location and note of an event |
| `/schedule show`, `/schedule default`, `/schedule apply` | Admin | Show defaults, rules and next events; set a default genre or location; review rule changes for upcoming events |
| `/schedule rule add`, `/schedule rule edit`, `/schedule rule remove` | Admin | Manage rules that set the genre or location of every n-th scheduled event |
| `/post lineup update` | Admin | Post the lineup of the next (or a chosen future) event |
| `/poster show`, `/poster enable`, `/poster disable`, `/poster channel` | Admin | Event posters: settings, switch, image channel |
| `/announcements poster` | Admin | Attach the approved poster to general or start announcements or not |
| `/book dj slot` | Admin | Book a slot for any DJ, also a guest |
| `/cancel dj slot` | Admin | Free any booking |
| `/invite dj` | Admin | Ask one DJ by DM to take a slot of an event |
| `/cancel event` | Admin | Cancel an upcoming event and tell its booked DJs |
| `/dj add`, `/dj edit`, `/dj remove` | Admin | Add, change or delete a DJ, also guests without Discord |
| `/list all djs` | Admin | List all DJs and who gets automatic invites |
| `/automatic dj booking` | Admin | Put a DJ into or out of the automatic invites |

DJs do not use commands: they talk to the bot in the DMs and press buttons.

---

## 📚 Documentation

- [User guide](docs/user-guide.md): prerequisites, optional Notion mirror, hand edits and conflicts, backups, deployment (Unraid, Compose, Podman), setup walkthrough, troubleshooting
- [Developer guide](docs/developer-guide.md): architecture (outbox, mirror worker, sync cycle), local setup, tests, project structure, migrations, releases
- [Changelog](CHANGELOG.md)

## 🧱 Built with

[disnake](https://docs.disnake.dev/) · [aiohttp](https://docs.aiohttp.org/) · [asyncpg](https://magicstack.github.io/asyncpg/) · [httpx](https://www.python-httpx.org/) · [Pillow](https://python-pillow.org/) · [Notion API](https://developers.notion.com/) · PostgreSQL 16 · Docker · [uv](https://docs.astral.sh/uv/)

## 📄 License

Copyright © 2026 M4XXX.

RaveBot is licensed under the [GNU AGPL-3.0](LICENSE):

- **Free to use and change**, including commercially, as long as you follow the AGPL.
- **Share changes:** if you distribute a changed version, or run one as a service others use over a network (for example a Discord bot), you must offer your users the full source under the AGPL.
- **Credit:** keep the copyright and license notices.

This is a summary; the [LICENSE](LICENSE) text is what applies. To use RaveBot without these obligations, for example in a closed-source product, ask for a paid commercial license: see [COMMERCIAL-LICENSE.md](COMMERCIAL-LICENSE.md). Third-party dependencies keep their own licenses.
