# `/birthday check` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An admin command that announces today's birthdays and assigns the birthday role immediately.

**Architecture:** One data method returns today's birthdays of a guild by each member's local date; the hourly job filters it to 9:00 and unannounced, the command takes all of it. One delivery method serves both and returns outcome notes for the admin report. Role removal uses the same local date.

**Tech Stack:** Python 3.12, discord.py 2.7.1, APScheduler, pytz, pytest (asyncio auto mode).

**Spec:** `docs/superpowers/specs/2026-11-30-birthday-check-design.md`

## Global Constraints

- Command is admin only: both `default_permissions(manage_guild=True)` and `checks.has_permissions(manage_guild=True)`.
- Ephemeral reply, current server only, no parameters.
- No database schema changes.
- Single quotes, `Logger()` with %-formatting, Google-style docstrings.

## Review Focus

- Command run twice: the second run posts nothing (Task 2).
- 1 January local while UTC is still 31 December: the local year is marked and used for the age (Task 1).
- Posting fails: the birthday stays unannounced so a retry works (Task 2).
- Command and hourly job at the same moment: one announcement (Task 2).
- Report longer than 2000 characters: truncated, not rejected by Discord (Task 2).

---

### Task 1: Local birthday date for announcements and role removal

**Files:**
- Modify: `sources/lib/cogs/birthdays.py`
- Modify: `sources/lib/db/operations/birthdays.py` (delete `get_all_unannounced_birthdays_for_guild`)
- Modify: `tests/db/test_db_operations.py` (delete its tests)
- Create: `tests/cogs/test_birthday_delivery.py`

**Interfaces:**
- Produces:
  - `_utc_now() -> datetime`
  - `_BirthdayEvent`: field `local_now: datetime` added; property `is_announced -> bool` (`last_announced_year` is set and `>= local_now.year`)
  - `BirthdaysCog._resolve_local_now(user_id: int, guild_tz: str | None, now_utc: datetime) -> datetime | None` (user timezone, else guild; `None` if absent or unknown)
  - `BirthdaysCog._get_guild_birthdays_today(guild: discord.Guild, settings: GuildSettings, now_utc: datetime) -> tuple[list[_BirthdayEvent], list[int]]`: events for today (announced included); second item is user IDs without a usable timezone whose birthday is today in UTC. Non-members are ignored. Requires `settings.birthday_channel_id`. No Discord delivery calls.

- [ ] **Step 1: Write failing tests** in `tests/cogs/test_birthday_delivery.py`, with fixtures for a fake guild/member/role/channel and patched `get_guild_settings`, `get_guild_birthdays`, `get_user`, `get_guild_member_birthday`, `mark_birthday_announced`, `_utc_now`:
  - `test_role_kept_while_birthday_is_local_today`: Europe/Kyiv, birthday 30 Nov, now `2026-11-29 22:30 UTC` → `remove_roles` not awaited.
  - `test_role_removed_after_local_birthday_ends`: same, now `2026-11-30 22:30 UTC` → awaited once.
  - `test_role_removal_without_timezone_uses_utc_date`: no timezones, now `2026-11-30 12:00 UTC` → kept; `2026-12-01 00:30 UTC` → removed.
  - `test_hourly_events_only_at_nine_and_unannounced`: Kyiv, now `07:00 UTC` returns the event; `08:00 UTC` and `last_announced_year=2026` return none.
  - `test_local_year_across_new_year`: Pacific/Auckland, birthday 1 Jan, `last_announced_year=2026`, now `2026-12-31 20:00 UTC` (09:00 local) → one event; delivering it calls `mark_birthday_announced(guild, user, 2027)`.
  - `test_missing_timezone_reported_only_for_utc_today`: two members without timezone, one with today's date → only that ID in the second item.
- [ ] **Step 2:** `python -m pytest tests/cogs/test_birthday_delivery.py -q` → FAIL.
- [ ] **Step 3: Implement.** `_get_todays_birthday_events` keeps its signature and becomes a filter over `_get_guild_birthdays_today` (`local_now.hour == 9 and not is_announced`), reading records with `get_guild_birthdays`. `_send_birthday_greetings` uses `event.local_now.year` for the age and the mark. `_remove_expired_birthday_roles` compares with `_resolve_local_now(...) or now_utc`. Delete the orphaned DB function, its import and tests.
- [ ] **Step 4:** `python -m pytest tests/ -q` → all pass.
- [ ] **Step 5:** Commit `fix(birthdays): use the member's local date for role removal and announced year`.

### Task 2: `/birthday check` command

**Files:**
- Modify: `sources/lib/cogs/birthdays.py`
- Test: `tests/cogs/test_birthday_delivery.py`
- Modify: `README.md` (Birthday Reminders), `CLAUDE.md` (command table)

**Interfaces:**
- Consumes: everything from Task 1.
- Produces:
  - `BirthdaysCog._deliver_birthday(event: _BirthdayEvent) -> list[str]`: outcome notes. Role first, then announcement; an announced event gets the role only and needs no channel; an unannounced event with a deleted channel gets neither.
  - `_format_check_report(guild: discord.Guild, results: list[tuple[int, list[str]]]) -> str`: one line `**display_name** — note, note` per member; `No birthdays today on this server.` when empty; at most 2000 characters, ending in `…` when cut.
  - `BirthdaysCog.check`, `@birthday.command(name='check', description="Announce today's birthdays and assign the birthday role now")`
  - `BirthdaysCog._lock: asyncio.Lock`, held by both the hourly job and the command.

Notes (exact): `announced`, `already announced`, `role assigned`, `role already assigned`, `role not assigned: role not found`, `role not assigned: missing permissions`, `role not assigned: Discord error`, `not announced: birthday channel not found`, `not announced: missing permissions in the birthday channel`, `not announced: Discord error`. No role note when no role is configured. Skipped member: `skipped: no timezone (use /force-timezone or /server timezone-set)`. No configured channel: reply `No birthday channel is set. Use /birthday channel-set first.`

- [ ] **Step 1: Write failing tests:**
  - `test_check_announces_and_assigns_role_outside_nine`: one post, one `add_roles`, marked, reply contains `announced, role assigned` order-independent, ephemeral.
  - `test_check_twice_posts_once` (the fake mark updates the record): second reply contains `already announced`.
  - `test_check_announced_only_adds_missing_role`: no post, `add_roles` awaited.
  - `test_failed_post_is_not_marked`: send raises `discord.Forbidden` → not marked, note present.
  - `test_role_forbidden_still_announces`.
  - `test_check_without_channel`: exact reply, no `add_roles`.
  - `test_check_reports_missing_timezone`.
  - `test_concurrent_check_and_cron_announce_once`: now at 09:00 local, `asyncio.gather` of both, `send` yields with `asyncio.sleep(0)` → one send.
  - `test_report_truncated`: 200 results → `len <= 2000` and ends with `…`.
- [ ] **Step 2:** run the file → FAIL.
- [ ] **Step 3: Implement** per Interfaces. `_send_birthday_greetings` loops over `_deliver_birthday`. The command defers ephemerally before taking the lock.
- [ ] **Step 4:** `python -m pytest tests/ -q` → all pass (includes the permission test for the new command); `ruff check` and `ruff format --check` on changed files → clean.
- [ ] **Step 5:** Update docs: README says the role is removed when the member's local birthday ends and lists `/birthday check` (admin); CLAUDE.md table gets `| /birthday check | birthdays.py | Announce today's birthdays and assign the role now (admin) |`.
- [ ] **Step 6:** Commit `feat(birthdays): add /birthday check to announce today's birthdays on demand`.
