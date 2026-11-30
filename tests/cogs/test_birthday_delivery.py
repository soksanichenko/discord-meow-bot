"""Tests for birthday announcements and birthday role handling."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands

from sources.lib.cogs import birthdays
from sources.lib.cogs.birthdays import BirthdaysCog

_GUILD_ID = 1
_CHANNEL_ID = 100
_ROLE_ID = 200


class World:
    """One guild with its settings, members and birthday records, DB calls faked."""

    def __init__(self) -> None:
        self.now = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
        self.settings = SimpleNamespace(
            birthday_channel_id=_CHANNEL_ID,
            birthday_role_id=_ROLE_ID,
            timezone=None,
            birthday_message=None,
            birthday_image_path=None,
        )
        self.records: dict[int, SimpleNamespace] = {}
        self.timezones: dict[int, str] = {}
        self.members: dict[int, MagicMock] = {}

        self.role = MagicMock(spec=discord.Role)
        self.role.members = []
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.send = AsyncMock()

        self.guild = MagicMock(spec=discord.Guild)
        self.guild.id = _GUILD_ID
        self.guild.get_member.side_effect = self.members.get
        self.guild.get_channel.side_effect = {_CHANNEL_ID: self.channel}.get
        self.guild.get_role.side_effect = {_ROLE_ID: self.role}.get

        bot = MagicMock(spec=commands.Bot)
        bot.guilds = [self.guild]
        bot.get_guild.return_value = self.guild
        self.cog = BirthdaysCog(bot)
        self.mark = AsyncMock(side_effect=self._mark)

    def add(
        self,
        user_id: int,
        day: int = 30,
        month: int = 11,
        timezone: str | None = None,
        announced: int | None = None,
        has_role: bool = False,
    ) -> MagicMock:
        """Register a guild member with a birthday record."""
        member = MagicMock(spec=discord.Member)
        member.id = user_id
        member.name = f'user{user_id}'
        member.display_name = f'User {user_id}'
        member.mention = f'<@{user_id}>'
        member.roles = [self.role] if has_role else []
        member.add_roles = AsyncMock()
        member.remove_roles = AsyncMock()
        if has_role:
            self.role.members.append(member)
        self.members[user_id] = member
        self.records[user_id] = SimpleNamespace(
            user_id=user_id,
            birthday_day=day,
            birthday_month=month,
            birth_year=None,
            last_announced_year=announced,
        )
        if timezone:
            self.timezones[user_id] = timezone
        return member

    def _mark(self, guild_id: int, user_id: int, year: int) -> None:
        self.records[user_id].last_announced_year = year


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    world = World()

    async def get_settings(guild_id: int) -> SimpleNamespace:
        return world.settings

    async def get_birthdays(guild_id: int) -> list[SimpleNamespace]:
        return list(world.records.values())

    async def get_birthday(guild_id: int, user_id: int) -> SimpleNamespace | None:
        return world.records.get(user_id)

    async def get_user(user_id: int) -> SimpleNamespace:
        return SimpleNamespace(timezone=world.timezones.get(user_id))

    monkeypatch.setattr(birthdays, 'get_guild_settings', get_settings)
    monkeypatch.setattr(birthdays, 'get_guild_birthdays', get_birthdays)
    monkeypatch.setattr(birthdays, 'get_guild_member_birthday', get_birthday)
    monkeypatch.setattr(birthdays, 'get_user', get_user)
    monkeypatch.setattr(birthdays, 'mark_birthday_announced', world.mark)
    monkeypatch.setattr(birthdays, '_utc_now', lambda: world.now)
    return world


class TestRoleRemoval:
    async def test_role_kept_while_birthday_is_local_today(self, world: World) -> None:
        member = world.add(1, timezone='Europe/Kyiv', has_role=True)
        world.now = datetime(2026, 11, 29, 22, 30, tzinfo=UTC)

        await world.cog._remove_expired_birthday_roles()

        member.remove_roles.assert_not_awaited()

    async def test_role_removed_after_local_birthday_ends(self, world: World) -> None:
        member = world.add(1, timezone='Europe/Kyiv', has_role=True)
        world.now = datetime(2026, 11, 30, 22, 30, tzinfo=UTC)

        await world.cog._remove_expired_birthday_roles()

        member.remove_roles.assert_awaited_once()

    async def test_role_removal_without_timezone_uses_utc_date(
        self, world: World
    ) -> None:
        member = world.add(1, has_role=True)

        await world.cog._remove_expired_birthday_roles()
        member.remove_roles.assert_not_awaited()

        world.now = datetime(2026, 12, 1, 0, 30, tzinfo=UTC)
        await world.cog._remove_expired_birthday_roles()
        member.remove_roles.assert_awaited_once()


class TestHourlyEvents:
    async def test_hourly_events_only_at_nine_and_unannounced(
        self, world: World
    ) -> None:
        world.add(1, timezone='Europe/Kyiv')

        world.now = datetime(2026, 11, 30, 7, 0, tzinfo=UTC)
        events = await world.cog._get_todays_birthday_events()
        assert [e.user_id for e in events] == [1]

        world.now = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
        assert await world.cog._get_todays_birthday_events() == []

        world.now = datetime(2026, 11, 30, 7, 0, tzinfo=UTC)
        world.records[1].last_announced_year = 2026
        assert await world.cog._get_todays_birthday_events() == []

    async def test_local_year_across_new_year(self, world: World) -> None:
        world.add(1, day=1, month=1, timezone='Pacific/Auckland', announced=2026)
        world.now = datetime(2026, 12, 31, 20, 0, tzinfo=UTC)

        events = await world.cog._get_todays_birthday_events()
        assert [e.user_id for e in events] == [1]

        await world.cog._send_birthday_greetings(events)
        world.mark.assert_awaited_once_with(_GUILD_ID, 1, 2027)


async def test_missing_timezone_reported_only_for_utc_today(world: World) -> None:
    world.add(1)
    world.add(2, day=15)

    events, skipped = await world.cog._get_guild_birthdays_today(
        world.guild, world.settings, world.now
    )

    assert events == []
    assert skipped == [1]
