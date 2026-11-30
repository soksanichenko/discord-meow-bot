"""Birthdays cog — per-server birthday tracking, announcements, and role assignment."""

from __future__ import annotations

import asyncio
import calendar
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import discord
import pytz
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from discord import app_commands
from discord.ext import commands

from sources.config import config
from sources.lib.db.models import GuildMemberBirthday, GuildSettings
from sources.lib.db.operations.birthdays import (
    get_guild_birthdays,
    get_guild_member_birthday,
    get_guild_settings,
    mark_birthday_announced,
    remove_guild_member_birthday,
    set_guild_member_birthday,
    upsert_guild_settings,
)
from sources.lib.db.operations.users import get_user
from sources.lib.utils.logger import Logger

_ANNOUNCEMENT_HOUR = 9
_MAX_IMAGE_SIZE = 2 * 1024 * 1024  # 2 MB
_ALLOWED_CONTENT_TYPES = {'image/png', 'image/jpeg', 'image/gif', 'image/webp'}
_CONTENT_TYPE_TO_EXT = {
    'image/png': 'png',
    'image/jpeg': 'jpg',
    'image/gif': 'gif',
    'image/webp': 'webp',
}
_DEFAULT_MESSAGE = '🎂 Happy birthday, {mention}! 🎉'
_DEFAULT_MESSAGE_WITH_AGE = (
    "🎂 Happy birthday, {mention}! You're turning **{age}** today! 🎉"
)
_PLACEHOLDER_RE = re.compile(r'\{(mention|username|display_name|age)\}')
_MAX_REPLY_LENGTH = 2000  # Discord message content limit
_NO_TIMEZONE_NOTE = 'skipped: no timezone (use /force-timezone or /server timezone-set)'


@dataclass
class _BirthdayEvent:
    """Carries all data needed to announce one birthday — no Discord API calls inside."""

    guild_id: int
    user_id: int
    channel_id: int
    role_id: int | None
    birth_year: int | None
    local_now: datetime
    record: GuildMemberBirthday

    @property
    def is_announced(self) -> bool:
        """Return True if this local year's announcement was already sent."""
        announced = self.record.last_announced_year
        return announced is not None and announced >= self.local_now.year


def _utc_now() -> datetime:
    """Return the current time in UTC."""
    return datetime.now(tz=UTC)


def _is_birthday(record: GuildMemberBirthday, now: datetime) -> bool:
    """Return True if the date of ``now`` is the day and month of the birthday.

    Args:
        record: The birthday record.
        now: The moment to check, in the timezone whose date matters.
    """
    return (record.birthday_month, record.birthday_day) == (now.month, now.day)


def _format_check_report(
    guild: discord.Guild, results: list[tuple[int, list[str]]]
) -> str:
    """Render the /birthday check reply, cut to fit into one Discord message.

    Args:
        guild: The guild the members belong to.
        results: Pairs of user ID and outcome notes.
    """
    if not results:
        return 'No birthdays today on this server.'

    lines: list[str] = []
    for user_id, notes in results:
        member = guild.get_member(user_id)
        name = member.display_name if member else f'Unknown user ({user_id})'
        lines.append(f'**{name}** — {", ".join(notes)}')

    report = '\n'.join(lines)
    if len(report) > _MAX_REPLY_LENGTH:
        report = f'{report[: _MAX_REPLY_LENGTH - 1]}…'
    return report


def _format_message(
    template: str | None,
    member: discord.Member,
    birth_year: int | None,
    current_year: int,
) -> str:
    """Render the birthday announcement message.

    Uses the custom template if provided, otherwise falls back to the default.
    Available variables: {mention}, {username}, {display_name}, {age}.

    Substitutes only exact, bare placeholders (no format specs, no attribute
    access) so an admin-supplied template can't trigger a format-spec DoS
    (e.g. {mention:>300000000}) or attribute traversal (e.g. {mention.__globals__}).
    Anything else is left as literal text.

    Args:
        template: Custom message template, or None for the default.
        member: The birthday member.
        birth_year: The member's birth year, or None if not set.
        current_year: The current calendar year.
    """
    age = _format_ordinal(current_year - birth_year) if birth_year else ''
    if template is None:
        template = _DEFAULT_MESSAGE_WITH_AGE if birth_year else _DEFAULT_MESSAGE
    values = {
        'mention': member.mention,
        'username': member.name,
        'display_name': member.display_name,
        'age': age,
    }
    return _PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], template)


def _format_ordinal(n: int) -> str:
    """Return n with its English ordinal suffix (1st, 2nd, 3rd, 4th…).

    Args:
        n: A positive integer.
    """
    if 11 <= (n % 100) <= 13:
        suffix = 'th'
    else:
        suffix = {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')
    return f'{n}{suffix}'


def _validate_date(day: int, month: int, year: int | None) -> bool:
    """Return True if the day/month/year combination is a valid calendar date.

    Args:
        day: Day of month.
        month: Month number (1–12).
        year: Optional year; leap-year validation uses 2000 when omitted.
    """
    try:
        calendar.monthrange(year or 2000, month)
        return 1 <= day <= calendar.monthrange(year or 2000, month)[1]
    except (ValueError, OverflowError):
        return False


class BirthdaysCog(commands.Cog):
    """Per-server birthday tracking with daily announcements and birthday role assignment."""

    birthday = app_commands.Group(
        name='birthday',
        description='Birthday tracking commands',
    )

    def __init__(self, bot: commands.Bot) -> None:
        """Initialise the cog.

        Args:
            bot: The Discord bot instance.
        """
        self.bot = bot
        self._logger = Logger()
        self._scheduler = AsyncIOScheduler()
        # The hourly job and /birthday check must not announce the same birthday.
        self._lock = asyncio.Lock()

    async def cog_load(self) -> None:
        """Start the hourly birthday scheduler and ensure the images directory exists."""
        Path(config.birthday_images_dir).mkdir(parents=True, exist_ok=True)
        self._scheduler.add_job(
            self._birthday_cron_job,
            trigger='cron',
            minute=0,
            id='birthday_hourly',
            replace_existing=True,
        )
        self._scheduler.start()
        self._logger.info('Birthday scheduler started (runs every hour at :00)')

    def cog_unload(self) -> None:
        """Stop the birthday scheduler."""
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)
            self._logger.info('Birthday scheduler stopped')

    # ------------------------------------------------------------------
    # Cron job
    # ------------------------------------------------------------------

    async def _resolve_local_now(
        self, user_id: int, guild_tz: str | None, now_utc: datetime
    ) -> datetime | None:
        """Return the current time in a member's effective timezone.

        The member's own timezone wins over the guild one.

        Args:
            user_id: Discord user ID.
            guild_tz: The guild fallback timezone, if configured.
            now_utc: The current time in UTC.

        Returns:
            The local time, or None if there is no usable timezone.
        """
        db_user = await get_user(user_id)
        tz_str = (db_user.timezone if db_user else None) or guild_tz
        if not tz_str:
            return None

        try:
            tz = pytz.timezone(tz_str)
        except pytz.UnknownTimeZoneError:
            self._logger.warning('Unknown timezone %r for user %d', tz_str, user_id)
            return None

        return now_utc.astimezone(tz)

    async def _get_guild_birthdays_today(
        self, guild: discord.Guild, settings: GuildSettings, now_utc: datetime
    ) -> tuple[list[_BirthdayEvent], list[int]]:
        """Return the guild members whose birthday is today in their local time.

        Pure data logic — no Discord delivery calls.

        Args:
            guild: The guild to check.
            settings: Its settings, with a birthday channel configured.
            now_utc: The current time in UTC.

        Returns:
            Today's events, announced ones included, and the IDs of members with
            no usable timezone whose birthday is today in UTC.
        """
        events: list[_BirthdayEvent] = []
        without_timezone: list[int] = []

        for bday in await get_guild_birthdays(guild.id):
            if guild.get_member(bday.user_id) is None:
                continue

            local_now = await self._resolve_local_now(
                bday.user_id, settings.timezone, now_utc
            )
            if local_now is None:
                if _is_birthday(bday, now_utc):
                    without_timezone.append(bday.user_id)
                continue

            if _is_birthday(bday, local_now):
                events.append(
                    _BirthdayEvent(
                        guild_id=guild.id,
                        user_id=bday.user_id,
                        channel_id=settings.birthday_channel_id,
                        role_id=settings.birthday_role_id,
                        birth_year=bday.birth_year,
                        local_now=local_now,
                        record=bday,
                    )
                )

        return events, without_timezone

    async def _get_todays_birthday_events(self) -> list[_BirthdayEvent]:
        """Return unannounced birthday events where it is currently 9am in the user's timezone.

        Uses the user's personal timezone first; falls back to the guild timezone.
        Guilds without a birthday channel or any usable timezone are skipped.

        Pure data logic — no Discord delivery calls.
        """
        now_utc = _utc_now()
        events: list[_BirthdayEvent] = []

        for guild in self.bot.guilds:
            settings = await get_guild_settings(guild.id)
            if not settings or not settings.birthday_channel_id:
                continue

            todays, _ = await self._get_guild_birthdays_today(guild, settings, now_utc)
            events.extend(
                event
                for event in todays
                if event.local_now.hour == _ANNOUNCEMENT_HOUR and not event.is_announced
            )

        return events

    async def _assign_birthday_role(self, member: discord.Member, role_id: int) -> str:
        """Give the member the birthday role if they don't have it yet.

        Args:
            member: The birthday member.
            role_id: The configured birthday role ID.

        Returns:
            A note describing the outcome.
        """
        role = member.guild.get_role(role_id)
        if role is None:
            return 'role not assigned: role not found'
        if role in member.roles:
            return 'role already assigned'

        try:
            await member.add_roles(role, reason='Birthday')
        except discord.Forbidden:
            self._logger.warning(
                'Cannot assign birthday role in guild %d — missing permissions',
                member.guild.id,
            )
            return 'role not assigned: missing permissions'
        except discord.HTTPException as exc:
            self._logger.warning('Failed to assign birthday role: %s', exc)
            return 'role not assigned: Discord error'
        return 'role assigned'

    async def _deliver_birthday(self, event: _BirthdayEvent) -> list[str]:
        """Assign the birthday role and post the announcement if still due.

        Args:
            event: One birthday event.

        Returns:
            Notes describing what happened.
        """
        guild = self.bot.get_guild(event.guild_id)
        if guild is None:
            return []

        member = guild.get_member(event.user_id)
        if member is None:
            return []

        channel = guild.get_channel(event.channel_id)
        if channel is None and not event.is_announced:
            self._logger.warning(
                'Birthday channel %d not found in guild %d',
                event.channel_id,
                event.guild_id,
            )
            return ['not announced: birthday channel not found']

        notes: list[str] = []
        if event.role_id:
            notes.append(await self._assign_birthday_role(member, event.role_id))

        if event.is_announced:
            return [*notes, 'already announced']

        settings = await get_guild_settings(event.guild_id)
        try:
            await self._send_announcement(
                channel, member, event.birth_year, settings, event.local_now.year
            )
        except (discord.Forbidden, discord.HTTPException) as exc:
            self._logger.warning(
                'Failed to send birthday message in guild %d: %s',
                event.guild_id,
                exc,
            )
            reason = (
                'missing permissions in the birthday channel'
                if isinstance(exc, discord.Forbidden)
                else 'Discord error'
            )
            return [*notes, f'not announced: {reason}']

        await mark_birthday_announced(
            event.guild_id, event.user_id, event.local_now.year
        )
        self._logger.info(
            'Birthday announced for user %d in guild %d',
            event.user_id,
            event.guild_id,
        )
        return [*notes, 'announced']

    async def _send_birthday_greetings(self, events: list[_BirthdayEvent]) -> None:
        """Assign birthday roles and post announcements for each event.

        Args:
            events: List of birthday events produced by _get_todays_birthday_events.
        """
        for event in events:
            await self._deliver_birthday(event)

    @staticmethod
    async def _send_announcement(
        channel: discord.TextChannel,
        member: discord.Member,
        birth_year: int | None,
        settings: GuildSettings | None,
        current_year: int,
    ) -> None:
        """Build and send a birthday announcement embed to the given channel.

        Args:
            channel: The Discord text channel to post in.
            member: The birthday member.
            birth_year: The member's birth year, or None if not set.
            settings: Guild settings (may be None if not configured).
            current_year: The current calendar year.
        """
        template = settings.birthday_message if settings else None
        image_path_str = settings.birthday_image_path if settings else None

        message = _format_message(template, member, birth_year, current_year)
        embed = discord.Embed(description=message, colour=discord.Colour.gold())

        file: discord.File | None = None
        if image_path_str:
            image_path = Path(image_path_str)
            if image_path.exists():
                file = discord.File(image_path, filename=f'birthday{image_path.suffix}')
                embed.set_image(url=f'attachment://birthday{image_path.suffix}')

        if file:
            await channel.send(embed=embed, file=file)
        else:
            await channel.send(embed=embed)

    async def _remove_expired_birthday_roles(self) -> None:
        """Strip the birthday role from members whose local birthday is over.

        Members without a usable timezone are compared with the UTC date.
        """
        now_utc = _utc_now()

        for guild in self.bot.guilds:
            settings = await get_guild_settings(guild.id)
            if not settings or not settings.birthday_role_id:
                continue

            role = guild.get_role(settings.birthday_role_id)
            if role is None:
                continue

            for member in role.members:
                bday = await get_guild_member_birthday(guild.id, member.id)
                if bday is not None:
                    local_now = await self._resolve_local_now(
                        member.id, settings.timezone, now_utc
                    )
                    if _is_birthday(bday, local_now or now_utc):
                        continue

                try:
                    await member.remove_roles(role, reason='Birthday ended')
                except (discord.Forbidden, discord.HTTPException) as exc:
                    self._logger.warning(
                        'Failed to remove birthday role from %d in guild %d: %s',
                        member.id,
                        guild.id,
                        exc,
                    )

    async def _birthday_cron_job(self) -> None:
        """Daily cron job: remove expired roles, then send new birthday announcements."""
        self._logger.info('Running daily birthday job')
        try:
            async with self._lock:
                await self._remove_expired_birthday_roles()
                events = await self._get_todays_birthday_events()
                await self._send_birthday_greetings(events)
            self._logger.info(
                'Birthday job complete — announced %d birthday(s)', len(events)
            )
        except Exception as exc:
            self._logger.error('Birthday cron job failed: %s', exc)

    # ------------------------------------------------------------------
    # User commands
    # ------------------------------------------------------------------

    @birthday.command(name='set', description='Set your birthday on this server')
    @app_commands.describe(
        day='Day of birth (1–31)',
        month='Month of birth (1–12)',
        year='Year of birth (optional — used to display your age)',
    )
    async def birthday_set(
        self,
        interaction: discord.Interaction,
        day: app_commands.Range[int, 1, 31],
        month: app_commands.Range[int, 1, 12],
        year: int | None = None,
    ) -> None:
        """Set your birthday on this server.

        Args:
            interaction: The Discord interaction.
            day: Day of birth.
            month: Month of birth.
            year: Optional birth year.
        """
        if not _validate_date(day, month, year):
            await interaction.response.send_message(
                'That date is not valid. Please check the day and month combination.',
                ephemeral=True,
            )
            return

        if year is not None and not (1900 <= year <= datetime.now(tz=UTC).year):
            await interaction.response.send_message(
                'Year must be between 1900 and the current year.',
                ephemeral=True,
            )
            return

        await set_guild_member_birthday(
            guild_id=interaction.guild_id,
            user_id=interaction.user.id,
            day=day,
            month=month,
            year=year,
        )

        month_name = calendar.month_name[month]
        date_str = f'{day} {month_name}'
        if year:
            date_str += f' {year}'

        await interaction.response.send_message(
            f'Your birthday has been set to **{date_str}** on this server.',
            ephemeral=True,
        )

    @birthday.command(
        name='remove', description='Remove your birthday from this server'
    )
    async def birthday_remove(self, interaction: discord.Interaction) -> None:
        """Remove your birthday record from this server.

        Args:
            interaction: The Discord interaction.
        """
        deleted = await remove_guild_member_birthday(
            interaction.guild_id, interaction.user.id
        )
        if not deleted:
            await interaction.response.send_message(
                "You don't have a birthday set on this server.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            'Your birthday has been removed from this server.',
            ephemeral=True,
        )

    @birthday.command(name='view', description="View your or another member's birthday")
    @app_commands.describe(
        user='The member whose birthday you want to see (defaults to yourself)'
    )
    async def birthday_view(
        self,
        interaction: discord.Interaction,
        user: discord.Member | None = None,
    ) -> None:
        """View a member's birthday on this server.

        Args:
            interaction: The Discord interaction.
            user: The member to look up; defaults to the caller.
        """
        target = user or interaction.user
        bday = await get_guild_member_birthday(interaction.guild_id, target.id)

        if bday is None:
            if target == interaction.user:
                msg = "You don't have a birthday set on this server."
            else:
                msg = (
                    f'**{target.display_name}** has not set a birthday on this server.'
                )
            await interaction.response.send_message(msg, ephemeral=True)
            return

        month_name = calendar.month_name[bday.birthday_month]
        date_str = f'{bday.birthday_day} {month_name}'
        if bday.birth_year:
            date_str += f' {bday.birth_year}'

        if target == interaction.user:
            msg = f'Your birthday on this server is set to **{date_str}**.'
        else:
            msg = f"**{target.display_name}**'s birthday on this server is **{date_str}**."

        await interaction.response.send_message(msg, ephemeral=True)

    @birthday.command(name='list', description='View all birthdays set on this server')
    @app_commands.describe(month='Filter by month; omit to show all')
    @app_commands.choices(
        month=[
            app_commands.Choice(name=calendar.month_name[m], value=m)
            for m in range(1, 13)
        ]
    )
    async def birthday_list(
        self,
        interaction: discord.Interaction,
        month: app_commands.Choice[int] | None = None,
    ) -> None:
        """List birthday records for this server, optionally filtered by month.

        Args:
            interaction: The Discord interaction.
            month: Optional month number to filter results.
        """
        await interaction.response.defer(ephemeral=True)
        month_value = month.value if month else None
        birthdays = await get_guild_birthdays(interaction.guild_id, month=month_value)

        if not birthdays:
            msg = (
                f'No birthdays set for {month.name}.'
                if month
                else 'No birthdays have been set on this server.'
            )
            await interaction.followup.send(msg)
            return

        title = f'Birthdays in {month.name}' if month else 'Birthdays on this server'
        embed = discord.Embed(title=title, colour=discord.Colour.blurple())

        lines: list[str] = []
        for bday in birthdays:
            member = interaction.guild.get_member(bday.user_id)
            name = member.display_name if member else f'Unknown user ({bday.user_id})'
            month_name = calendar.month_abbr[bday.birthday_month]
            date_str = f'{bday.birthday_day} {month_name}'
            if bday.birth_year:
                date_str += f' {bday.birth_year}'
            lines.append(f'**{name}** — {date_str}')

        # Discord embed field value limit is 1024 chars; split into chunks if needed.
        chunk: list[str] = []
        chunk_len = 0
        field_index = 0
        for line in lines:
            if chunk_len + len(line) + 1 > 1024:
                embed.add_field(
                    name='\u200b' if field_index > 0 else 'Members',
                    value='\n'.join(chunk),
                    inline=False,
                )
                chunk = []
                chunk_len = 0
                field_index += 1
            chunk.append(line)
            chunk_len += len(line) + 1

        if chunk:
            embed.add_field(
                name='\u200b' if field_index > 0 else 'Members',
                value='\n'.join(chunk),
                inline=False,
            )

        await interaction.followup.send(embed=embed)

    # ------------------------------------------------------------------
    # Admin commands
    # ------------------------------------------------------------------

    @birthday.command(
        name='channel-set', description='Set the birthday announcement channel'
    )
    @app_commands.describe(
        channel='The text channel where birthday announcements will be posted'
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def channel_set(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ) -> None:
        """Configure the birthday announcement channel for this server.

        Args:
            interaction: The Discord interaction.
            channel: The target text channel.
        """
        await upsert_guild_settings(
            interaction.guild_id, birthday_channel_id=channel.id
        )
        await interaction.response.send_message(
            f'Birthday announcements will be posted in {channel.mention}.',
            ephemeral=True,
        )

    @birthday.command(
        name='channel-remove',
        description='Remove the configured birthday announcement channel',
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def channel_remove(self, interaction: discord.Interaction) -> None:
        """Clear the birthday announcement channel for this server.

        Args:
            interaction: The Discord interaction.
        """
        await upsert_guild_settings(interaction.guild_id, birthday_channel_id=None)
        await interaction.response.send_message(
            'Birthday announcement channel has been removed.',
            ephemeral=True,
        )

    @birthday.command(name='role-set', description='Set the birthday role')
    @app_commands.describe(role='The role to assign to members on their birthday')
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def role_set(
        self,
        interaction: discord.Interaction,
        role: discord.Role,
    ) -> None:
        """Configure the birthday role for this server.

        Args:
            interaction: The Discord interaction.
            role: The role to assign on birthdays.
        """
        if role.managed or role.is_default():
            await interaction.response.send_message(
                f'**{role.name}** is managed by an integration and cannot be used as a birthday role.',
                ephemeral=True,
            )
            return

        if role >= interaction.guild.me.top_role:
            await interaction.response.send_message(
                f"**{role.name}** is at or above the bot's highest role and cannot be assigned.",
                ephemeral=True,
            )
            return

        # Without this, a manager could make the bot hand out roles above their own.
        if (
            interaction.user.id != interaction.guild.owner_id
            and role >= interaction.user.top_role
        ):
            await interaction.response.send_message(
                f'**{role.name}** is at or above your highest role and cannot be used.',
                ephemeral=True,
            )
            return

        await upsert_guild_settings(interaction.guild_id, birthday_role_id=role.id)
        await interaction.response.send_message(
            f'**{role.name}** will be assigned to members on their birthday.',
            ephemeral=True,
        )

    @birthday.command(
        name='role-remove', description='Remove the configured birthday role'
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def role_remove(self, interaction: discord.Interaction) -> None:
        """Clear the birthday role for this server.

        Args:
            interaction: The Discord interaction.
        """
        await upsert_guild_settings(interaction.guild_id, birthday_role_id=None)
        await interaction.response.send_message(
            'Birthday role has been removed.',
            ephemeral=True,
        )

    @birthday.command(
        name='message-set', description='Set a custom birthday announcement message'
    )
    @app_commands.describe(
        message=(
            'Message text. Variables: {mention}, {username}, {display_name}, {age}'
        )
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def message_set(self, interaction: discord.Interaction, message: str) -> None:
        """Set a custom birthday announcement message template for this server.

        Args:
            interaction: The Discord interaction.
            message: The message template string.
        """
        await upsert_guild_settings(interaction.guild_id, birthday_message=message)
        await interaction.response.send_message(
            'Birthday announcement message has been set.',
            ephemeral=True,
        )

    @birthday.command(
        name='message-remove',
        description='Remove the custom birthday announcement message',
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def message_remove(self, interaction: discord.Interaction) -> None:
        """Clear the custom birthday message, reverting to the default.

        Args:
            interaction: The Discord interaction.
        """
        await upsert_guild_settings(interaction.guild_id, birthday_message=None)
        await interaction.response.send_message(
            'Custom birthday message removed. The default message will be used.',
            ephemeral=True,
        )

    @birthday.command(
        name='image-set', description='Set a custom image for birthday announcements'
    )
    @app_commands.describe(image='Image file (PNG, JPG, GIF, WebP — max 2 MB)')
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def image_set(
        self, interaction: discord.Interaction, image: discord.Attachment
    ) -> None:
        """Upload and save a custom birthday announcement image for this server.

        Args:
            interaction: The Discord interaction.
            image: The uploaded image attachment.
        """
        await interaction.response.defer(ephemeral=True)

        if image.content_type not in _ALLOWED_CONTENT_TYPES:
            await interaction.followup.send(
                'Only PNG, JPG, GIF, and WebP images are supported.',
                ephemeral=True,
            )
            return

        if image.size > _MAX_IMAGE_SIZE:
            await interaction.followup.send(
                f'Image must be 2 MB or smaller (received {image.size / 1024 / 1024:.1f} MB).',
                ephemeral=True,
            )
            return

        data = await image.read()
        ext = _CONTENT_TYPE_TO_EXT[image.content_type]

        images_dir = Path(config.birthday_images_dir)
        for old_file in images_dir.glob(f'guild_{interaction.guild_id}_birthday.*'):
            await asyncio.to_thread(old_file.unlink)

        image_path = images_dir / f'guild_{interaction.guild_id}_birthday.{ext}'
        await asyncio.to_thread(image_path.write_bytes, data)

        await upsert_guild_settings(
            interaction.guild_id, birthday_image_path=str(image_path)
        )
        await interaction.followup.send(
            'Birthday announcement image has been set.',
            ephemeral=True,
        )

    @birthday.command(
        name='image-remove', description='Remove the custom birthday announcement image'
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def image_remove(self, interaction: discord.Interaction) -> None:
        """Delete the stored birthday image and clear the setting for this server.

        Args:
            interaction: The Discord interaction.
        """
        settings = await get_guild_settings(interaction.guild_id)
        if settings and settings.birthday_image_path:
            path = Path(settings.birthday_image_path)
            if path.exists():
                await asyncio.to_thread(path.unlink)

        await upsert_guild_settings(interaction.guild_id, birthday_image_path=None)
        await interaction.response.send_message(
            'Birthday announcement image has been removed.',
            ephemeral=True,
        )

    @birthday.command(name='preview', description='Preview the birthday announcement')
    @app_commands.describe(
        user='Member to use as the birthday person (defaults to yourself)'
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def preview(
        self,
        interaction: discord.Interaction,
        user: discord.Member | None = None,
    ) -> None:
        """Send a test birthday announcement to the current channel.

        Args:
            interaction: The Discord interaction.
            user: The member to use as the birthday person; defaults to the caller.
        """
        await interaction.response.defer()

        target = user or interaction.user
        settings = await get_guild_settings(interaction.guild_id)
        bday = await get_guild_member_birthday(interaction.guild_id, target.id)
        birth_year = bday.birth_year if bday else None
        today = datetime.now(tz=UTC)

        template = settings.birthday_message if settings else None
        image_path_str = settings.birthday_image_path if settings else None

        message = _format_message(template, target, birth_year, today.year)
        embed = discord.Embed(description=message, colour=discord.Colour.gold())
        embed.set_footer(text='Preview — this is not a real announcement')

        file: discord.File | None = None
        if image_path_str:
            image_path = Path(image_path_str)
            if image_path.exists():
                file = discord.File(image_path, filename=f'birthday{image_path.suffix}')
                embed.set_image(url=f'attachment://birthday{image_path.suffix}')

        if file:
            await interaction.followup.send(embed=embed, file=file)
        else:
            await interaction.followup.send(embed=embed)

    @birthday.command(
        name='check',
        description="Announce today's birthdays and assign the birthday role now",
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def check(self, interaction: discord.Interaction) -> None:
        """Process today's birthdays on this server without waiting for 9am.

        Args:
            interaction: The Discord interaction.
        """
        await interaction.response.defer(ephemeral=True)

        async with self._lock:
            settings = await get_guild_settings(interaction.guild_id)
            if not settings or not settings.birthday_channel_id:
                await interaction.followup.send(
                    'No birthday channel is set. Use /birthday channel-set first.',
                    ephemeral=True,
                )
                return

            events, without_timezone = await self._get_guild_birthdays_today(
                interaction.guild, settings, _utc_now()
            )
            results = [
                (event.user_id, await self._deliver_birthday(event)) for event in events
            ]

        results.extend((user_id, [_NO_TIMEZONE_NOTE]) for user_id in without_timezone)
        await interaction.followup.send(
            _format_check_report(interaction.guild, results), ephemeral=True
        )

    @birthday.command(
        name='force', description='Set a birthday for another member (admin)'
    )
    @app_commands.describe(
        user='The member whose birthday to set',
        day='Day of birth (1–31)',
        month='Month of birth (1–12)',
        year='Year of birth (optional)',
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def force_birthday(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        day: app_commands.Range[int, 1, 31],
        month: app_commands.Range[int, 1, 12],
        year: int | None = None,
    ) -> None:
        """Force-set another member's birthday on this server.

        Args:
            interaction: The Discord interaction.
            user: The target member.
            day: Day of birth.
            month: Month of birth.
            year: Optional birth year.
        """
        if not _validate_date(day, month, year):
            await interaction.response.send_message(
                'That date is not valid.',
                ephemeral=True,
            )
            return

        if year is not None and not (1900 <= year <= datetime.now(tz=UTC).year):
            await interaction.response.send_message(
                'Year must be between 1900 and the current year.',
                ephemeral=True,
            )
            return

        await set_guild_member_birthday(
            guild_id=interaction.guild_id,
            user_id=user.id,
            day=day,
            month=month,
            year=year,
        )

        month_name = calendar.month_name[month]
        date_str = f'{day} {month_name}'
        if year:
            date_str += f' {year}'

        await interaction.response.send_message(
            f'Birthday for **{user.display_name}** has been set to **{date_str}**.',
            ephemeral=True,
        )

    @birthday.command(
        name='purge', description="Remove a member's birthday from this server (admin)"
    )
    @app_commands.describe(user='The member whose birthday to remove')
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def purge_birthday(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
    ) -> None:
        """Remove another member's birthday record from this server.

        Args:
            interaction: The Discord interaction.
            user: The target member.
        """
        deleted = await remove_guild_member_birthday(interaction.guild_id, user.id)
        if not deleted:
            await interaction.response.send_message(
                f'**{user.display_name}** does not have a birthday set on this server.',
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            f'Birthday for **{user.display_name}** has been removed.',
            ephemeral=True,
        )
