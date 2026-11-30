# `/birthday check` — design

## Intent

An admin adds a forgotten birthday record on the day itself and needs the
announcement and the birthday role right away. Today the hourly job only
announces when it is 9:00 in the member's timezone, so a record added later is
never announced that year.

## Goals

- `/birthday check` processes every birthday that is today on the current server,
  without waiting for 9:00.
- The admin sees what happened and why anything was skipped.
- A role assigned by the command (or by the hourly job) stays for the member's
  whole local birthday.

## Non-goals

- Automatic announcement from `/birthday force` or `/birthday set`.
- A per-member parameter or a way to re-post an announcement.
- Database schema changes.

## Approaches

1. **A separate admin command** (picked): covers records added by admins and by
   members, and leaves existing commands unchanged.
2. Announce from `/birthday force`: no extra step, but changes an existing
   command and misses records members add themselves.

## Behaviour

- Admin only (Manage Server), no parameters, current server only, ephemeral reply.
- "Today" is the date in the member's timezone, falling back to the server
  timezone. Members with neither are skipped.
- Not yet announced this year: post to the birthday channel, assign the role,
  mark as announced so the hourly job does not post again.
- Already announced: only assign the role if it is missing.
- The report lists who was announced, who got the role, who was skipped or failed
  and why: no timezone, no birthday channel, channel not found, missing
  permissions.
- Without a configured birthday channel nothing is posted and no role is
  assigned, as in the hourly job.

## Role removal fix

Role removal compares the birthday with the same local date the announcement
uses. Without any usable timezone it keeps comparing with the UTC date.

## Left to the builder

- The announced year and the age are based on the member's local year.
- The hourly job and the command must not run concurrently, so that one birthday
  is never announced twice.
