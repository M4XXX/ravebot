# RaveBot - User Guide

Operator reference for deploying and configuring RaveBot.

---

## Table of Contents

1. [Prerequisites](#1-prerequisites)
2. [Notion Setup (optional)](#2-notion-setup-optional)
3. [Environment Variables](#3-environment-variables)
4. [Deployment: Unraid (Primary)](#4-deployment-unraid-primary)
5. [Deployment: Docker Compose](#5-deployment-docker-compose)
6. [Deployment: Podman](#6-deployment-podman)
7. [First-Run Setup and Commands](#7-first-run-setup-and-commands)
8. [Troubleshooting](#8-troubleshooting)
9. [The Admin Log Channel](#9-the-admin-log-channel)

---

## 1. Prerequisites

Before deploying RaveBot you need:

- **Discord Application** - a bot account with a token from [discord.com/developers/applications](https://discord.com/developers/applications).
  > **Critical:** Under **Bot** → **Privileged Gateway Intents**, enable **Server Members Intent**. Without it, `on_member_update` never fires and DJ onboarding never triggers automatically.

  > **One server only:** RaveBot runs one rave on one Discord server. Under **Bot**, turn **Public Bot** off so nobody else can add it to another server. Set `GUILD_ID` to your server's ID (see section 3): the bot then works only there and ignores any other server. Without `GUILD_ID` and on several servers it does nothing and logs a warning.
- **Notion account (optional)** - a Notion workspace with an internal integration, created at [notion.so/my-integrations](https://www.notion.so/my-integrations). Without it the bot runs on PostgreSQL alone.
- **PostgreSQL 16** - a PostgreSQL instance reachable from the bot container. It holds all of the bot's data (events, slots, DJs, settings). On Unraid this is typically a separate PostgreSQL Docker container.
- **Docker** (or Podman) on your host machine.

---

## 2. Notion Setup (optional)

PostgreSQL is the source of truth: the bot reads and writes events, slots, DJs and settings only there. Notion is an optional mirror and backup. When you give the bot a Notion integration, it writes every change to Notion in the background and picks up hand edits from there. A slow or unreachable Notion never delays a booking or any other reply.

**Without Notion:** leave `NOTION_API_KEY` and `NOTION_PARENT_PAGE_ID` empty. The bot then makes no Notion calls, starts normally, and the admin page has no Notion sync tile. Backup and restore on the admin page still work. If you add both variables later, the bot creates the Notion databases and fills them from PostgreSQL.

You do not build the databases yourself: you give the bot one empty page, and on its first start the bot creates the databases and views under that page.

### 2.1 Create an Integration

1. Go to [notion.so/my-integrations](https://www.notion.so/my-integrations) and click **New integration**.
2. Name it (e.g. "RaveBot"), select your workspace and set the type to **Internal**.
3. Under **Capabilities**, enable **Read content**, **Insert content** and **Update content**.
4. Save, then copy the **Internal Integration Secret**. This is your `NOTION_API_KEY`.

### 2.2 Create and Share the Parent Page

1. Create one new, empty page in your workspace (e.g. "RaveBot").
2. Open the page menu (`...` top right) → **Connections** → add your integration.

The bot can only see pages that are shared with the integration. If this step is missing, the bot stops at startup with: *"Cannot use the Notion parent page: share the page with your integration (page menu > Connections) and check NOTION_API_KEY and NOTION_PARENT_PAGE_ID."*

### 2.3 Find the Parent Page ID

Open the page in Notion (or **Share** → **Copy link**). The URL looks like:

```
https://www.notion.so/yourworkspace/RaveBot-0123456789abcdef0123456789abcdef
```

The page ID is the 32-character hex string at the end of the URL (after the last `-`, before any `?`). Set it as `NOTION_PARENT_PAGE_ID`.

### 2.4 What the Bot Creates

On the first start the bot creates four databases under the parent page (Events, Slots and DJs below, plus Bot data, see 2.10):

**Events** - one row per event

| Property | Type | Notes |
|---|---|---|
| `ID` | Title | Unique event ID, format `YYYY-MM-DD <name>`, e.g. `2026-11-14 Rave Night` |
| `Date` | Date | Two events may share a date |
| `Status` | Select | Planning not started, Planning stage, Ready, Done, Canceled |
| `Genre` | Text | Optional, up to 40 characters. A hand edit counts as set by hand |
| `Location` | Text | Optional, up to 80 characters; added automatically to an existing database. A hand edit counts as set by hand |
| `Notes` | Text | Optional, the event note, up to 300 characters |
| `Slots` | Number | Number of DJ slots |
| `Start` | Text | Start of slot 1, `HH:MM` (24 h), local time (see 2.8) |
| `Slot length` | Number | Minutes per slot |

**Slots** - one row per slot of an event

| Property | Type | Notes |
|---|---|---|
| `Event` | Relation → Events | The event this slot belongs to |
| `Slot number` | Number | 1 to `Slots` |
| `DJ` | Relation → DJs | Empty = open slot |
| `Time` | Formula | Event start + (slot number − 1) × slot length |
| `Slot status` | Formula | Open or Booked |

The Slots database also has a few helper columns (`Name`, `Event start`, `Event slot length`, `Event date`) that the formulas and rollups need. Leave them alone.

**DJs** - one row per DJ

| Property | Type | Notes |
|---|---|---|
| `DJ name` | Title | |
| `Discord name` | Text | Refreshed by the bot when it changes; edits are overwritten |
| `Discord ID` | Text | Links the row to a Discord account; empty for guest DJs |
| `VRChat name` | Text | Optional |
| `Logo` | Files | Optional |
| `Link` | URL | Primary stream link |
| `Alternative link` | URL | Optional |
| `Events booked` | Rollup | Events where the DJ holds at least one slot |
| `Last booked` | Rollup | Latest event date of the DJ's slots |

It also creates three views:

- **Overview** (Events): sorted by Date, newest first.
- **Lineup** (Slots): grouped by event (newest first), sorted by slot number, showing Slot number, Time and DJ.
- **All DJs** (DJs): sorted by Last booked, showing name, Discord name, VRChat name, links, Events booked and Last booked.

The bot never recreates what already exists. On every start it checks the databases, adds missing properties and leaves your own views, columns and edits in place. The three views are created once; a view you delete later is not re-created, except when the bot creates a fresh set of databases (see 2.7), which gets new views. A DJ gets a row in DJs when they onboard or the DJ is changed; if that row was deleted, the bot reports a warning (see 2.9) and writes it again on a resync.

### 2.5 Adding an Event by Hand

The bot keeps the configured number of future events itself (the number is set in `/setup`, step Events kept ready; scheduling can be turned off there). To add one by hand, create a row in **Events** (or run `/create event`) and fill in:

- `ID` - `YYYY-MM-DD <name>`, e.g. `2026-12-31 New Year Rave`. Must be unique.
- `Date`
- `Slots` - e.g. `6`
- `Start` - `HH:MM` local time, e.g. `20:00`
- `Slot length` - minutes, e.g. `60`

On the next poll (every five minutes) the bot creates the Slots rows for the event. Later changes to `Slots`, `Start` or `Slot length` follow the rules in 2.6.

### 2.6 Editing in Notion by Hand

The bot picks up hand edits on its next poll (every five minutes, only while the bot is active). It checks every edit the same way as the equivalent command, applies it to PostgreSQL and posts an `Applied from Notion` entry in the log channel. What the bot applies:

- **Book by hand:** pick a DJ in the `DJ` cell of an open slot. The slot must be free and the DJ must be in the bot's DJ list. The DJ gets a DM, the lineup updates and the log channel shows the booking.
- **Free a slot by hand:** clear the `DJ` cell. The bot frees the slot like a cancellation and the DJ gets a DM.
- **Replace a DJ:** enter another DJ over a booked one. The bot removes the old DJ (DM) and books the new one.
- **Guest DJs:** a DJ row without a `Discord ID` can be booked by hand. It gets no DM; the slot just shows the name.
- **New DJ:** a new row in DJs passes the same checks as `/dj add` (name, links, unique name). A row that fails them is not applied (see 2.9).
- **New event:** a new row in Events passes the same checks as `/create event` (valid date, unique `ID`, slots, start, slot length). The bot creates its Slots rows and writes a `Bot ID` into the row. Do not change `Bot ID`.
- **Changed values:** `Date`, `Start`, `Slot length`, `Slots`, `Genre`, `Notes`, `Status`, DJ name, links and VRChat name. `Start`, `Slot length` and lowering `Slots` below a booked slot are refused while a slot of the event has a DJ (see 2.9). Setting `Status` to `Canceled` or `Done` in Notion is applied as a plain status change: the bot stops using the event, but it sends no DMs and frees no slots. Use `/cancel event` for the full cancellation.

The DJ logo is written from the bot to Notion only. Changing `Logo` in Notion changes nothing in the bot.

### 2.7 If Databases Were Deleted

If one of the bot's databases is deleted or moved to the trash, or the integration lost access to it, the bot does **not** replace it on its own. It keeps running with booking and the lineup paused, and posts "Notion databases not found" to the admin log channel. Then:

- If the integration only lost access: share the Notion page with it again and restart the bot.
- If the databases were deleted on purpose: open the [admin page](#77-the-admin-page) and press **Create new databases**. After a confirmation the bot creates a fresh set of all four databases and their views right away, no restart needed, and writes everything from PostgreSQL into them. Data in the old databases stays where it is.
- If PostgreSQL itself was lost and the Notion databases still exist: start the bot with the same `NOTION_PARENT_PAGE_ID`. It finds the databases Events, Slots, DJs and Bot data under that page again and rebuilds PostgreSQL from them (see 2.11).

Do not rename or move the databases away from the parent page: the bot finds them again by title.

### 2.8 Time Zone

All start times are local wall-clock times, not UTC. The default zone is `Europe/Berlin`: an event at `21:00` starts at 21:00 CET in winter and 21:00 CEST in summer, so 21:00 stays 21:00 all year. The `Start` column and the day an event counts as "today" use this zone. The lineup post, booking menus and messages show times as Discord timestamps, so every reader sees the time in their own time zone; Notion and the admin page show the time of this zone as plain text. The zone is stored in the setting `timezone` and is changed in `/setup` (Time zone step: pick a zone or press **Other** and enter a name such as `Europe/Berlin`). Changing it moves the real start of existing events, because their `Start` text is kept as it is.

### 2.9 Conflicts and Warnings

The bot never applies a risky hand edit silently. It posts an entry in the log channel and lists the case on the **Notion sync** page of the [admin page](#77-the-admin-page).

**Conflict** (`Changed in the bot and in Notion`): you edited something in Notion while the bot had its own change to the same booking, DJ or event that Notion did not have yet. The entry shows both versions. On the admin page choose:

- **Keep Postgres** - the bot's version wins and is written to Notion; your Notion edit is overwritten.
- **Keep Notion** - your Notion edit is applied to the bot after the same checks as a command. If the checks fail, the conflict stays open.

Only that one booking, DJ or event waits; everything else keeps syncing. If nobody decides within 24 hours, the bot's version wins automatically and the log channel says `Postgres kept after 24 h`. While the bot is idle (before `/setup` is finished) conflicts do not expire.

**Warning** (`Notion edit not applied`): the bot did not apply the edit and changed nothing. Typical cases are a hand-made slot page that names another DJ than the one booked in the bot (the bot keeps its booking and overwrites the page), a change to a slot of a past event, a deleted page, a changed event `ID`, `Discord ID` or `Slot number`, a duplicate page, a new row that fails the checks, a `Start` or `Slot length` change while a slot is booked, many records missing at once, or an empty or unreadable Notion. Fix it in Notion (the next poll tries again), or choose **Resync Postgres to Notion** on the admin page to write the bot's version back. A warning does not stop that record from syncing the bot's changes to Notion.

### 2.10 Bot Data Is Read-Only

The fourth database, **Bot data**, is a backup of the bot's own state: settings, open DJ conversations, invite and reminder history, setup drafts and similar records, one row per record with a JSON payload. It is for restoring only. Hand edits there are ignored and overwritten at the next sync, and a row you add is moved to the trash. Admin accounts, secrets and logs are never written to Notion.

### 2.11 Backup, Restore, Rebuild and Resync

All of these live on the [admin page](#77-the-admin-page). Each destructive action asks for a confirmation first.

- **Download a backup:** one file (`ravebot-<date>.ravebot.json.gz`) with the whole database: events, slots, DJs with logos, settings and the admins added on the page. It works with or without Notion.
- **Restore a backup:** upload such a file. The bot saves a safety backup of the current data first (in the folder `BACKUP_DIR`, default `/data/backups`, the newest 10 are kept; map that folder to a host folder or volume, or the safety backups are lost when the container is recreated), then replaces the whole database in one step. Bookings and edits are refused while it runs, and a file from a newer bot version, or one that unpacks to more than 1 GB, is refused. A backup made with an older bot version is accepted: the bot moves the database to that version, loads the file and migrates the data to the current version (the message says so). If the migration fails, the data from before the restore is put back; in the rare case that this fails too, the bot stays paused, the safety backup is in the backup folder, and a restart repeats the migration. With Notion set up, everything is written to Notion again afterwards. Changes made since the backup are lost, also in Notion: on the first sync after the restore, events, DJs and slots that were added in Notion after the backup are moved to the Notion trash and listed as warnings (`... was made in Notion after the restored backup`). To keep one, restore its page from the Notion trash; the next sync takes it in as a hand edit.
- **Rebuild from Notion:** for a lost PostgreSQL. The bot saves a safety backup, then replaces events, slots, DJs with logos, settings and Bot data with what Notion holds. Changes still waiting for Notion and open conflicts are dropped. Admins added on the page are not in Notion: the owners from `ADMIN_USER_IDS` keep working, the others come back only from a backup file. If the rebuild finds unusable rows (for example two events with the same `ID`), it changes nothing and lists them.

The log channel says what happened. A rebuild you start yourself (`Database rebuilt from Notion`) lists how many events and DJs were replaced, what was discarded and the name of the safety backup. A rebuild the bot starts by itself (`Database was empty: rebuilt from Notion`, posted as a warning) says what triggered it, whether the database had no tables before the start, what was restored and what is not stored in Notion: added admins, admin rights, admin history, DJ applications, posters and poster settings and announcement rules.
- **Resync all to Notion:** writes every event, DJ and slot to Notion again. Use it after fixing a Notion problem; hand edits not yet taken over are overwritten.
- **Transfer DJs:** export chosen DJ profiles to a file and import them into another bot. It adds DJs and never replaces the database; see **Transfer DJs** in 7.7.

**First start after updating from a version that kept its data in Notion:** the bot saves a safety backup, imports events, slots and DJs from Notion once, and posts the result in the log channel (`Data imported from Notion`). Until the import works, booking and edits are paused and the Notion sync is off. If it fails, fix the listed rows in Notion and press **Retry the import from Notion** on the admin page, or restart the bot. If the bot cannot find its Notion databases on this first start (for example the page is no longer shared with the integration), it stays paused too: share the page again and press **Retry the import from Notion**, or create new databases on the admin page. If PostgreSQL is empty and Notion holds events, the bot rebuilds from Notion instead. A booked slot whose DJ page cannot be read keeps the booking the bot already had; if there is none, the import stops and lists the slot.

---

## 3. Environment Variables

Copy `.env.example` to `.env` and fill in your values. **Never commit `.env` to version control.**

| Variable | Required | Default | Description |
|---|---|---|---|
| `DISCORD_BOT_TOKEN` | Yes | - | Bot token from Discord Developer Portal |
| `POSTGRES_URL` | Yes | - | PostgreSQL connection string: `postgresql://user:pass@host:5432/dbname` |
| `NOTION_API_KEY` | No | - | Internal Integration Secret of your Notion integration (see [section 2.1](#21-create-an-integration)). Set together with `NOTION_PARENT_PAGE_ID` to turn the Notion mirror on; without both the bot runs on PostgreSQL alone |
| `NOTION_PARENT_PAGE_ID` | No | - | 32-character ID of an empty Notion page shared with the integration; the bot creates its databases under it |
| `ADMIN_USER_IDS` | Yes | - | Comma-separated Discord user IDs of the owners: they are always admins and cannot be removed on the admin page |
| `GUILD_ID` | No (recommended) | - | ID of the Discord server the bot works on (17 to 20 digits; right-click the server icon, **Copy Server ID**). Commands, buttons and member events from any other server are ignored. Without it the bot uses the only server it is on; on several servers it does nothing and logs a warning until `GUILD_ID` is set. A wrong value stops the start with a message |
| `ADMIN_PAGE_PASSWORD` | No | - | Password of the admin page. While empty, the page is off. Choose a long random value |
| `ADMIN_PAGE_PORT` | No | `8080` | Port of the admin page inside the container (1 to 65535) |
| `ADMIN_PAGE_HTTPS` | No | `false` | `true`: the admin page answers only `https://`, with a certificate the bot creates and renews itself (see [section 7.7](#77-the-admin-page)) |
| `LOG_LEVEL` | No | `INFO` | Log verbosity: `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `BACKUP_DIR` | No | `/data/backups` | Folder for the safety backups saved before a restore, a rebuild or the one-time import from Notion (the newest 10 are kept). Map it to a host folder or volume so the files survive a container recreate. The container makes the folder writable for its own user (ID 1000) at every start; started with `--user 1000` the folder must already be writable for that user |
| `DB_POOL_MIN` | No | `5` | Minimum asyncpg connection pool size |
| `DB_POOL_MAX` | No | `20` | Maximum asyncpg connection pool size |

The key `GUILD_ID` is not read by the bot. If it is still in your `.env` or container settings, you can delete it.

**Finding your Discord user ID:** Enable Developer Mode in Discord (**Settings** → **Advanced** → **Developer Mode**), then right-click your username and select **Copy User ID**.

**Finding your Notion parent page ID (only with Notion):** See [section 2.3](#23-find-the-parent-page-id) above.

---

## 4. Deployment: Unraid (Primary)

### Step 1: The Docker image

Every release is published as a ready-made image on GitHub Container Registry: `ghcr.io/m4xxx/ravebot`. You do not build anything yourself.

| Tag | Meaning |
|---|---|
| `latest` | The newest release (not pre-releases) |
| `1.1.0` | Exactly that release |
| `1.1` | The newest patch release of that minor version |

> The package must be **public** so Unraid can pull it without a login. The repository owner sets this once: *GitHub → profile → Packages → ravebot → Package settings → Change visibility → Public*.

To build the image yourself instead (for example from a fork), see [Docker build in the developer guide](developer-guide.md#5-manual-docker-build--release).

### Step 2: Install the template (optional shortcut)

The repository contains an Unraid template with all variables. On the Unraid terminal:

```bash
wget -O /boot/config/plugins/dockerMan/templates-user/ravebot.xml \
  https://raw.githubusercontent.com/M4XXX/ravebot/main/unraid/ravebot.xml
```

Then **Docker** → **Add Container** → **Template** → **RaveBot** (under *User templates*) and continue with step 4. Skip this step if you prefer to add the container by hand.

### Step 3: Add the Container in Unraid Docker UI

1. In Unraid, go to **Docker** → **Add Container**
2. Set **Name**: `ravebot`
3. Set **Repository**: `ghcr.io/m4xxx/ravebot:latest` (or a fixed version such as `ghcr.io/m4xxx/ravebot:1.1.0`)
4. Set **Network Type**: `bridge`
5. Port mappings: leave them empty if you do not use the admin page. To use it, add a **Port** with container port `8080` (the value of `ADMIN_PAGE_PORT`; change it only together with that variable) and a free host port (for example `8080` or `8095`), and set the variable `ADMIN_PAGE_PASSWORD` in step 4 (see [section 7.7](#77-the-admin-page))

### Step 4: Configure Environment Variables

In the Add Container form, click **"Add another Path, Port, Variable, Label or Device"** → **Variable** for each:

| Key | Example Value |
|---|---|
| `DISCORD_BOT_TOKEN` | `your_bot_token` |
| `POSTGRES_URL` | `postgresql://ravebot:pass@192.168.1.100:5432/ravebot` |
| `NOTION_API_KEY` | `your_notion_integration_secret` (optional, with the next row) |
| `NOTION_PARENT_PAGE_ID` | `your_notion_parent_page_id` (optional) |
| `ADMIN_USER_IDS` | `123456789012345678` |
| `ADMIN_PAGE_PASSWORD` | `a_long_random_password` (only for the admin page) |
| `LOG_LEVEL` | `INFO` |

Use your Unraid server's internal IP (e.g. `192.168.1.x`) for `POSTGRES_URL`, not `localhost` - containers on bridge networks cannot use `localhost` to reach other containers.

### Step 5: Start the Container

Click **Apply**. Unraid pulls the image and starts the container. Check container logs in Unraid (**Docker** → click the container icon → **Logs**) for the startup sequence:

```
Migrations complete.
asyncpg pool opened successfully.
Bot ready
```

If you see these three lines, the bot is running correctly.

### Updating the container

- **Repository `...:latest`:** on the **Docker** tab click **Check for Updates**, then apply the update of `ravebot`. Unraid pulls the newest release and restarts the container. The database updates itself at the start.
- **Repository with a version (`...:1.1.0`):** change the version in the container settings and click **Apply**.
- Read the [release notes](https://github.com/M4XXX/ravebot/releases) first. Your variables and the data in PostgreSQL and Notion stay as they are. The first start after the update to PostgreSQL as the source of truth imports your Notion data once (see 2.11).
- Stopping or updating the container shuts the bot down cleanly: it closes the Discord connection, the admin page and the database connections within a few seconds.

### Going back to an older version

A newer version updates the database when it starts. An older image does not know these changes and refuses to start ("Can't locate revision ..." in the log). Undo the database changes with the **newer** image first, then switch:

1. Download a backup on the admin page (**Data & backup**), just in case.
2. While the newer version still runs, open its console (Unraid: **Docker** tab, click the icon, **Console**; Docker: `docker exec -it ravebot sh`) and run, with the revision of the version you go back to from the table below:
   ```
   python -m alembic -c alembic.ini downgrade 0029
   ```
3. Change the repository to the older version (for example `ghcr.io/m4xxx/ravebot:1.4.0`) and click **Apply**.

| Going back to | Revision |
|---|---|
| 1.4.0 | `0029` |
| 1.3.0 | `0024` |
| 1.2.0 | `0016` |

Going back drops what only the newer version knows: to 1.4.0 the DJ applications, admin history and event names; to 1.3.0 also the admin rights, Discord event settings and saved poster presets; to 1.2.0 also the posters, the events, slots, rules and announcements in PostgreSQL (1.2 keeps events in Notion). A backup made by a newer version cannot be restored into an older one.

---

## 5. Deployment: Docker Compose

For deployments using Docker Compose (e.g. on a VPS or home server), use the following compose file that includes both the bot and its PostgreSQL database:

```yaml
version: "3.9"
services:
  postgres:
    image: postgres:16
    restart: unless-stopped
    environment:
      POSTGRES_USER: ravebot
      POSTGRES_PASSWORD: ravebot
      POSTGRES_DB: ravebot
    volumes:
      - postgres_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ravebot"]
      interval: 10s
      timeout: 5s
      retries: 5

  bot:
    image: ghcr.io/m4xxx/ravebot:latest
    restart: unless-stopped
    depends_on:
      postgres:
        condition: service_healthy
    env_file:
      - .env
    environment:
      POSTGRES_URL: postgresql://ravebot:ravebot@postgres:5432/ravebot

volumes:
  postgres_data:
```

Create a `.env` file in the same directory (fill in your values):

```env
DISCORD_BOT_TOKEN=your_bot_token_here
NOTION_API_KEY=your_notion_integration_secret
NOTION_PARENT_PAGE_ID=your_notion_parent_page_id
ADMIN_USER_IDS=your_discord_user_id
LOG_LEVEL=INFO
```

Start:

```bash
docker compose up -d
```

Stop:

```bash
docker compose down
```

> **Note:** The `POSTGRES_URL` in the compose file above uses the service name `postgres` as the hostname - Docker Compose networking resolves this automatically. Do not copy this value into your `.env` when using the Unraid or standalone Docker approach.

---

## 6. Deployment: Podman

Podman is a drop-in Docker replacement. All `docker` commands in this guide work identically with `podman`. Either use:

```bash
alias docker=podman
```

or substitute `podman` for `docker` in every command.

**Rootless Podman note:** When running Podman rootless and your PostgreSQL is on the same host (not in a container), use `host.containers.internal` instead of `localhost` in `POSTGRES_URL`:

```env
POSTGRES_URL=postgresql://ravebot:ravebot@host.containers.internal:5432/ravebot
```

---

## 7. First-Run Setup and Commands

### 7.1 The idle bot

After a fresh deploy the bot is idle until an admin finishes `/setup`. While idle it does the following:

- It sends no lineup posts, invites, reminders or onboarding DMs, and the Notion poll and sync do not run.
- Buttons and menus under old messages answer privately: "I can't answer right now. Please try again later."
- A DJ who writes the bot a DM gets the same sentence. Nothing is logged.
- Admin commands other than `/setup` and `/config show` answer privately: "The bot is not active yet. Run /setup to finish the setup."
- When the bot starts idle, it sends every admin (`ADMIN_USER_IDS` and added admins) a DM: "RaveBot is not set up yet. Run /setup in the channel where you want to do it." The DM goes out once per start. If an admin has DMs from server members turned off, the bot only writes a warning to the container log.

A server that already has both a DJ channel and a log channel stored (set up before `/setup` existed) counts as active, so an update does not interrupt it.

### 7.2 The `/setup` walkthrough

Run `/setup` in the channel where you want to set up (admins only). The bot posts one wizard message and edits it step by step. The wizard survives a restart; running `/setup` again while it is open links to the open message.

1. **Welcome and checks.** Shows whether the Discord connection and the database work and, when Notion is set up, the four Notion databases. The bot stays idle until you press **Activate** at the end.
2. **DJ channel.** Pick the channel for the Lineup Update and the `Book a slot` button. The bot checks it can send messages and embeds there.
3. **Log channel.** Pick the channel for bookings, new DJs, problems and DJ messages. Only organizers should see it. The same permission check runs.
4. **Roles.** Pick the DJ role (the welcome DM goes to members who get it) and the invites role (the bot gives it to DJs who want automatic invites). The two roles must differ, `@everyone` and integration roles are refused, and the bot's own role must be above both. A button can create the invites role (default name `Active Booking`). Any role selection needs the Manage Roles permission: the bot refuses roles it cannot manage.
5. **Event settings, one step each.** Every step has a dropdown with common values and an **Other** button for your own value. On the start time step the button is called **Custom time** and takes any time, such as `19:30`.
   - **Slots per event** (1 to 100), **Start time** (local, `HH:MM`) and **Slot length** (minutes, 1 to 1440). They are the defaults for every event the bot creates, scheduled or by hand.
   - **Scheduled events** (On or Off). Turn it off if you only create events by hand with `/create event`. The bot is then fully set up and creates no events by itself, and the next three steps are skipped.
   - **Event interval** (days between two scheduled events, 1 to 365).
   - **First event.** Pick the date of the first scheduled event, for example next Saturday; the next ones follow every interval days. Choose "As soon as the interval allows" to start one interval after the day of setup. The date must be today or later.
   - **Events kept ready** (future scheduled events the bot keeps, 1 to 52).
   - **Default genre** and **Default location** (optional). Scheduled events get them when no rule sets a value.
   - **Rules** (optional). Add rules such as "every 2nd event: location Hall B", see [7.3](#73-commands) and [7.8](#78-event-names-genre-location-notes-and-rules).
   - **Time zone** (default `Europe/Berlin`).
6. **Automatic invites.** Turn invites on or off, how many days before an event the bot starts asking, and the hours it waits between two invites to the same DJ.
7. **DJ Management channel (optional).** Pick a channel for the lineup of each fully booked event. Use a staff-only channel. Skip it or press **Clear** to keep the feature off. If fully booked events already exist, the wizard asks whether to post all of them or only new ones, see [7.9](#79-dj-management-lineup-message).
8. **Announcement channel (optional).** Pick the channel for event announcements. Skip it or press **Clear** to keep announcements off. See [7.11](#711-event-announcements).
9. **Event posters (optional).** Pick the poster image channel (text or announcement channel) and switch posters on with the **Posters** button. The step lists what is still missing (DJ Management channel, image channel, Message Content Intent, channel permissions); **Next** always works, and posters start once everything is met. When you set the channel or switch posters on, the bot starts reading the image channel at once. See [7.12](#712-event-posters).
10. **Booking rules.** Two switches and two numbers: the slot limit per DJ and event, and the cancellation cutoff. Press a toggle button to switch a rule on or off and **Change** to set the numbers. See [7.10](#710-booking-rules).
11. **Discord events (optional).** Switch Discord events on or off. The step shows whether the bot has the Create Events or Manage Events permission. See [7.13](#713-discord-events).
12. **DJ applications (optional).** Switch DJ applications on, pick the application channel and choose whether an admin reviews each application. The step lists what is still missing; applications stay off until it is set. See [7.14](#714-dj-applications).
13. **Summary.** Lists everything (including the DJ Management channel, the announcement and poster settings, the booking rules and the Discord events switch). **Activate** writes the settings, switches the bot on, creates the missing future events and posts the first Lineup Update (it reports how many events it created and whether it posted). The channels and roles must be chosen first.

Nothing is stored until Activate. Defaults: 6 slots, 20:00, 60 minutes, scheduling on, every 7 days, first event as soon as the interval allows, 6 events ahead, invites on, 14 days before, 12 hours wait, booking rules on (2 slots per DJ and event, cancellation closes 60 minutes before the start).

**Changing settings later.** Run `/setup` again. An active bot answers with a **Change settings** button. The wizard then starts from the stored values and ends with **Save** instead of Activate. Save only stores the values: it creates no events and posts nothing. Two warnings can appear in the summary: a changed time zone moves the real times of existing events, and a changed invites role does not move members to the new role.

**Roles without the wizard.** If no role was stored (older setup), the bot uses a role named `DJ` for onboarding and `Active Booking` for invites. Once `/setup` stores roles, the stored ones are used.

Finally, with Notion set up, check that the Events, Slots, DJs and Bot data databases appeared under your Notion parent page, and use `/config show` to review all settings and the bot status (`active` or `idle`).

### 7.3 Commands

All commands are for admins: the user IDs in `ADMIN_USER_IDS` plus the admins added on the [admin page](#77-the-admin-page). Added admins can use every admin command, including `/setup`. The commands work on the server only, not in DMs. Others see "You don't have permission to use this command."

| Command | What it does |
|---|---|
| `/setup` | Guided setup; re-run it with **Change settings** to edit settings. Works while idle. |
| `/config show` | Shows every setting (stored value or default) and the bot status. Works while idle. |
| `/create event date:<YYYY-MM-DD> [slots] [start] [slot_minutes] [name] [genre] [location] [note]` | Creates an event by hand. `slots`, `start` (`HH:MM`) and `slot_minutes` are optional and default to the setup values, so each event can differ. `name` is optional and defaults to the event name set on the Schedule page. `genre`, `location` and `note` are optional; rules never apply to hand-created events. Works with scheduling on or off; scheduled events ignore it: it neither counts toward the events kept ready nor moves the schedule. |
| `/edit event event:<event> [name] [genre] [location] [note] [clear]` | Sets the name, genre, location or note of an event. `clear` removes one value: the name goes back to the default name; for the genre and location a scheduled event goes back to the rules, a manual event gets an empty field. |
| `/schedule show` | Shows the defaults, the rules and the next 10 events with their genre and location (`set by hand` marks hand values). |
| `/schedule default field:<genre/location> [value]` | Sets the default; no value clears it. |
| `/schedule rule add field value every start` | Adds a rule: every `every`-th scheduled event (1 to 52), counted from the event picked in `start`, gets the value. |
| `/schedule rule edit rule [value] [every] [start]`, `/schedule rule remove rule` | Changes or removes a rule. |
| `/schedule apply` | Lists upcoming events that differ from the rules and lets you choose (see 7.8). |
| `/post lineup update [event:<event id>]` | Posts the lineup of the next event with open slots, or of a chosen future event (also a fully booked one), in the DJ channel. |
| `/book dj slot event:<event> slot:<number> dj:<member>` or `guest:<name>` | Books a DJ into a slot without asking for confirmation. Use `dj` for a server member, or `guest` to pick a DJ from the DJ list by name (also DJs without Discord). A slot that no longer exists (the event was deleted or has fewer slots now) is refused. |
| `/cancel dj slot event:<event> slot:<number> dj:<member>` or `guest:<name>` | Frees a DJ's slot. |
| `/invite dj event:<event> dj:<member>` | Sends one DJ from the DJ list the invite DM for an event with open slots (**Pick a Slot** / **Not this time**, 12 hours), also when automatic invites are off. The DJ then counts as already asked for that event; the automatic queue and timing stay as they are. Refused if the DJ was already asked, already plays there or is at the slot limit. The DJ's answer is posted in the log channel. A new right, off for admins until switched on. |
| `/cancel event event:<event>` | Cancels an upcoming event after you confirm. The event gets the status `Canceled` and its bookings are removed (Notion follows in the background). Booked DJs are told by DM; DJs the bot cannot reach (closed DMs, guests without Discord) are listed in the log channel so you can tell them yourself. If at least one DJ was booked, the DJ channel gets a notice. With scheduling on, one new event is added at the end of the schedule; the canceled date stays empty. |
| `/dj add name:<name> link:<stream link> [backup_link] [vrchat_name] [logo] [discord_user]` | Adds a DJ to the DJ list. Leave `discord_user` empty for a guest who has no Discord account. `logo` is an optional PNG or JPEG up to 5 MB. |
| `/dj edit dj:<name> [name] [link] [backup_link] [vrchat_name] [logo]` | Changes the given fields of a DJ. Send `-` for `backup_link` or `vrchat_name` to remove it. Changes are mirrored to Notion in the background. |
| `/dj remove dj:<name>` | Deletes a DJ after you confirm. Their bookings in upcoming events are cancelled. Past bookings stay. |
| `/list all djs` | Lists all registered DJs and whether they get automatic invites. Guests are marked. |
| `/automatic dj booking dj:<member> enabled:<on/off>` | Adds a DJ to or removes a DJ from the automatic booking pool and syncs the invites role. |
| `/poster show`, `/poster enable`, `/poster disable`, `/poster channel [channel]` | Event posters: show the settings and what is missing, switch posters on or off, set or clear the poster image channel. See [7.12](#712-event-posters). |
| `/announcements poster kind:<general/start> state:<on/off>` | Attach the approved poster to general or start announcements or not. See [7.12](#712-event-posters). |
| `/admins add user:<user>`, `/admins remove user:<user>`, `/admins list` | Adds an admin, removes an added admin, or lists all admins. Owners only (see below). |

**Managing admins with `/admins`.** Only the owners (the Discord IDs in `ADMIN_USER_IDS`) can use `/admins add`, `/admins remove` and `/admins list`. The answers are visible only to you. Owners cannot be removed with the command, and bot accounts cannot be added. An admin who is not an owner is told that only owners can manage the admin list; everyone else gets the normal permission message. Like the other admin commands, they work on the server only and need the bot to be set up (not idle). Any Discord user can be chosen; the person does not have to be on the server. While the bot is active, adding and removing are written to the admin log channel with the name of the owner who did it, the same as on the admin page.

The old commands `/config set`, `/add-event`, `/lineup post`, `/admin book`, `/admin cancel`, `/admin dj set-active`, `/list-djs`, `/status` and `/intervene` no longer exist. Settings are changed in `/setup`.

### 7.4 Lineup posts and booking button

- Whenever the lineup of the next open event changes, the bot posts a new `Lineup Update` message in the DJ channel. Next open event means the earliest event whose local date is today or later, whose status is not Done or Canceled and which still has open slots. Fully booked events are skipped; if all are full, nothing is posted. When an upcoming event changes without getting a new post (for example its last slot was booked, so the next event is posted), the bot edits the latest post of that event instead, before it posts the next one; older posts of the same event stay as they are, except for the tidy-up described below. The first post comes when you press Activate; later ones follow lineup changes. Run `/post lineup update` to post it immediately.
- Tidy-up: when the bot posts a lineup update for an event and the last message in the DJ channel is the bot's own previous lineup post for the same event, the bot removes that old post, so the channel shows one current post instead of a stack. It removes only its own lineup posts, only for the same event, and only when nobody wrote after it: if anyone posted a message in between, or the last post was for another event, both posts stay. The same applies to `/post lineup update`. If the new post cannot be sent, the old one is not removed.
- **Clean old messages in the DJ channel** (Schedule page of the admin page, tile **Lineup updates**, off by default): when on, only the newest lineup update stays in the DJ channel. After each new lineup update, also one from `/post lineup update`, the bot deletes all its older ones for every event, even if people wrote in between. The lineup of a fully booked event therefore disappears once the next event is posted. Messages from people and other bot messages such as cancellation notices are never deleted, and nothing is deleted when the new post cannot be sent. The switch saves by itself: switching it on first shows a warning and saves only after **Delete and turn on**, switching it off saves right away. Switching it on cleans up right away; with many old posts this takes a few minutes, because Discord limits how fast messages can be deleted. To find posts from before this feature the bot needs **Read Message History** in the DJ channel; without it, it deletes only the posts it has on record. Switching it off stops the cleaning; deleted posts do not come back.
- Post format: the title is the event name and date, for example `🎶 Rave Night · Saturday 14.11.2026` (the title keeps the plain date: Discord shows no timestamps there). The text starts with the genre, the location and the note, each only when set, then how many slots are booked (`4 of 6 slots booked · 2 open`), then one line per slot with the slot number, time and DJ, for example `Slot 1 · 20:00 · DJ Felix` and `Slot 2 · 21:00 · 🟢 *open slot*`. Slot and DJ share a line so they stay together on phones, where Discord shows no columns. DJ names longer than 24 characters are cut with an ellipsis to keep the lines short. Times are Discord timestamps: each reader sees them in their own time zone. Buttons show only numbers (`Slot 2`, `Event 1`, `Booking 1`), never a time or date.
- **Show lineup** in a DM shows the upcoming event. With more than one upcoming event, date buttons sit under the lineup; pressing one switches the same message to that event and keeps the buttons.
- After a booking, a cancellation, an invite answer or the DJ setup ends (also when it failed or was cancelled), the bot sends the menu again about 2 seconds later, so a DJ never has to type to get the buttons back. Show lineup is the exception: no menu follows it. The bot removes its own previous menu in the DM. A flow that is left open until it times out sends no menu.
- Every post has a `Book a slot` button. A DJ who presses it gets the booking flow in DMs. If a DJ with a profile has closed or blocked DMs from the bot, the same booking steps appear in the lineup channel instead, visible only to that DJ, and the admin log says `via lineup channel`. Such a DJ gets no reminder or other DM, and has to contact a staff member to cancel. The private steps expire after at most 15 minutes and disappear when Discord is restarted; a confirmed booking stays.
- A member who has the DJ role but no DJ profile yet (the onboarding was never finished) cannot book. When they press `Book a slot` on the post, or `Book a slot` in the DMs, the bot starts the onboarding conversation in their DMs instead, and they press `Book a slot` again once the profile is saved. This needs open DMs; if they are blocked, the bot says so privately. Members without the DJ role are told to ask an organizer for it.
- `/post lineup update` posts the next event with open slots. `/post lineup update event:<event id>` posts any future event.
- Automatic invites can be turned off in `/setup` (Automatic invites step). That stops only the proactive invite DMs. Booking menus, reminders and all other DMs keep working.

### 7.5 Done and canceled events are replaced

The bot keeps the configured number of future, open events. An event counts as open when its local date is today or later and its status is not Done or Canceled. When you set an event to Done or Canceled (in Notion by hand, or with `/cancel event`), the next poll (within five minutes) creates a new event so the count is met again. New events follow the schedule: with a first event date set and no scheduled event ahead, the first one gets that date and the next ones follow every interval days; otherwise they start one interval after the latest scheduled event date or today, whichever is later. They use the default start, slot length and slot count. Events created by hand with `/create event` are not scheduled events: they never count toward the number and never move the schedule. A date that already has a manual event is skipped. With scheduling off in `/setup` the bot creates no events. Past events and events with Done or Canceled status never count.

### 7.6 Joining the Active DJ Booking Group

A member who gets the DJ role receives a welcome DM with two buttons: `Yes, I want to be booked` and `Not now`. The same start is offered from the menu (`Contact me for Booking`) to a member with the DJ role who has no profile yet. There is no popup; the bot asks five questions as normal DM messages and the DJ answers by writing back.

1. DJ name. Required.
2. VRChat name. Can be skipped.
3. Logo. Send one image as a file attachment (PNG or JPEG, including iPhone photos, up to 5 MB). The bot scales it down to at most 1024 px on the longest side. Links and several images are refused with a short explanation. Can be skipped.
4. Stream link (Twitch, YouTube or stream.vrcdn). Required.
5. Backup stream link. Can be skipped.

Every question has a `Cancel` button; questions that can be skipped also have `Skip`. A stream link that does not look like Twitch, YouTube or stream.vrcdn is answered with a hint and a `Use it as it is` button to keep it anyway. At the end the bot shows the profile with `Looks good` and `Start over`. After `Looks good` the DJ is in the Active DJ Booking Group, is saved in the database and gets the Active Booking role. With Notion set up, the DJ also gets a row in the Notion DJs database in the background (the logo is uploaded there as a file). If Notion does not accept the logo, the profile is still saved and the DJ can book; the bot sends the logo to Notion again at its next start.

`Not now` ends an unfinished setup. Any later DM opens the menu, where `Contact me for Booking` starts again.

The DJ's answers during the conversation are not copied to the admin log channel. Buttons of older questions answer `This message is out of date. Use the latest message from me, or press Cancel there.` While a setup or a change is open, every DM is taken as the answer to the open question. A change of a profile value that is not answered within 1 hour is dropped and nothing changes; the next DM then opens the menu as usual.

DJs that joined before this change keep their stored profile and stream links. The menu shows `My DJ profile` to every DJ with a profile. It lists the profile (with the logo) and has buttons to change the DJ name, VRChat name, logo, stream link and backup link, and `Leave the booking group` (`Join the Active DJ Booking Group` after leaving). Leaving stops invites and removes the Active Booking role; the profile stays.

### 7.7 The admin page

A small web page to manage admins, DJs, the schedule, booking rules, announcements, posters, backups and the Notion sync. It is off until you set `ADMIN_PAGE_PASSWORD`.

**Warning:** use the page only on your local network and never expose it to the internet (no port forwarding, no public reverse proxy).

**HTTPS.** By default the page uses plain HTTP. Set `ADMIN_PAGE_HTTPS=true` and it answers only `https://` on the same port:

- The bot creates its own certificate at the first start, valid for one year, and replaces it 30 days before it ends without a restart.
- The certificate and its private key are in the `tls` folder inside the backup folder (`BACKUP_DIR`), readable by the bot only. Backup downloads do not contain them.
- The certificate is self-signed, so the browser warns. Compare the SHA-256 fingerprint with the one in the container log, then accept it. You do this once per bot and again after a renewal.
- On Unraid, change the **WebUI** link of the container to `https://[IP]:[PORT:8080]/`.
- If the value is not `true` or `false`, or the certificate cannot be written, the page stays off; it never falls back to HTTP.

1. Set `ADMIN_PAGE_PASSWORD` (a long random value). Optionally set `ADMIN_PAGE_PORT` (default `8080`).
2. Map the container port to a host port. The container port must equal `ADMIN_PAGE_PORT` (`8080` unless you changed it); the host port is any free port. In Unraid, add a **Port** with that container port. With Docker Compose use `ports: ["8080:8080"]` (host port first, container port second). If you changed `ADMIN_PAGE_PORT`, use that value as the container port, for example `"8095:9000"` for `ADMIN_PAGE_PORT=9000`.
3. Open `http://SERVER_IP:HOST_PORT/` in a browser and log in with the password. If the port is wrong or already in use, the container log shows an `Admin page not started` error and the bot keeps running without the page.

**The landing page.** It shows, from top to bottom:
- **Warning bars** (only when something needs you): the Notion databases were not found (**Create new databases**, see 2.7), the one-time Notion import has not run, open conflicts or warnings, or the last sync failed (these three link to **Notion sync**).
- **The server panel** with the server icon, name and ID, and a checklist of what the bot may do. Each line is green when the bot has the permission in every channel that needs it and red when not; hover over a red line to see the channel that lacks it. The lines are: View channels, Send messages, Embed links, Attach files (only while posters are on), Read history, Manage messages (deletes duplicated messages), Members access (needed to find DJs; enable the Server Members Intent, see [section 1](#1-prerequisites)) and Create Events (server-wide, needed for Discord events, see 7.13; always listed, whether Discord events are on or off). A line whose channels are not set yet is left out.
- **Version**: the running version of the bot stands next to the page title.
- **Tiles**, each a link to its page with a status line: **Event overview** (full width, at the top), **Admins**, **DJs**, **Schedule**, **Booking rules**, **Announcements**, **Discord events**, **DJ applications**, **Poster**, **History**, **Notion sync** (only with Notion set up) and **Data & backup**. On a phone, tiles and the checklist become one column.

**Admins** (`/admins`): add an admin by Discord user ID (17 to 20 digits) at the top, then the list. The ID does not have to be a server member. Bot accounts are refused ("Bots cannot be admins."). Each added admin has an **Edit** button that opens their rights page, `/admins/rights?id=<user ID>` (see below); until you change anything, an added admin can use every admin command, including `/setup`. The owners from `ADMIN_USER_IDS` cannot be removed here, and they are the only ones who can manage admins with the `/admins` commands (see 7.3). While the bot is active, adding or removing an admin writes an entry to the admin log channel; for changes made on the page it says "the admin page".

**Admin rights.** The owners decide which commands an added admin may use. The admin page has one shared password that gives full control of the page, including changing rights, so it belongs to owners only. Admins use the bot in Discord, not the page.
- **Edit** (per added admin on `/admins`) opens a page with one switch per command, grouped under Setup, Schedule, Events, DJs, Posters and Announcements, with **all on** and **all off** per group. Saving gives that admin their own set; from then on they ignore the defaults. Switches that differ from the defaults are marked. **Use defaults** deletes the set, and the admin follows the defaults again.
- **Defaults tile** (bottom of `/admins`): the same switches for every admin without their own set. A change applies to those admins at once, including admins added earlier. Nothing changes for current admins until you switch something off.
- Buttons in Discord (poster review, lineup info, log reply, setup wizard and similar) follow the right of their command.
- **Owners** (`ADMIN_USER_IDS`) always have everything and have no rights page. `/admins add`, `/admins remove` and `/admins list` stay owner-only and are not in the list.
- **Sensitive rights** carry a marker and a hint on what else they do, for example `/setup` also changes channels, schedule rules, posters and announcements and applies changes to events, and cancelling an event also cancels its bookings.
- **New commands start off** for admins after an update. They are marked "new" on the page and the admin log gets one notice at start; switch them on where you want them.
- A blocked admin sees "You don't have permission to use this command. Ask an owner to switch it on."
- **Restoring a backup** made by an older version resets the rights to all on. The admin log tells you; review them on `/admins`.

**Data & backup** (`/data`): what a backup holds, **Download a backup** and **Restore a backup** (the whole database in one file, see 2.11), and the **Transfer DJs** card with **Export DJs** and **Import DJs** (see below). While a restore or rebuild runs, the page shows that the bot is busy and bookings are refused.

**Transfer DJs.** Moves DJ profiles from one RaveBot to another, for example to start a new bot with the DJs of an old one. An import adds to the DJs a bot already has; it is not a restore and never removes a DJ, an event or a booking.
- **What is in the file:** per DJ exactly the profile you enter by hand: DJ name, VRChat name, stream link, backup link, the Discord identity (the Discord ID of a member, or the stored Discord user name of a guest) and the logo. Not in the file: bookings, events, onboarding state, the automatic booking switch, conversations, reminders, internal guest IDs, anything about Notion, and no secrets. The file is a ZIP (`ravebot-djs-<UTC time>.zip`) with at most 500 DJs and 100 MB; the logos in it may together take at most 200 MB once the bot has processed them.
- **Export** (`/djs/export`): the list of all DJs (name, Discord identity as `member, Discord ID ...`, `guest, Discord user name ...` or `guest`, links, logo yes or no; the import preview uses the same wording) with a checkbox each. **Export selected** downloads the ticked DJs (at least one), **Export all** downloads every DJ. Exporting only reads and also works while the bot is busy.
- **Import** (`/djs/import`): upload a DJ export file. The bot checks the whole file first, against the same rules as adding a DJ by hand (name, stream link, VRChat name, backup link, Discord user name, logo). Nothing is written yet. A database backup is refused here, and **Restore a backup** refuses a DJ export the same way ("This is a DJ export, not a database backup.").
- **The preview** shows the counts and the groups:
  - **New:** DJs with no match in the bot. They are added.
  - **Collisions:** a DJ from the file matches a DJ in the bot on the Discord ID, the stored Discord user name (case ignored) or the DJ name (case and extra spaces ignored). A guest in the file whose Discord user name belongs to a member of this server who is already a DJ matches that DJ on the Discord user name too. The bot's data and the file's data are shown side by side per field, with both logos and the differing fields marked. Choose **Keep old** (the default: the DJ in the bot stays untouched) or **Use new**. Use new overwrites DJ name, VRChat name, stream link, backup link and logo with the file's values; an empty value in the file clears the value (the page shows "(empty)"). The DJ keeps their identity (Discord ID or guest ID), their bookings and their onboarding state; only a guest overwritten by a guest also gets the file's Discord user name. A DJ from the file that matches two different DJs in the bot offers only Keep old.
  - **Already identical:** the bot already has this DJ with the same profile. Nothing to decide, the DJ is skipped. So importing the same file again is safe.
  - **Cannot be imported:** entries that fail a rule or appear twice in the file, with the reason. The others can still be imported.
- **Import** applies the preview. The bot first saves a safety backup in `BACKUP_DIR` (as before a restore); if that fails, nothing is imported. Then each DJ is added or overwritten on its own, exactly like an add or edit by hand (same checks, Notion sync, guest linking), so one failing DJ does not stop the others. A DJ in the bot that changed after the preview, or a new DJ whose name or Discord identity was taken meanwhile, is not applied and is listed as changed since the preview.
- **The result page** lists what was added, overwritten, skipped (identical, kept old or nothing to change), changed since the preview and failed (with the reason), plus notes: warnings such as a link that is not Twitch, YouTube or VRCDN, and a guest that was linked to a server member. The log channel gets one note per import ("DJs imported"), and the history one entry when something was added or overwritten.
- **Previews:** a preview is kept for 30 minutes (the two newest are kept) and can be imported once; reloading or pressing Import twice does not apply it twice. Upload the file again to start over.
- **Refused while busy:** while the bot is paused for a restore or rebuild, the upload and the Import button are refused with the reason, and Import is also refused while another restore, rebuild or import runs ("An import or rebuild is already running."); try again when it is done. Admin page only, there is no Discord command.

**Notion sync** (`/sync`, always reachable): an explanation of the sync, when the last sync ran, how many changes wait for Notion and since when, the last error, and the open conflicts and warnings. Per conflict choose **Keep Postgres** or **Keep Notion**; per warning choose **Resync Postgres to Notion** (see 2.9). **Resync all to Notion** and **Rebuild from Notion** are at the bottom (see 2.11). **Retry the import from Notion** appears when the import after an update failed, also while the Notion databases cannot be reached. The result of each action is shown on the page where you pressed it.

**Schedule** (see 7.8), **Booking rules** (7.10), **Announcements** (7.11), **Poster** (7.12), **Discord events** (7.13) and **DJ applications** (7.14) have their own pages. **Log out** clears the cookie in your browser only. Every sub page has a back link at the top left and a **← Back** button at the bottom left; both go to the same place (the overview, or the parent page such as the DJ list or Announcements).

**Event overview** (`/events`): all upcoming events as a table, one row per event with date, event, status (`Full` or `n open`), genre, location, one column per slot and the note.
- **Scheduled events** come first, in one table: the slot columns carry the slot times in their header and the DJ names in the cells.
- **Other events** follow in a second table: events made with `/create event`, and scheduled events whose slot times differ from the rest (for example after a change of the start time). Each set of slot times gets its own header row.
- **Book a DJ:** click **+ Book DJ** in an open slot, search the DJ list and click a name. The DJ is booked at once, the same way as with `/book dj slot` (guests included; slot limit and cancel cutoff do not apply to admins).
- **DJ details and cancel:** click a booked DJ name to see the Discord name and the DJ's upcoming bookings, with **Edit DJ** and **Cancel booking**. Cancel asks first and then works like `/cancel dj slot` (the DJ gets a DM). If the booking changed since the page was loaded, nothing is cancelled and the page asks you to reload.
- **Cancel an event:** click the status of an upcoming event (`Full` or `n open`). The popup names the DJs who get a DM and the guests you have to tell yourself. **Cancel event** asks "Are you sure you want to cancel this event? This cannot be undone."; **Yes, cancel event** then cancels it exactly like `/cancel event` (see 7.3): the status becomes Canceled, the bookings are removed, booked DJs get a DM, DJs the bot cannot reach are listed in the log channel, and the DJ channel gets a notice if a DJ was booked. The page shows who was told. Past and finished events have no such button.
- **Show past events** (top left) adds finished events, dimmed, below or above a "today" line. Their slots cannot be changed. **Soonest first** / **Latest first** (top right) sets the order of both tables. The browser remembers both choices.
- Booking and cancelling need JavaScript; the tables, the filter and the sort work without it.

**DJs** (`/djs`): the list with Edit and Delete per DJ, a **+ Add a DJ** tile, and a search box that filters the list while you type (without JavaScript, press Enter: the page then filters with `?q=`). The same works with the `/dj` commands.

**Adding a DJ** (`/djs/add`) is a page of its own with labelled fields (DJ name, stream link, backup link, VRChat name, Discord user ID, logo). Next to the Discord user ID:
- **Check** asks Discord about the ID and answers: member of the server (and, when a DJ Management channel is set, whether they can see it), found on Discord but not on the server, no Discord user with this ID, a guest (field empty) or not a valid ID. It also says what the DJ will be: **Discord DJ** or **Guest**. If Discord cannot be asked right now, the answer says so and the DJ can still be added. Check changes nothing.
- The **poster lineup preview** shows the new DJ with the typed name and logo between two dimmed sample DJs, drawn with the current poster template, and a **Discord lineup** mock shows the same sample lineup as the lineup post. Both need JavaScript and send nothing anywhere.

**Discord user name.** Instead of the ID you can type the **Discord user name**: the unique account name (the `@name`, a leading `@` is ignored, case does not matter), not the server nickname. Fill in the ID or the name, never both: typing in one input disables the other, and the server refuses a request with both. **Check** with a name looks it up among the members of the server and shows the member as the ID check does. If the member is found, saving stores their ID and the DJ is a normal DJ. If the name is not on the server, you can still save: the DJ is a guest and the name is stored. A guest with a stored name becomes a normal DJ with the same bookings when that member joins the server; a join the bot missed while offline is caught by the event poll (every five minutes). The edit page of such a guest shows the stored name, and you can change or clear it; saving the edit page also links the guest when that member is on the server. If the matching member is already a DJ, **Check** says so, the guest stays as it is, nothing is merged, and the admin log gets one note. The bot never matches a guest by server nickname.

A DJ added without a Discord user ID or name is a **guest**. Admins can book guests and they appear in the lineup, but the bot never sends them anything (no invites, reminders or booking notices) and they are not part of the automatic invites.

**Checks in the fields.** Every field has its label above and a helper line below with the limit ("max. 80 characters"). While you type, the field shows a green check when it is fine, a red `!` when the entry would be refused (empty required field, too long, wrong digits count) and an amber `!` for a warning. A **x** clears the field, long texts show a counter, the password field has a show and hide button, and a file pick is checked right away: logo and font for type and size, the backup file for type only (.gz; the server checks the content). The server checks everything again when you save; without JavaScript every page still works.

**Stream links never block you.** Only an empty link and one over 500 characters are refused. Anything else only gets an amber warning and the link is saved as typed: "Not a Twitch, YouTube or VRCDN link." or "This does not look like a link (spaces or nothing after the scheme)." A link typed without `https://` gets it added (the field shows "Saved as ..."). This holds on the admin page, in the `/dj` commands (the reply lists the warnings) and for DJs added in Notion. The DJ conversation in Discord is unchanged and still offers `Use it as it is`.

Sessions end when the bot restarts; you log in again. Every wrong password is answered after a short delay (0.5 seconds), and after 5 wrong attempts from one address within 5 minutes, that address is blocked for 5 minutes.

**History** (`/history`): a list of what admins and the owner changed, newest first. Each entry shows the time (in the server time zone), who did it, the area, a one-line description and, for a changed setting, the old and the new value (only the new one when the old one could not be read). Long values and descriptions are shortened, and passwords, uploads and backup contents are never stored, only that they changed.
- **Who:** an admin in Discord is shown by the name they had at that time (it stays readable after they are removed or renamed). A change made on the admin page is shown as **Owner**. An owner using a command in Discord appears under their own name. DJs and other members are not recorded, so a DJ's own booking or cancel is not in the list.
- **What:** every change made with an admin command or button, and every change saved on the admin page. Reading, checks, previews and refused or unchanged saves are not recorded (pressing the same poster vote again is unchanged). A bulk change (applying schedule changes to events, restoring a backup) is one entry that says how many things it touched.
- **Paging:** the page shows the 25 newest entries and loads the next 25 when you scroll to the end, until "No more entries". Without JavaScript, or when loading fails (for example after the session expired), use the **Load more** link.
- **Kept for 3 months.** Older entries are deleted automatically. Nothing can be edited or deleted from the page.
- **Restore:** restoring a backup keeps the history; the restore itself is one entry.

### 7.8 Event names, genre, location, notes and rules

**Event names.** Every event has a name that people see in lineup posts, posters, Discord events and their pictures, announcements and invites. Admin lists, commands and Notion show it with the date in front (`2026-12-26 Rave Night`), because names can repeat.

- **Default name:** the **Event name** field in the Defaults tile of the Schedule page (up to 60 characters; empty means `Rave Night`). New scheduled events use it, and `/create event` without a name.
- **Own name** for a special event, collaboration or brand event: **Edit** on the Schedule page, `/edit event name:`, or `/create event name:`. A later change of the default never touches it. Clear the name (`/edit event clear:name` or an empty field) to bring the default back.
- **Changing the default** does not rename upcoming events by itself: those without their own name are listed in the apply flow below. The page says how many of them have a poster, because a new name can make a new poster that needs a new review.
- A rename updates the Discord event and the announcements that are out; the lineup follows as for any other change of an event. Bookings stay. Two events on the same day need different names.
- Rename events in the bot, not in Notion: a changed title in Notion is not applied and shows as a warning.

Every event can have a **genre** (up to 40 characters), a **location** (up to 80 characters, one line) and a **note** (up to 300 characters, line breaks allowed). Values are trimmed; an empty value means none. The lineup shows each of them only when it is set.

Where to set them: `/create event` (options), `/edit event`, the **Schedule** page of the admin page, or the Notion columns `Genre`, `Location` and `Notes`.

**Defaults and rules** fill scheduled events (not events made with `/create event`):
- The **default genre** and **default location** apply when no rule matches.
- A **rule** gives every n-th scheduled event a value, counted from a start event you pick from the upcoming dates. Example: location "Hall B", every 2, from the next event gives Hall B to the next event, the one after the next, and so on. `every` is 1 to 52.
- Two rules for the same field that can hit the same date cannot both exist; the bot names the colliding rule and refuses the new one.
- A value set by hand (command, admin page or a Notion edit) always beats rules and defaults, and stays when rules change. Clearing a hand value hands the event back to the rules.

**Apply flow.** Changing a default or a rule never rewrites upcoming events by itself. Afterwards the bot lists the events whose value would change and you choose **Apply to all**, **Pick events** (**Apply selected** on the admin page) or **Keep all as they are**. You can run `/schedule apply` or open the apply list on the admin page later. The bot checks again when you press the button and only writes events that are still affected. New scheduled events always get the current rule values.

**Admin page.** The **Schedule** page has the schedule settings as a form, the defaults, the rules with **Edit** and **Remove**, an **Add rule** form, and the upcoming events with their genre, location and note. A banner links to the apply list when events differ from the rules.

- **Settings tile.** The scheduled-events switch (top right), **One event every (days)**, **First date** (date picker; empty means as soon as the interval allows, otherwise today or later) and **Future events kept ready**, with the same limits as `/setup`. The first date is only a starting point: the bot uses it once for the first scheduled event and then counts from the latest one. While a scheduled event is upcoming, the tile therefore shows the next scheduled event and the interval instead of the **First date** field. **Save** is at the bottom right. Changing only the switch or the kept-ready count is saved at once and the page shows the result.
- **Confirmation.** Changing the interval or the first date opens a confirmation step first. It lists the rules that move (old and new first date), the upcoming events that are not on the new grid (they stay as they are) and how many events will be created, and nothing is stored before you press **Apply changes**; **Cancel** changes nothing. If something changed meanwhile, the step is shown again for review.
- **Conflicts.** If the change would make two rules hit the same event (the case where `/setup` refuses to save), each conflict shows two choices: keep one rule, which removes the other. **Resolve all: keep the earlier rule** keeps the rule with the lower number shown on the page for every conflict; you can still change each choice. **Apply changes** needs a choice for every conflict.
- **After applying.** The settings are stored as `/setup` does (rules moved to the new dates, defaults kept, missing future events created). You then land on the upcoming-events review page, where you choose **Apply to all**, **Apply selected** or **Keep all as they are** for events whose genre or location would change.
- **Defaults tile.** **Save** sits at the right of the genre and location inputs.

### 7.9 DJ Management lineup message

An optional message for the DJ management: one lineup per fully booked event, in a channel you choose. It is off until you pick a channel in `/setup` (the optional DJ Management channel step, right before the summary). Pick a channel only staff can see: the message contains DJ names and stream links. Skip the step or press **Clear** to turn it off. Clearing the channel later stops new posts only; messages already posted keep being edited in the channel they were posted in. If that channel is deleted, the lineups move to the channel currently set in `/setup`. The bot checks that it can send messages and embeds there.

**Existing events.** When you choose a channel and fully booked upcoming events already exist, the wizard asks what to do and blocks **Next** until you answer:
- **Post all existing (N)**: posts a message for each of them, in date order, when you activate or save.
- **Only new**: posts nothing for them. They get a message only after they open up and are fully booked again.

**What the message shows.** The event name and date, start time, slot length, genre, location and note (each only when set), then per slot: number and time, the DJ name, the stream link and the backup stream link (`none` when missing). Long lineups are split over several messages. Discord names, VRChat names and logos are not in the channel message.

**Staying current.** The bot posts the message once, when the event is fully booked, and then edits it whenever the content changes: a swapped DJ, a changed stream link or DJ name, a changed event detail. It never posts a second message for the same event. If a booking is cancelled, the same message stays and shows the open slots with the note `No longer fully booked: open slots are marked.`; when the slots are filled again the note disappears. A canceled event is edited to say it was canceled. The bot never deletes lineup messages: if the lineup gets shorter, surplus messages are edited to a short placeholder. If a message was deleted by hand, the bot posts the lineup again shortly after, and the remaining old messages of that lineup are edited to point to the new one.

**Send me more information.** The first message has this button. It works for admins who have the lineup-info right (`button:lineup-info`, see [7.3](#73-commands) and 7.7), also after a restart. An admin who presses it gets DMs with the complete current lineup: one header DM, then one DM per DJ with the slot and time, DJ name, Discord name, VRChat name, stream link, backup link and the logo as an attached image. The data is read at the moment of the click. The admin also gets a private confirmation. If the DMs are closed the bot says so privately; if a DM fails midway it says how many DJ DMs were sent. Anyone else gets a private refusal and receives nothing.

If the bot cannot use the channel (deleted or no permission), it writes one entry to the admin log channel and keeps running.

### 7.10 Booking rules

Two rules apply to DJs who book or cancel through the bot. Both are on by default.

- **Slot limit.** A DJ can hold at most N slots in one event. Default: 2 (allowed 1 to 100).
- **Cancellation cutoff.** A DJ cannot cancel a slot through the bot within M minutes before the event starts. The time is measured from the start of the event, not of the DJ's own slot. Default: 60 (allowed 0 to 10080; 0 means cancelling stays open until the event starts).

**What a DJ sees.**
- Events where the DJ already holds N slots are not offered in the booking menu. If that is true for every open event, the DJ is told so and asked to cancel a slot first.
- A booking that would exceed the limit is refused with a message that names the limit. This also covers an invite acceptance and two bookings pressed at the same time.
- Cancelling inside the cutoff is refused with a message that names the cutoff and points to an admin.

**Changing the rules.** Run `/setup` again (the Booking rules step shows the stored values) or use the **Booking rules** page of the [admin page](#77-the-admin-page), where each rule has an on/off switch and a number, saved with **Save**. Both rules can be switched off, and the numbers can be changed. A change applies to the next action. `/config show` lists both rules.

**What the rules do not limit.**
- Admins can always book a DJ by hand over the limit and cancel a slot inside the cutoff (see [7.3](#73-commands)).
- Hand edits in Notion that book a DJ are not limited either.
- Existing bookings stay when the limit is lowered. Only new bookings are refused; a DJ over the limit can still cancel, subject to the cutoff.
- Only slots the DJ holds count. Open invites, extra DJs listed on a slot and other events do not.

**Existing installs.** After the update both rules are on with the defaults, because nothing is stored yet. Switch them off in `/setup` or on the admin page if you do not want them.

### 7.11 Event announcements

The bot can announce events in a Discord channel. There are two kinds, each with its own switch (both off by default):

- **General announcement:** information before the event (title, date, notes, location, genre, lineup), posted by rules.
- **Start announcement:** posted when the event starts. It shows the DJ who plays now ("now playing") and the next one ("next up"), changes with every slot, and after the last slot it is edited once to say the event ended.

**Setup.** Choose the announcement channel in the optional **Announcement channel** step of `/setup` (between the DJ Management channel step and the booking rules step), or later with `/announcements channel` or on the Announcements page of the [admin page](#77-the-admin-page). That page holds the channel and switches and two tiles: **General announcement** (rules and template) and **Start announcement** (template), each with a **Back to announcements** link. Without a channel nothing is posted. The bot needs permission to view the channel, send messages and embed links. The summary and `/config show` list the channel and both switches.

**Switches.** Turn each kind on or off with `/announcements general on|off` and `/announcements start on|off`, or with the switches on the admin page (saved with **Save**; the current channel is shown beside the Channel ID input). A switch only controls new posts: posts that exist are still kept up to date.

**General rules.** A rule has the days before the event and the time of day (in the bot's time zone). Add as many as you like; each rule posts its own message, once per event. Switching the general announcement on with no rules creates the default rule: 3 days before at 18:00. No rules means no general posts. A rule only posts for an event when its time is after the moment the rule was created or the announcement was switched on, so switching on never floods the channel with posts for the past. If the bot was offline at the post time, the rule posts late as long as the event has not started. Deleting a rule keeps the messages it already posted.

**Lineup must be complete.** An announcement is posted only when every slot is booked. If the lineup is incomplete at the time, that post is skipped for good and not retried. This also applies to the start announcement.

**Edits.** A posted general announcement follows changes of the event and the lineup until the event starts, also when a slot becomes free (the message then shows it as open); after the start it is left as it is. The start announcement follows the slots until the event ends. Announcements are never deleted. A canceled or deleted event gets its announcements edited to "This event was canceled." and nothing new. A message deleted by hand is not posted again. If the channel changes, existing posts stay (and are still edited) where they are; new posts go to the new channel.

**Templates.** Each kind has a template, a Discord message with placeholders. Edit it on the admin page: the general template on the General announcement page, the start template on the Start announcement page. An empty template uses the default. Discord markdown and role mentions (`<@&role id>`) work; role mentions ping, `@everyone` and `@here` never do. A template that is invalid or longer than 2000 characters after filling is not posted; the admin log gets one entry per template version for an invalid template and one entry per event and template version for a too long fill, each written once per bot start (the record is in memory), and the post goes out once the template is fixed.

| Placeholder | Content |
|---|---|
| `{title}` | event name, without the date |
| `{date}` | start as a Discord timestamp, full (shown in each reader's time zone) |
| `{countdown}` | start as a relative Discord timestamp |
| `{description}`, `{notes}` | the event's notes (empty when none) |
| `{location}`, `{genre}` | as stored (empty when none) |
| `{lineup}` | one line per slot: slot start and DJ name, or "open slot" |
| `{slots}`, `{booked}` | number of slots, number of booked slots |
| `{now_playing}` | DJ of the running slot (empty before the start) |
| `{next_up}` | next DJ (empty after the last slot) |
| `{status}` | a short live or ended line |

An unknown placeholder stays visible as typed, so a typo is noticed. A line whose placeholders are all empty is left out, so a missing genre leaves no empty `Genre:` line.

**Check and preview.** The button **Check and preview** under each template checks it on the server and shows the result and the filled message (with the next real event when there is one, otherwise sample data). The message looks as in Discord: headings, bold, links, lists, custom emojis, role names and times (in the bot's time zone; Discord shows each reader their own). Point at a spoiler to read it; **Show the text that is sent** opens the plain text. The check covers: unknown placeholders, the length and how many characters are left, malformed role mentions, and a warning for `@everyone` and `@here`. **Save always runs the same check first** and refuses a template that cannot be posted, whatever was pressed before. **Reset to default** restores the default template. The page uses no JavaScript, so there is no live checking while typing.

**Publishing.** When the announcement channel is a Discord announcement channel, switch **Publish** on (command or Announcements page) and the bot publishes every new general and start announcement right after posting it, so following servers receive it. It is off by default and does nothing in a normal text channel. Discord allows 10 publishes per hour per channel. If publishing fails, the message stays posted, the admin log says so once, and you can press Publish by hand. The bot does not publish older messages afterwards.

**Commands** (admins only, answers are private):

| Command | What it does |
|---|---|
| `/announcements show` | Shows the channel, both switches, the rules and the template state. |
| `/announcements channel [channel]` | Sets the announcement channel; no value clears it. |
| `/announcements general on\|off`, `/announcements start on\|off` | Switches a kind. Switching general on without rules creates the default rule. |
| `/announcements publish on\|off` | Publishes new announcements to following servers (default off). |
| `/announcements rule add days time` | Adds a rule (`days` 0 to 365, `time` as `HH:MM`). |
| `/announcements rule edit id [days] [time]`, `/announcements rule remove id` | Changes or removes a rule; the ids are in `/announcements show`. |

Templates are edited on the admin page only.

### 7.12 Event posters

The bot can make a poster for every fully booked event: your background image with the title, date, genre and the lineup on top. The poster is reviewed by the admins in the DJ management channel and, once approved, attached to the announcements. It is off by default.

**What you need.**

1. **Message Content Intent.** The bot reads the images in the poster image channel, so the intent must be on: Discord Developer Portal, your application, **Bot**, **Privileged Gateway Intents**, switch on **Message Content Intent**, save, then restart the bot. The bot asks Discord at start-up and only requests the intent when it is on. Without it posters stay off and `/poster show` says so.
2. **DJ Management channel.** Reviews are posted there (see [7.9](#79-dj-management-lineup-message)). The bot needs View Channel, Send Messages, Embed Links and Attach Files in it.
3. **Poster image channel.** A channel where you post background pictures. The bot needs View Channel and Read Message History in it.
4. **Announcement channel** (only if you use it for posters): Send Messages and Attach Files.

Set it up in the **Event posters** step of `/setup`, or with `/poster channel` and `/poster enable`. `/poster show` lists the settings and every missing requirement.

**Background images.** Post PNG or JPEG pictures in the poster image channel. The bot reads the whole history once after a start and when the channel changes, and then every new message. For each poster it takes the newest image that was never used first; when all were used, the one used longest ago. Pictures posted by the bot itself are ignored, so the poster reviews never become backgrounds. Limits per image: 20 MB, 36 megapixels, at most 12000 pixels on a side; larger or unreadable files are skipped and written to the admin log with what to do. The image is cropped to 1080 x 1920, and further at the top and bottom for a shorter poster format. Deleting the message removes the image from the list.

**One poster per fully booked event.** Nothing is made while a slot is open. When the last slot is booked, the bot renders the poster with the next background and posts a review in the DJ management channel. There is no poster for canceled events or events in the past.

**Review.** The review message shows the poster and three buttons:

- **Accept** and **Block**: each admin has one vote and can change it. A poster is **approved** when at least one admin accepted it and no admin blocked it. Only people who are admins now count; votes of removed admins are ignored.
- **New background**: makes a new version with another image from the channel. The old version is closed ("outdated") and the new one starts without votes.

Only admins can press the buttons; others get a private refusal.

**Re-review.** The poster follows the event. If the lineup, the event data shown on the poster (title, date, genre, location; notes only if the template uses `{notes}`) or the poster template changes, the bot makes a new version and posts a new review; votes do not carry over. Quick successive changes are collected: the new version is made once the poster content has stayed the same for about half a minute. A change that does not alter the poster makes no new version. An announcement that already shows an older approved poster keeps it until the new version is approved, and such an old version still has its buttons so it can be blocked.

**Announcements.** Announcements get only approved posters. A new announcement gets the poster only if the newest version is approved and up to date. When a posted announcement is edited, its picture is replaced by the newest version once that is approved and up to date. Until then it keeps the version it shows, as long as that one is approved; it loses the picture when that version is blocked (or no longer approved). If there is no approved poster, if Discord refuses the file (for example, Attach Files is missing), or if posters are switched off, the announcement goes out as text only. Switching posters off keeps approved pictures that are already posted and attaches or replaces none; **Block** still works while posters are off and removes the picture (Accept is refused then). Once an event has started, its general announcements are no longer edited, but a picture on them is still removed when the poster is blocked or the event is canceled; such a poster keeps its buttons until the event ends. If posters are switched on but a requirement is missing, the admin log says so once. Two switches decide per kind, both on by default and only used while posters are enabled: `/announcements poster kind:general state:on|off` and `/announcements poster kind:start state:on|off`.

**Fonts.** The poster text uses fonts shipped with the bot, all under the SIL Open Font License (licence texts are next to the files in `bot/poster/fonts`): Michroma (default), Orbitron, Audiowide and Russo One, plus Noto Sans, Noto Sans Symbols 2 and Noto Sans JP as fallbacks for characters a font lacks (emoji usually stay missing). Ethnocentric is not included because its free licence does not allow it in this bot.

**Cleanup.** The images of an event are removed 7 days after the event date. The review messages stay in the channel.

**Template editor (admin page "Poster").** The poster page of the [admin page](#77-the-admin-page) holds the poster settings (feature switch, image channel, the two announcement switches, missing requirements) and the template editor. Saving a template applies to all events, so the bot makes a new version of every affected poster and each needs a new review.

- **Elements.** A list of the poster elements with a switch each (title, date, lineup and so on), up to 10 text boxes of your own (**+ Add own text**) and up to 10 image elements (**+ Add image**). An image element shows one image from the Images card, chosen in **Image** (**No image** draws nothing). The **Title shown as** setting switches the title between **Text** (default) and **Image**; with **Image** the title shows the chosen image, or its text when no image is chosen. Click or drag a box on the canvas (the last real preview is the background); the settings of the selected element are text, font, colour, size and X, Y, width and height. Arrow keys move the selected box by 1 px, Shift plus arrow by 10 px.
- **Snapping.** While you drag or resize, a box snaps to the centre lines of the poster and to the edges and centres of other enabled boxes when it comes within 8 screen pixels. Each line snaps only once per drag: if you pull away from it, the box moves freely, and it snaps there again only after you let go and grab the box again. Arrow keys and the number fields never snap.
- **Full screen.** **⛶ Full screen** above the canvas shows the whole editor (element list, canvas, settings) on the full screen, with the canvas as tall as the screen allows. A bar at the top holds **Save** (the same save with confirmation as below) and **✕ Exit full screen**; Esc also goes back. Where the browser has no full-screen mode, the editor covers the browser window instead. Dragging, resizing, snapping, arrow keys and the live preview work the same; snapping still uses 8 screen pixels at the larger size.
- **Frosted glass.** Each element has **Frosted glass behind the box** (off by default) with **Blur strength** (0 to 40, default 16) and **Tone** (-100 darker to +100 brighter, default +30). The background under the box and a 12 px margin around it is blurred and toned, with rounded corners, and the element is drawn on top. A disabled element draws nothing.
- **Font for all elements.** Pick a font and press **Apply to all** to set it on every element and on both lineup fonts at once.
- **Lineup.** Name and detail fonts, the largest name size, time format, genre, whether time and genre sit **below** (default) or **above** the name, logos, logo side and the DJ count from which the lineup uses two columns.
- **Logo size.** **Logo size (%)** (50 to 200, default 100) makes the DJ logos smaller or bigger, in the simple layout and with separate columns. A logo never touches the row above or below: rows get taller for bigger logos while the lineup box has room, so with many DJs logos grow only a little. The text size setting does not change, but in the simple layout a bigger logo leaves less width, so a long name may be drawn smaller. **Balance logo sizes** (off by default) makes logos of different shapes look equally big: every logo covers about the same area, so wide logos are lower and compact ones taller. Transparent margins of the logo files are cut off, and the logos are centred on each other. **Largest logo width (%)** (10 to 60, default 35, shown when balancing is on) limits very wide logos, in percent of the lineup row. A logo never covers the name, time or genre of its row: next to a long name it moves aside or gets smaller. With the logo on the left directly next to the text, wide logos have no extra width and stay lower.
- **Lineup parts.** **Use separate columns** switches the lineup to parts mode: time, name, genre and logo become separate parts, each placed and aligned on its own. **Time colours** (up to 4; 0 = none, the time uses its own colour) set a colour for each run of rows, **Rows per colour** sets the run length (1 to 12), and **Genre follows time colour** takes the genre's colour from the row's time colour. **Back to simple layout** returns to the simple controls and clears the parts and time colours.
- **Lines, frames and effects.** **+ Add line** and **+ Add frame** add divider lines and frames, up to 10 of each per template. Each element can have a **Glow strength (0 = off, otherwise 2 to 40)** with a **Glow colour** (or the same colour as the text or shape), a **Drop shadow**, and a **Colour gradient** with a second colour and an angle (0 = left to right, 90 = top to bottom). The gradient does not apply to lines and frames.
- **Whole poster.** Darkening of the background, a text outline and the **Poster format**: 9:16 (default, 1080 x 1920), 2:3 (1080 x 1620), 5:7 (1080 x 1512), 3:4 (1080 x 1440) or 4:5 (1080 x 1350), all upright. Changing the format moves and scales all elements to the new height; you can adjust them afterwards, and switching back before that restores the old layout exactly. The format is part of the template and of your own presets; the built-in presets are 9:16.
- **Preview.** Set a number of test DJs (1 to 100, default 6) with the event picker on **Sample DJs**, or pick an event. A picked event wins over the count. The preview renders with a real background and refreshes by itself about half a second after any change (also the count and the event); if the settings are invalid, the last image stays and the message is shown. Sample DJs get generated logos (a coloured circle with initials), so logo settings show in the preview.
- **Presets.** The **Preset** selector above the element editor lists five built-in layouts (Logo column, Centred columns, Time and genre, Framed boxes, Standard) and your own presets under **Your presets**. Choosing a preset and **Reset to preset** ask before discarding unsaved edits. **Save as preset** asks for a name; **Update preset** asks before overwriting and **Delete preset** asks before deleting, and both work on your own presets only. A name is 1 to 40 characters after trimming, has no control characters, is not a built-in name and is unique per server ignoring case. A server holds at most 20 of your own presets. **Based on: <name>** shows the base, **Modified** appears after any change, and **Reset to preset** returns to the base. A deleted base shows **Based on: <name> (removed)**. Choosing, saving, updating, deleting or resetting a preset changes no poster until you **Save** the template and confirm. Image choices are not stored in presets.
- **Save and reset.** **Save** asks for a confirmation that shows how many upcoming events get a new poster. **Reset** restores the default layout and asks the same way. **Cancel** on the confirmation brings you back to the editor with your changes. Leaving the page with unsaved changes asks first.
- **Uploads.** Four cards below the editor, one each for the club logo, the QR code, the images and fonts, each with its own file field and **Upload** button. An uploaded club logo or QR code is shown as the image itself, fonts by their file name. Club logo and QR code (PNG or JPEG, processed like DJ logos). **Images** (PNG or JPEG, up to 5 MB each, at most 20 per server) have an optional **Name** shown in the editor; empty uses the file name. Fonts (TTF or OTF, up to 5 MB each, at most 10, checked on upload). You are responsible for the licence of every font you upload; the bot does not check it. If you remove a font that the template uses, the poster falls back to Michroma.
- **Removing a used image.** If you remove an image that a template part uses, the message names the parts that used it: `Removed. It was used by: ...`, followed by "These parts now draw nothing; the title shows its text." The editor then shows **Removed image** for the affected element. An image that no part uses only shows `Removed.`.

**Commands** (admins only, answers are private):

| Command | What it does |
|---|---|
| `/poster show` | Shows whether posters are on, the image channel and what is missing. |
| `/poster enable`, `/poster disable` | Switches posters on or off. Off keeps approved pictures that are already posted; a block still removes one. |
| `/poster channel [channel]` | Sets the poster image channel and starts reading it; no value clears it. |
| `/announcements poster kind state` | Switches the poster for general or start announcements. |

The same settings and the template editor are on the Poster page of the admin page.

### 7.13 Discord events

The bot can add every fully booked event to the server's **Events** tab as a Discord scheduled event (an external event with the start and end time, the location and a description). It is off by default.

**Switch.** Turn it on or off in the optional **Discord events** step of `/setup` or on the **Discord events** page of the [admin page](#77-the-admin-page) (`/discord-events`, tile **Discord events** on the landing page). On the page the switch is at the top right of the first tile and applies at once, without a Save button; it needs JavaScript. If the change is refused (for example during maintenance), the switch goes back and the page shows the reason. Off stops all work: the bot creates no new Discord events and does not edit or delete existing ones (they stay as they are).

**Permission.** The bot needs the server-wide **Create Events** or **Manage Events** permission: Server Settings, Roles, the bot's role. The landing page lists it as **Create Events**, and the Discord events page and the `/setup` step show whether it is granted, with the same hint. The bot only edits and deletes its own events.

**What happens.** A Discord event is created once every slot of an event is booked, not earlier. It follows changes of the event and the lineup; a slot that becomes free again is shown as open in the description. A canceled or deleted event deletes its Discord event. A Discord event deleted by hand is not created again. Once the event's poster is approved (see 7.12), it becomes the cover picture; until then, and while posters are off, the Discord event has no cover.

**Template.** The Discord events page holds the description template, edited like the announcement templates (see 7.11): the same placeholders except `{now_playing}`, `{next_up}` and `{status}`, the general announcement text as default, **Check and preview** (shows the filled text and its length as `x / 1000`), **Save** (always checks first and refuses an invalid template) and **Reset to default** (an empty text means the default). Discord allows 1000 characters in an event description: a longer filled text is shortened by cutting whole lineup lines from the end and adding a `…` line, and the check warns when this happens for the preview.

**Preview.** The **Preview** tile at the bottom of the page shows a mock of the Discord event with a cover placeholder, date and time, location, name and the description. The description is your template, rendered with the real renderer and its shortening rules for the next upcoming event (sample data, event "Rave Night" with six booked slots, when there is none), and it updates while you type, before saving. Nothing is sent to Discord.

**Event picture font.** One setting for the cover pictures of all Discord events. By default they use the title font of the poster template, and the page shows which font that is. Choose another font (also an uploaded one) and press **Save** to override it; **Reset to poster font** goes back. The choice never changes the poster template or the lineup posters. Covers of existing Discord events are drawn again without a new poster review; a cover whose poster is waiting for a new version keeps its old font until that version is approved. If the chosen font is removed, the poster title font is used.

### 7.14 DJ applications

Members can apply for the DJ role with a button. It is off by default.

**Needs.** The DJ role (setup step 4, Roles), an application channel and, while review is on, the DJ management channel (setup step 7). Without them the switch stays off and the setup step and the admin page say what is missing. The bot also needs to send messages in the application channel.

**Switch.** Turn it on in the optional **DJ applications** step of `/setup` or on the **DJ applications** page of the [admin page](#77-the-admin-page) (`/dj-applications`, tile **DJ applications**): the switch, the application channel, **Require admin review**, **Require application text from DJ**, the number of open applications and the list of declined applicants, each with a **Clear** button.

**Saving.** If you turn the switch on while a required setting is missing, the page still saves the channel and the review switch, keeps the feature off and names what is missing. If the feature is already on and a setting went missing later (for example the DJ role was deleted), the page saves your values and shows a warning that names what is missing; the landing tile then shows a warning dot and "on, missing: ...".

**Apply message.** The bot posts one message with an **Apply as DJ** button in the application channel. It removes the message when the feature is switched off, the channel changes or the bot is idle, and posts it again when the feature is available and the bot is active. A member who already has the DJ role is told so.

**With review (default).** Pressing the button posts a review message with **Accept** and **Decline** in the DJ management channel. The first decision wins. Nobody can decide their own application. Accept gives the DJ role, and the existing onboarding then sends the member the DJ profile questions in DMs. If the role cannot be given, the review stays open and shows why, and the admin log gets an entry. **Decline** is silent: the member gets no message and cannot apply again, and the Apply button answers that the application cannot be submitted right now. The decline stays until it is cleared with **Clear decline** on the review message or **Clear** on the admin page. After that the member can apply again.

**Application text.** With **Require application text from DJ** on (admin page only, off by default, used only while review is on), **Apply as DJ** opens a form with three required fields: about you and experience, main genre, and live or presets (a dropdown: Preset, Live stream, or Preset & live stream). The answers are shown under the review message in the DJ management channel; the bot needs **Embed Links** there. They are stored with the application, so a deleted review message comes back with them. Turning this switch or the review on or off keeps the existing Apply message; no second one is posted.

**Without review.** The role is given at once, the admin log gets an entry, and onboarding starts as for any new DJ.

**Members who leave.** An open application of a member who leaves the server is closed and its review message says so.

**Rights.** Accept and Decline need the right `button:dj-application-review`, **Clear decline** needs `button:dj-application-clear` (group DJs). Both start off for added admins until an owner switches them on in the **Default rights** tile or on the admin's rights page. Owners always may. The admin page needs no right: its password already gives full control.

---

## 8. Troubleshooting

### Bot exits immediately with "Missing required environment variables"

One or more required env vars are not set. The error message lists all missing variables. Check your `.env` file or Unraid container variables against the [Environment Variables](#3-environment-variables) table.

### "Database migration failed - is PostgreSQL reachable?"

The bot cannot connect to PostgreSQL at startup. Check:
- `POSTGRES_URL` is correct (host, port, database name, credentials)
- The PostgreSQL service is running
- Network connectivity between the bot container and PostgreSQL (use the internal IP on Unraid, not `localhost`)

### "Failed to connect to PostgreSQL - cannot start bot"

Same as above - the asyncpg pool could not be opened. Fix the connection string and restart.

### Bot exits with "Cannot use the Notion parent page"

This only happens when both Notion variables are set. To run without Notion, remove both. Otherwise the bot could not create or read its Notion databases at startup. Check:
- The parent page is shared with the integration (page menu → **Connections**)
- `NOTION_API_KEY` is the Internal Integration Secret of that integration
- `NOTION_PARENT_PAGE_ID` is the 32-character ID at the end of the page URL (see [section 2.3](#23-find-the-parent-page-id))
- The integration has the Read, Insert and Update content capabilities
- The Notion API is reachable from the bot container

The text after "Cause:" names the failing request. Fix the setting and restart the bot.

### Bot exits at startup and the cause names a property with the wrong type

Someone changed the type of a property the bot needs (e.g. `Slots` from Number to Text). The bot never changes a property type back by itself. Change the type back to the one listed in [section 2.4](#24-what-the-bot-creates) and restart the bot.

### A slot I edited in Notion went back to the old DJ

The bot changed that slot too before it saw your edit (a conflict), or your edit was not applied (a warning). Open the admin page, open **Notion sync** and choose **Keep Notion** or **Keep Postgres**; without a decision the bot's version wins after 24 hours (see [section 2.9](#29-conflicts-and-warnings)).

### A hand edit in Notion did nothing

The bot applies an edit only after the same checks as the matching command, and only on its next poll (every five minutes, while the bot is active). A rejected edit is listed as a warning on the admin page and in the log channel (`Notion edit not applied`) with the reason. Edits in the Bot data database are always ignored (see [section 2.10](#210-bot-data-is-read-only)).

### Booking and edits are paused after an update

The one-time import from Notion failed, or the bot could not find its Notion databases before that import ran. The log channel (`Import from Notion failed`) and the admin page list the rows to fix. Fix them in Notion, then press **Retry the import from Notion** on the admin page, or restart the bot (see [section 2.11](#211-backup-restore-rebuild-and-resync)).

### The bot does not answer

The bot is probably idle. Run `/config show`: it shows the `Bot status` row (followed by a blank line and `To change a setting, run /setup again.`). If it says `idle`, run `/setup` and press Activate on the last step. While idle, DJs get "I can't answer right now. Please try again later." and admins get "The bot is not active yet. Run /setup to finish the setup." for every command except `/setup` and `/config show`. If the bot does not respond to any command, check that it is online, the container log shows `Bot ready`, and your user ID is in `ADMIN_USER_IDS`.

### Posters are not made

Run `/poster show`: it lists what is missing. The usual causes are the Message Content Intent (switch it on in the Discord Developer Portal and restart the bot, see [7.12](#712-event-posters)), no poster image channel, no DJ Management channel, missing channel permissions, or no usable image in the image channel (the admin log names skipped images). Posters are made only for fully booked events.

### Admin log channel shows no messages

The log channel may not be configured yet. Run `/setup` as an admin user and pick the log channel (step 3). Until a log channel is set, entries are written to container stdout only. See [section 9](#9-the-admin-log-channel) for what the channel shows.

---

## 9. The Admin Log Channel

Set it in `/setup` (step 3, Log channel); `/config show` shows the current channel. The channel shows only what an organizer needs to know. Each entry is a short embed with the footer `RaveBot`.

| Entry | When it appears |
|---|---|
| `Booked` | A DJ booked a slot by DM, or you added one in Notion. |
| `Cancelled` | A DJ cancelled a slot by DM. |
| `Changed by an organizer` | An organizer booked or removed a DJ with `/book dj slot` or `/cancel dj slot`. |
| `Changed in Notion` | A DJ was removed from a slot by hand in Notion. |
| `Applied from Notion` | The bot took over hand edits made in Notion (changed values, bookings, new DJs or events). One entry per poll. |
| `Changed in the bot and in Notion` | A conflict: choose Keep Postgres or Keep Notion on the admin page. After 24 hours the bot's version wins (`Postgres kept after 24 h`). |
| `Notion edit not applied` | A warning: the bot did not apply a hand edit. Fix it in Notion or resync on the admin page. |
| `Data imported from Notion` | The one-time import after the update finished. |
| `Event canceled` | An organizer canceled an event with `/cancel event`. Lists the DJs who were booked. |
| `Event fully booked` | Every slot of an event has a DJ. Posted once per fill, and again if a slot opens and the event fills up once more. |
| `New DJ` | A DJ joined the pool. |
| `Message from <name>` | A user sent the bot a DM that is not part of a booking flow or a DJ profile conversation. |
| Critical problems | The bot could not DM a DJ, a Notion write failed, Notion could not be read, no more DJs are left to ask, the database is unavailable, or something else failed. These are red and have a `What to do` line. |

Button taps, the bot's own replies and routine sync work are not logged.

After an update, the first poll announces every future event that is already fully booked once. This does not repeat.

### Answering a user message

1. Open the `Message from <name>` entry in the log channel.
2. Click `Reply`. Only organizers can use it; everyone else gets a private refusal.
3. Type your answer in the popup and send it. The bot sends it to the user as a DM and confirms privately with `Sent.`
4. If the user has DMs from server members turned off, the bot tells you privately and the entry stays as it is.

The button works on old entries too, also after a restart.
