"""Tests for StatsCog commands; counting itself is covered by test_stats_tracker."""

from unittest.mock import AsyncMock, MagicMock, patch

import discord

from sources.lib.cogs.stats import StatsCog, _ResetConfirmView


def _interaction(guild_id: int = 1) -> MagicMock:
    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild_id = guild_id
    interaction.guild = MagicMock(spec=discord.Guild)
    interaction.guild.id = guild_id
    interaction.response = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    return interaction


async def test_import_rejects_invalid_date() -> None:
    cog = StatsCog(MagicMock())
    interaction = _interaction()

    with patch('sources.lib.cogs.stats.upsert_import_job', new=AsyncMock()) as upsert:
        await cog.import_history.callback(cog, interaction, since='2024-13-01')

    upsert.assert_not_awaited()
    assert 'Invalid date' in interaction.response.send_message.call_args.args[0]


async def test_import_records_job_and_starts_import() -> None:
    cog = StatsCog(MagicMock())
    interaction = _interaction()
    cog.tracker.request_import = AsyncMock(return_value=True)

    with patch('sources.lib.cogs.stats.upsert_import_job', new=AsyncMock()) as upsert:
        await cog.import_history.callback(cog, interaction, since='2024-01-02')

    since = upsert.await_args.args[1]
    assert (since.year, since.month, since.day) == (2024, 1, 2)
    cog.tracker.request_import.assert_awaited_once_with(interaction.guild, since)


async def test_import_does_not_restart_running_import() -> None:
    cog = StatsCog(MagicMock())
    interaction = _interaction()
    cog.tracker.is_importing = MagicMock(return_value=True)
    cog.tracker.request_import = AsyncMock()

    with patch('sources.lib.cogs.stats.upsert_import_job', new=AsyncMock()) as upsert:
        await cog.import_history.callback(cog, interaction, since=None)

    upsert.assert_not_awaited()
    cog.tracker.request_import.assert_not_awaited()


async def test_reset_asks_for_confirmation_without_resetting() -> None:
    cog = StatsCog(MagicMock())
    interaction = _interaction()
    cog.tracker.reset = AsyncMock()

    await cog.reset.callback(cog, interaction)

    cog.tracker.reset.assert_not_awaited()
    kwargs = interaction.response.send_message.call_args.kwargs
    assert isinstance(kwargs['view'], _ResetConfirmView)
    assert kwargs['ephemeral'] is True


async def test_reset_confirm_resets_guild() -> None:
    tracker = MagicMock()
    tracker.reset = AsyncMock()
    view = _ResetConfirmView(tracker)
    interaction = _interaction()

    await view.confirm.callback(interaction)

    tracker.reset.assert_awaited_once_with(interaction.guild)
    interaction.edit_original_response.assert_awaited_once()


async def test_user_stats_shows_count_and_rank_for_member() -> None:
    cog = StatsCog(MagicMock())
    interaction = _interaction()
    member = MagicMock(spec=discord.Member)
    member.id = 42
    member.display_name = 'Alice'

    with patch(
        'sources.lib.cogs.stats.get_user_stats', new=AsyncMock(return_value=(1234, 3))
    ) as get_stats:
        await cog.user_stats.callback(cog, interaction, member)

    get_stats.assert_awaited_once_with(1, 42)
    embed = interaction.response.send_message.call_args.kwargs['embed']
    fields = {f.name: f.value for f in embed.fields}
    assert fields == {'Messages': '1,234', 'Rank': '#3'}
    assert interaction.response.send_message.call_args.kwargs['ephemeral'] is False


async def test_user_stats_defaults_to_invoking_user() -> None:
    cog = StatsCog(MagicMock())
    interaction = _interaction()
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.id = 7
    interaction.user.display_name = 'Bob'

    with patch(
        'sources.lib.cogs.stats.get_user_stats', new=AsyncMock(return_value=(5, 1))
    ) as get_stats:
        await cog.user_stats.callback(cog, interaction, None)

    get_stats.assert_awaited_once_with(1, 7)
    assert interaction.response.send_message.call_args.kwargs['ephemeral'] is True


async def test_user_stats_reports_missing_statistics() -> None:
    cog = StatsCog(MagicMock())
    interaction = _interaction()
    member = MagicMock(spec=discord.Member)
    member.id = 42
    member.display_name = 'Alice'

    with patch(
        'sources.lib.cogs.stats.get_user_stats', new=AsyncMock(return_value=None)
    ):
        await cog.user_stats.callback(cog, interaction, member)

    kwargs = interaction.response.send_message.call_args.kwargs
    assert kwargs['ephemeral'] is True
    assert 'Alice' in interaction.response.send_message.call_args.args[0]
