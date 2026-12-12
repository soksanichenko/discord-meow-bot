# Discord Meow Bot — Project Guide

## Overview

A Discord bot written in Python 3.12 with `discord.py` v2.7.1. Features: URL domain fixing (Reddit, Twitter, TikTok → privacy-friendly mirrors), voice channel auto-status, user timezone management, timestamp generation, birthday reminders, auto-responder, cross-platform music link conversion, message reminders, message statistics/leaderboard, Telegram channel relay, YouTube channel relay, Twitch stream relay, and scheduled event auto-start. Deployed via Ansible + Docker on a remote server.

## Project Structure

```
sources/
├── scripts/
│   ├── main.py           # Entry point — MeowBot class and startup
│   └── create_db.py      # DB initialization (run before alembic)
├── lib/
│   ├── cogs/             # Discord Cogs — one file per feature group
│   │   ├── admin.py      # ?sync-tree command + /bot-stats (owner only)
│   │   ├── auto_responder.py  # /auto-responder group + on_message listener
│   │   ├── birthdays.py  # /birthday group + hourly announcement scheduler
│   │   ├── domain_fixer.py  # /domain-fixer group (admin URL rule management)
│   │   ├── events.py     # Scheduled event auto-start (APScheduler one-shot jobs)
│   │   ├── guild.py      # /server group: info, list-members, timezone, settings
│   │   ├── help.py       # /help — dynamic help from live command tree
│   │   ├── messages.py   # URL domain fixing listener (on_message)
│   │   ├── music_links.py  # /music-links group + cross-platform link conversion
│   │   ├── reminders.py  # /reminders group (add, list, cancel)
│   │   ├── stats.py      # /stats group; delegates counting to StatsTracker
│   │   ├── telegram_relay.py  # /telegram-relay group + APScheduler polling
│   │   ├── twitch_relay.py    # /twitch-relay group + EventSub webhook callbacks + reconcile job
│   │   ├── user.py       # /get-timestamp, /set-timezone, /my-settings, /force-timezone, /timezones
│   │   ├── voice.py      # Voice channel auto-status
│   │   └── youtube_relay.py   # /youtube-relay group + APScheduler polling
│   ├── cogs/relay_utils.py   # Shared relay helpers: resolve_channel, parse_relay_id, build_relay_choices
│   ├── spotify.py        # Spotify Web API client + YouTube title matching utilities (music_links.py)
│   ├── twitch_webhook.py # POST /twitch/eventsub handler (HMAC check, ack, background processing) + StreamEvent
│   ├── twitch_subscriptions.py  # TwitchSubscriptionManager — Helix EventSub subscription create/delete/reconcile
│   ├── scheduler.py      # ReminderScheduler — wraps APScheduler for /reminders
│   ├── stats_tracker.py  # StatsTracker — exact-once message counting (live, catch-up, import, reset)
│   ├── views/
│   │   └── reminders.py  # RemindModal, RescheduleView, parse_when() (used by reminders.py cog)
│   ├── utils/            # Shared helpers used across cogs
│   │   ├── logger.py     # Logger singleton
│   │   ├── metrics.py    # Shared Prometheus metrics (counters, gauges, histogram)
│   │   ├── get_timestamp.py  # Timestamp parsing, autocomplete, TimestampFormatView
│   │   ├── discord_utils.py  # require_timezone, get_command, guild helpers
│   │   ├── domains_fixer.py  # URLFixer class + fix_urls()
│   │   └── twitch_eventsub.py  # Pure EventSub helpers: signature check, dedupe, subscription plan, missed-start note
│   ├── db/
│   │   ├── __init__.py   # Async engine + session factory
│   │   ├── models.py     # SQLAlchemy ORM models
│   │   ├── utils.py      # DB helper utilities
│   │   ├── crud/base.py  # Generic CRUD class (CRUDBase — get, create, update, delete, upsert)
│   │   ├── operations/   # Domain-specific: users.py, guilds.py, birthdays.py, auto_responder.py,
│   │   │                 #   domain_fixers.py, music_links.py, reminders.py, stats.py,
│   │   │                 #   telegram_relay.py, twitch_live_session.py,
│   │   │                 #   twitch_relay.py, voice_channels.py,
│   │                 #   youtube_relay.py, youtube_live_session.py
│   │   └── alembic/      # Migrations
├── config.py             # Pydantic settings — DBConfig + Config
└── alembic.ini
ansible/                  # Deployment — see Deployment section
deploy.sh                 # Runs ansible-playbook for zelgray.work inventory
```

## Architecture Principles

- **Cogs** are the top-level feature boundaries. Each cog registers its own Discord commands and event listeners. Add new features by creating a new cog and loading it in `setup_hook()` in `main.py`.
- **Async everywhere.** Use `psycopg3` for DB, `discord.py` 2.x async API, a fresh session per operation (`async with AsyncSession()`). Never block the event loop.
- **Admin commands check permissions at runtime.** `@app_commands.default_permissions` is ignored on subcommands and can be overridden by guild admins, so every admin command also carries `@app_commands.checks.has_permissions(manage_guild=True)` (enforced by `tests/cogs/test_permissions.py`).
- **CRUD layer is generic.** `crud/base.py` provides typed generic operations. Domain-specific logic (e.g., upsert a user) lives in `db/operations/`.
- **Config is environment-driven.** All secrets come from environment variables (see `config.py`). No secrets in code or YAML.

## Configuration

Pydantic Settings (`sources/config.py`). All values can be set via environment variables:

| Variable | Description |
|---|---|
| `DISCORD_TOKEN` | Bot token |
| `DB_LOGIN` | PostgreSQL user |
| `DB_PASSWORD` | PostgreSQL password (URL-encoded automatically) |
| `DB_HOST` | PostgreSQL host |
| `DB_DATABASE` | Database name |
| `DB_PORT` | PostgreSQL port (default: 5432) |
| `BIRTHDAY_IMAGES_DIR` | Local path for stored birthday images (default: `/tmp/meow-bot-images`) |
| `YOUTUBE_API_KEY` | YouTube Data API v3 key (music link conversion + YouTube relay) |
| `SPOTIFY_API_CLIENT_ID` | Spotify Web API client ID |
| `SPOTIFY_API_CLIENT_SECRET` | Spotify Web API client secret |
| `RSSHUB_URL` | RSSHub base URL for Telegram relay (default: `https://rsshub.app`) |
| `TELEGRAM_RELAY_POLL_INTERVAL_MINUTES` | Telegram relay polling interval in minutes (default: 5) |
| `YOUTUBE_RELAY_POLL_INTERVAL_MINUTES` | YouTube relay polling interval in minutes (default: 5) |
| `TWITCH_CLIENT_ID` | Twitch application client ID (EventSub relay) |
| `TWITCH_CLIENT_SECRET` | Twitch application client secret |
| `TWITCH_EVENTSUB_SECRET` | Secret (10–100 ASCII characters; `openssl rand -hex 32`) Twitch signs EventSub webhook deliveries with. Required to use the Twitch relay |
| `TWITCH_EVENTSUB_CALLBACK_URL` | Public HTTPS URL Twitch delivers webhooks to (`https://zelgray.work/discord-bot/twitch/eventsub` in production). Required to use the Twitch relay |
| `TWITCH_RECONCILE_INTERVAL_MINUTES` | Twitch relay reconcile interval in minutes (default: 5) |
| `HEALTH_PORT` | Port for the internal HTTP server: `/health`, `/metrics` and the Twitch webhook route (default: `8080`) |

Both sync and async DB URLs use `postgresql+psycopg://` (psycopg3) and are constructed from the DB_* variables.

## Logging

Logger singleton: `sources/lib/utils/logger.py` → `Logger` (singleton class wrapping `logging.getLogger('discord')`)

```python
from sources.lib.utils.logger import Logger

self.logger = Logger()
self.logger.info('Processing guild: %s', guild.name)
```

Rules:
- Always use `Logger()` — do not instantiate `logging.Logger` directly.
- Always use %-formatting in log calls — no f-strings in logger arguments.

## Database

### Models

`sources/lib/db/models.py`:
- `Guild(id: BigInteger PK, name: Text)`
- `User(id: BigInteger PK, name: Text, timezone: Text)`
- `DomainFixer(id PK, source_domain, replacement_domain, override_subdomain nullable)` — URL replacement rules; `override_subdomain=NULL` keeps the original subdomain
- `GuildDomainFixer(guild_id FK, domain_fixer_id FK)` — many-to-many junction
- `GuildSettings(guild_id PK FK, birthday_channel_id, birthday_role_id, timezone, birthday_message, birthday_image_path)` — per-guild bot config
- `GuildMemberBirthday(guild_id+user_id PK, birthday_day, birthday_month, birth_year nullable, last_announced_year nullable)` — per-guild birthday records
- `MusicLinksChannel(guild_id+channel_id PK FK)` — channels where music link conversion is active
- `Reminder(id PK, user_id, channel_id, message_url, message_content, note, remind_at, created_at, is_sent)` — scheduled reminders
- `MessageStats(guild_id+user_id PK, message_count)` — aggregate message count per user per guild
- `StatsImportProgress(guild_id+channel_id PK, oldest_id, newest_id, is_completed)` — per-channel range of messages already counted; counts and range always move in one transaction (`apply_counts`)
- `StatsImportJob(guild_id PK, since nullable)` — requested history import that has not finished; resumed on every `on_ready`
- `TelegramRelay(id PK, guild_id FK, tg_username, discord_channel_id, last_entry_id nullable)` — Telegram channel → Discord channel relay
- `YouTubeRelay(id PK, guild_id FK, yt_channel_id, yt_channel_title, discord_channel_id, last_video_id nullable, seen_video_ids JSON, post_videos, post_shorts, post_lives, message_video nullable, message_short nullable, message_live nullable)` — YouTube channel → Discord channel relay; `seen_video_ids` is a sliding window of recently-posted video IDs for deduplication; `message_*` are custom notification texts (NULL = use built-in default)
- `YouTubeLiveSession(id PK, relay_id FK, video_id, discord_message_id nullable)` — tracks a live stream so the bot can edit the announcement when the stream ends; `discord_message_id=NULL` means a scheduled stream/premiere that is announced only once it actually starts
- `TwitchRelay(id PK, guild_id FK, twitch_user_id, twitch_login, discord_channel_id, custom_message nullable)` — Twitch channel → Discord channel relay
- `TwitchLiveSession(id PK, relay_id FK, discord_message_id nullable)` — tracks an ongoing Twitch live stream; unique per relay_id
- `VoiceChannel(channel_id PK, guild_id FK, name, status nullable)` — cached voice/stage channel records; status mirrors the last VOICE_CHANNEL_STATUS_UPDATE Gateway event; rows are kept in sync with Discord (creates, renames, deletes)
- `AutoResponder(id PK, guild_id FK, user_id, response_text, expires_at nullable)` — per-user auto-reply triggered when the user is mentioned; one row per guild+user; expires_at=NULL means never expires; 5-minute cooldown enforced in-memory

### Migrations

```bash
# Create a new migration after changing models.py
alembic -c sources/alembic.ini revision --autogenerate -m 'description'

# Apply migrations
alembic -c sources/alembic.ini upgrade head
```

Run `create_db.py` once before first alembic run (creates DB if not exists).

### CRUD Usage Pattern

`CRUDBase` is instantiated with a session and exposes `get`, `create`, `update`, `delete`, `delete_if_exists`, `upsert`:

```python
from sources.lib.db.crud.base import CRUDBase
from sources.lib.db.models import User

async with AsyncSession() as session:
    crud = CRUDBase(session)
    user = await crud.get(User, id=discord_id)
    await crud.upsert(User, {'id': discord_id}, {'name': name})
```

Domain-specific wrappers live in `sources/lib/db/operations/`.

## Command Structure

| Command | Cog | Description |
|---|---|---|
| `/birthday set/remove/view/list` | birthdays.py | Manage own birthday |
| `/birthday channel-set/remove` | birthdays.py | Set announcement channel (admin) |
| `/birthday role-set/remove` | birthdays.py | Set birthday role (admin) |
| `/birthday message-set/remove` | birthdays.py | Custom announcement message (admin) |
| `/birthday image-set/remove` | birthdays.py | Custom announcement image (admin) |
| `/birthday preview` | birthdays.py | Preview birthday announcement (admin) |
| `/birthday force` | birthdays.py | Set birthday for another user (admin) |
| `/birthday purge` | birthdays.py | Remove birthday for another user (admin) |
| `/birthday check` | birthdays.py | Announce today's birthdays and assign the role now (admin) |
| `/server info` | guild.py | Guild info |
| `/server list-members` | guild.py | List members |
| `/server timezone-set/remove` | guild.py | Guild fallback timezone (admin) |
| `/server settings` | guild.py | Show guild timezone (admin) |
| `/server permissions` | guild.py | Check bot permissions on this server and offer a fixed re-invite link (admin) |
| `/music-links channel-add/remove/list` | music_links.py | Manage music link channels (admin) |
| `/reminders add/list/cancel` | reminders.py | Message reminders |
| `/get-timestamp` | user.py | Generate Discord timestamp |
| `/set-timezone` | user.py | Set your own timezone |
| `/my-settings` | user.py | Show personal timezone |
| `/force-timezone` | user.py | Set timezone for another user (admin) |
| `/timezones` | user.py | Show timezone(s) for guild members (admin) |
| `/domain-fixer ...` | domain_fixer.py | URL domain rules (admin) |
| `/stats leaderboard` | stats.py | Top message senders |
| `/stats user [member]` | stats.py | Message count and rank of a member (default: you, ephemeral) |
| `/stats import [since]` | stats.py | Import message history (admin) |
| `/stats import-status` | stats.py | Show import progress (admin) |
| `/stats reset` | stats.py | Wipe statistics and rebuild them from history (admin) |
| `/telegram-relay add` | telegram_relay.py | Forward a Telegram channel to Discord (admin) |
| `/telegram-relay modify` | telegram_relay.py | Change Discord channel for a relay (admin) |
| `/telegram-relay remove` | telegram_relay.py | Stop forwarding a Telegram channel (admin) |
| `/telegram-relay list` | telegram_relay.py | Show active Telegram relays (admin) |
| `/youtube-relay add` | youtube_relay.py | Forward a YouTube channel's uploads to Discord (admin) |
| `/youtube-relay modify` | youtube_relay.py | Change Discord channel or content type filters for a relay (admin) |
| `/youtube-relay set-message` | youtube_relay.py | Set a custom notification message per content type (admin) |
| `/youtube-relay remove-message` | youtube_relay.py | Reset a notification message to default (admin) |
| `/youtube-relay remove` | youtube_relay.py | Stop forwarding a YouTube channel (admin) |
| `/youtube-relay list` | youtube_relay.py | Show active YouTube relays (admin) |
| `/twitch-relay sync` | twitch_relay.py | Delete and recreate the EventSub subscriptions for all or one channel — also how to rotate the secret (admin) |
| `/twitch-relay force-check` | twitch_relay.py | Check live status now and post a notification if one is missing (admin) |
| `/twitch-relay add` | twitch_relay.py | Forward a Twitch channel's streams to Discord (admin) |
| `/twitch-relay remove` | twitch_relay.py | Stop forwarding a Twitch channel (admin) |
| `/twitch-relay modify` | twitch_relay.py | Change the Discord channel for a relay (admin) |
| `/twitch-relay set-message` | twitch_relay.py | Set a custom stream notification message (admin) |
| `/twitch-relay remove-message` | twitch_relay.py | Reset notification message to default (admin) |
| `/twitch-relay list` | twitch_relay.py | Show active Twitch relays (admin) |
| `/auto-responder set` | auto_responder.py | Set your own auto-reply when mentioned (any user) |
| `/auto-responder remove` | auto_responder.py | Remove your own auto-reply (any user) |
| `/auto-responder list` | auto_responder.py | Show all active auto-responders in this guild (any user) |
| `/bot-stats` | admin.py | Live metrics embed: latency, relay counts, errors (bot owner only) |
| `/help [command]` | help.py | List all commands or show details for one; auto-reflects new commands |

## Adding a New Feature

1. Create `sources/lib/cogs/my_feature.py` with a `Cog` class.
2. Register slash commands with `@app_commands.command()`, event listeners with `@commands.Cog.listener()`.
3. Load the cog in `sources/scripts/main.py` → `setup_hook()`.
4. If new DB tables are needed: add model to `models.py`, add operations in `db/operations/`, generate migration, and **verify the migration applies cleanly against the real database** (credentials are in `.claude/settings.local.json` env vars — `DB_*`). Run: `DISCORD_TOKEN=dummy alembic -c sources/alembic.ini upgrade head`. Also check there is a single head with `alembic -c sources/alembic.ini heads` before running.

## Running Locally

```bash
# Install dependencies and pre-commit hook
./install_dependencies.sh

# Set environment variables (DISCORD_TOKEN, DB_*)
export DISCORD_TOKEN=...

# Initialize DB (first time only)
python sources/scripts/create_db.py

# Apply migrations
alembic -c sources/alembic.ini upgrade head

# Start bot
python sources/scripts/main.py
```

## Health & Metrics Endpoints

`main.py` starts an aiohttp HTTP server alongside the bot on `HEALTH_PORT` (default `8080`):

- `GET /health` → `200 {"status": "ok", "latency_ms": N}` when bot is ready
- `GET /health` → `503 {"status": "starting"}` while connecting to Discord
- `GET /metrics` → Prometheus text exposition format (see `sources/lib/utils/metrics.py` for the shared metrics and `main.py` for the bot-level gauges)
- `POST /twitch/eventsub` → Twitch EventSub webhook (`sources/lib/twitch_webhook.py`): HMAC-verified, answers 204 immediately and processes the event in the background; `404` when the Twitch relay is not configured

The port is published only to `127.0.0.1` on the host (Docker `published_ports`), so it is not externally reachable. nginx proxies exactly one path to it, `POST /discord-bot/twitch/eventsub` → `/twitch/eventsub` (no auth_basic: the HMAC is the authentication). `/health` and `/metrics` are not proxied: the deploy check and the Alloy blackbox probe hit `127.0.0.1:8080/health` directly, and `/metrics` is scraped by the Alloy monitoring agent.

## Deployment

Ansible-based, targets `zelgray.work` inventory. Secrets are managed via **Infisical** (Ansible `infisical.vault` collection) — not ansible-vault.

```bash
# Deploy to prod (zelgray.work)
./deploy.sh
```

For the default case (no `--tags`, prod inventory), `./deploy.sh` no longer builds/pushes Docker images locally. Instead it:
1. Runs tests locally (fast fail before pushing)
2. Verifies the current branch is `main` and the working tree is clean
3. `git push origin main`
4. Watches the existing GitHub Actions chain via `gh run watch`: `Test` → `Build` (pushes image to GHCR using the runner's own `GITHUB_TOKEN`) → `Deploy` (runs the Ansible playbook below from the runner)

No local GHCR login/credentials are needed for prod deploys. `gh` CLI must be authenticated (`gh auth status`).

Two cases still use the local path (`docker build` → `docker push`/`--local` SSH transfer → local `ansible-playbook`):
- `./deploy.sh --tags <tag>` — infra-only changes (e.g. `nginx`), no new image needed
- `./deploy.sh -i inventories/home-server` — CI only deploys to `zelgray.work`, so other inventories still run the full local flow

The Ansible playbook itself (`ansible-playbook -i inventories/zelgray.work -vv playbooks/deploy.yml`):
1. Starts container with startup sequence: `create_db.py` → `alembic upgrade head` → `main.py`
2. Log driver: `journald`; restart policy: `always`
3. Bind mounts:
   - `volumes/meow-bot/images/` → `/code/images` (read-write, birthday images; owned by the container's non-root user, see `bot_container_uid`)
4. After container restart, Ansible polls `http://127.0.0.1:8080/health` (up to 3 min) and fails the play if the bot doesn't come up healthy.
5. Container hardening: both containers drop all Linux capabilities and set `no-new-privileges` (role defaults `bot_cap_drop`/`bot_security_opts`, `rsshub_cap_drop`/`rsshub_security_opts`); the bot's root filesystem is read-only (`bot_read_only`) with a tmpfs `/tmp` (`bot_tmpfs`). Anything new that writes to disk must go to `/tmp` or the images mount; `TLDEXTRACT_CACHE` points tldextract's public-suffix cache at `/tmp`.
6. RSSHub runs `rsshub_image:rsshub_image_version` (an exact dated tag, never `latest`). `renovate.json` lets Renovate propose a new tag (weekends, 3-day release age, no automerge); merging that PR deploys it through the normal chain.
7. The `Deploy` workflow passes the built commit sha as `bot_image_tag` (the `Build` workflow tags every image with it), so a chained deploy ships exactly what was built. A manual run takes the `image_tag` input (default `latest`): use a commit sha to roll back.

## Tests

`tests/` contains a pytest suite covering pure logic and DB operations with mocked sessions. Run with `python -m pytest tests/ -q`. No Discord connection required.

## Key Dependencies

| Package | Version | Purpose |
|---|---|---|
| `discord.py` | 2.7.1 | Discord API |
| `SQLAlchemy[asyncio]` | 2.1.0 | ORM |
| `psycopg[binary]` | 3.3.5 | Async + sync PostgreSQL driver |
| `alembic` | 1.19.2 | DB migrations |
| `pydantic-settings` | 2.15.0 | Config from env vars |
| `tldextract` | 5.3.2 | URL domain extraction |
| `dateparser` | 1.4.3 | Natural language date parsing |
| `tzlocal` | 5.4.4 | Local timezone detection (transitive dependency of `APScheduler`/`dateparser`) |
| `APScheduler` | 3.11.3 | Scheduled tasks (birthday announcements, reminder delivery, event auto-start, relay polling, Twitch reconcile job) |
| `aiohttp` | 3.14.3 | HTTP client (YouTube API, Spotify API, Twitch API) |
| `feedparser` | 6.0.14 | RSS feed parsing (Telegram relay, YouTube relay) |
| `twitchAPI` | 4.5.0 | Twitch Helix client (streams, users, videos, EventSub subscription management); the webhook endpoint itself is our own |
| `prometheus_client` | 0.26.0 | Prometheus `/metrics` endpoint |
