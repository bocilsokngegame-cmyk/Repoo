from __future__ import annotations

import asyncio
import logging
import re
import time

import discord
from discord.ext import commands

from core.ai_engine import YukaAIEngine
from core.owner_guard import OWNER_ONLY_NOTICE, OwnerGuard
from music.manager import GuildPlayerManager

logger = logging.getLogger(__name__)


def compute_remaining_typing_delay(reply_length: int, elapsed_seconds: float) -> float:
    """Keeps Discord's typing indicator active for a natural human-like cadence."""
    target = min(1.8, max(0.6, reply_length * 0.012))
    return max(0.0, target - elapsed_seconds)


def split_discord_message(text: str, *, limit: int = 1950) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        split_idx = remaining.rfind("\n", 0, limit)
        if split_idx <= 0:
            split_idx = remaining.rfind(" ", 0, limit)
        if split_idx <= 0:
            split_idx = limit
        chunks.append(remaining[:split_idx].strip())
        remaining = remaining[split_idx:].lstrip()
    return [c for c in chunks if c]


class YukaEventsCog(commands.Cog, name="Events"):
    """Handles message-based owner-only AI conversation and voice disconnect recovery."""

    def __init__(
        self,
        bot: commands.Bot,
        *,
        guard: OwnerGuard,
        ai_engine: YukaAIEngine,
        player_manager: GuildPlayerManager,
        ai_chat_channel_ids: frozenset[int] = frozenset(),
    ) -> None:
        self.bot = bot
        self._guard = guard
        self._ai = ai_engine
        self._players = player_manager
        self._chat_channels = ai_chat_channel_ids

    def _is_directed_at_yuka(self, message: discord.Message) -> tuple[bool, bool]:
        """Returns `(directed, is_direct_ping_or_dm)`."""
        if isinstance(message.channel, discord.DMChannel):
            return True, True

        bot_user = self.bot.user
        if bot_user is not None:
            if not message.mention_everyone and bot_user in message.mentions:
                return True, True
            if (
                message.reference is not None
                and isinstance(message.reference.resolved, discord.Message)
                and message.reference.resolved.author.id == bot_user.id
            ):
                return True, False

        if message.channel.id in self._chat_channels:
            return True, False

        return False, False

    def _clean_user_content(self, message: discord.Message) -> str:
        content = message.content or ""
        if self.bot.user is not None:
            pattern = rf"<@!?{self.bot.user.id}>"
            content = re.sub(pattern, "", content)
        return content.strip()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot:
            return

        directed, direct_ping_or_dm = self._is_directed_at_yuka(message)
        if not directed:
            return

        # Strict code-level owner check BEFORE touching AI engine or memory
        if not self._guard.is_owner_message(message):
            if direct_ping_or_dm:
                try:
                    await message.reply(OWNER_ONLY_NOTICE, mention_author=False)
                except discord.HTTPException:
                    pass
            return

        cleaned = self._clean_user_content(message)
        if not cleaned:
            cleaned = "Halo Yuka!"

        guild_id = message.guild.id if message.guild is not None else None
        async with message.channel.typing():
            started = time.monotonic()
            reply_text = await self._ai.generate_reply(
                user_id=message.author.id,
                channel_id=message.channel.id,
                guild_id=guild_id,
                message_text=cleaned,
            )
            delay = compute_remaining_typing_delay(len(reply_text), time.monotonic() - started)
            if delay > 0:
                await asyncio.sleep(delay)

        chunks = split_discord_message(reply_text)
        for idx, chunk in enumerate(chunks):
            try:
                if idx == 0:
                    await message.reply(chunk, mention_author=False)
                else:
                    await message.channel.send(chunk)
            except discord.HTTPException:
                logger.warning("Failed sending AI reply | channel_id=%s", message.channel.id)
                break

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if self.bot.user is None or member.id != self.bot.user.id:
            return

        # Bot was disconnected from a voice channel externally
        if before.channel is not None and after.channel is None:
            player = self._players.get_existing(member.guild.id)
            if player is not None:
                await player.handle_voice_disconnect()
