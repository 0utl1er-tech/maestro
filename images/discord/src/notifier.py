"""Discord notifier: subscribes to Redis events and posts to Discord."""

from __future__ import annotations

import logging
import os
from typing import Any

import discord

from shared.models import EventMessage, EventType

logger = logging.getLogger(__name__)

# Channel name mapping by event type prefix
CHANNEL_MAP: dict[str, str] = {
    "task_": "ai-dev-general",
    "worker_": "ai-dev-general",
    "review_": "ai-dev-reviewer",
    "system_": "ai-dev-alerts",
}

# Worker-specific channels
WORKER_CHANNELS: dict[str, str] = {
    "manager": "ai-dev-manager",
    "coder-1": "ai-dev-coder-1",
    "coder-2": "ai-dev-coder-2",
    "reviewer": "ai-dev-reviewer",
    "docs": "ai-dev-general",
}

EVENT_ICONS: dict[EventType, str] = {
    EventType.TASK_CREATED: "\U0001f680",
    EventType.TASK_ASSIGNED: "\U0001f4cb",
    EventType.TASK_STARTED: "\u2699\ufe0f",
    EventType.TASK_COMPLETED: "\u2705",
    EventType.TASK_FAILED: "\u274c",
    EventType.TASK_CANCELLED: "\U0001f6ab",
    EventType.WORKER_ONLINE: "\U0001f7e2",
    EventType.WORKER_OFFLINE: "\U0001f534",
    EventType.REVIEW_RESULT: "\U0001f50d",
    EventType.SYSTEM_ERROR: "\U0001f6a8",
    EventType.SYSTEM_PAUSED: "\u23f8\ufe0f",
    EventType.SYSTEM_RESUMED: "\u25b6\ufe0f",
}


class DiscordNotifier:
    """Formats and posts events to Discord channels."""

    def __init__(self, bot: discord.Client, guild_id: int) -> None:
        self.bot = bot
        self.guild_id = guild_id
        self._channel_cache: dict[str, discord.TextChannel] = {}

    async def post_event(self, event: EventMessage) -> None:
        """Format and post an event to the appropriate Discord channel."""
        embed = self._build_embed(event)

        # Post to worker-specific channel
        if event.worker_id and event.worker_id in WORKER_CHANNELS:
            channel = await self._get_channel(WORKER_CHANNELS[event.worker_id])
            if channel:
                await channel.send(embed=embed)

        # Post to general/alert channel based on event type
        general_channel_name = self._get_channel_for_event(event.event_type)
        if general_channel_name:
            channel = await self._get_channel(general_channel_name)
            if channel:
                # Avoid double-posting if worker channel == general channel
                worker_ch = WORKER_CHANNELS.get(event.worker_id or "")
                if worker_ch != general_channel_name:
                    await channel.send(embed=embed)

    def _build_embed(self, event: EventMessage) -> discord.Embed:
        icon = EVENT_ICONS.get(event.event_type, "\u2139\ufe0f")
        title = f"{icon} [{event.worker_id or 'system'}] {event.event_type.value}"

        color_map = {
            EventType.TASK_COMPLETED: discord.Color.green(),
            EventType.TASK_FAILED: discord.Color.red(),
            EventType.SYSTEM_ERROR: discord.Color.red(),
            EventType.REVIEW_RESULT: discord.Color.blue(),
            EventType.WORKER_ONLINE: discord.Color.green(),
            EventType.WORKER_OFFLINE: discord.Color.greyple(),
        }
        color = color_map.get(event.event_type, discord.Color.blurple())

        embed = discord.Embed(
            title=title,
            description=event.message,
            color=color,
            timestamp=discord.utils.utcnow(),
        )

        if event.task_id:
            embed.add_field(name="Task ID", value=event.task_id, inline=True)
        if event.worker_id:
            embed.add_field(name="Worker", value=event.worker_id, inline=True)
        if event.details:
            # Truncate long details for Discord embed limits
            details = event.details[:1000]
            if len(event.details) > 1000:
                details += "\n... (truncated)"
            embed.add_field(name="Details", value=f"```\n{details}\n```", inline=False)

        return embed

    def _get_channel_for_event(self, event_type: EventType) -> str | None:
        for prefix, channel in CHANNEL_MAP.items():
            if event_type.value.startswith(prefix):
                return channel
        return "ai-dev-general"

    async def _get_channel(self, name: str) -> discord.TextChannel | None:
        if name in self._channel_cache:
            return self._channel_cache[name]

        guild = self.bot.get_guild(self.guild_id)
        if guild is None:
            logger.warning("Guild %d not found", self.guild_id)
            return None

        for channel in guild.text_channels:
            if channel.name == name:
                self._channel_cache[name] = channel
                return channel

        logger.warning("Channel #%s not found in guild %d", name, self.guild_id)
        return None

    async def ensure_channels(self) -> None:
        """Create required channels if they don't exist."""
        guild = self.bot.get_guild(self.guild_id)
        if guild is None:
            return

        existing = {ch.name for ch in guild.text_channels}
        required = set(CHANNEL_MAP.values()) | set(WORKER_CHANNELS.values())

        for name in required:
            if name not in existing:
                try:
                    channel = await guild.create_text_channel(name)
                    logger.info("Created channel #%s", name)
                    self._channel_cache[name] = channel
                except discord.Forbidden:
                    logger.warning("No permission to create channel #%s", name)
