from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TypeVar

import discord
from discord import app_commands

logger = logging.getLogger(__name__)

T = TypeVar("T")

OWNER_ONLY_NOTICE = "Maaf ya, fitur obrolan & memori Yuka-chan khusus untuk owner saja! 💫"


class OwnerAccessDeniedError(app_commands.CheckFailure):
    """Raised when a non-owner attempts to invoke an owner-only AI or memory command."""


class OwnerGuard:
    """Centralized code-level authorization guard for Yuka's AI chat and owner memory.

    Never mix this guard with music player controls (which use `music.permissions`).
    """

    def __init__(self, owner_id: int) -> None:
        if owner_id < 0:
            raise ValueError("owner_id must be a non-negative integer.")
        self._owner_id = owner_id

    @property
    def owner_id(self) -> int:
        return self._owner_id

    def is_owner_id(self, user_id: int | None) -> bool:
        return self._owner_id > 0 and user_id == self._owner_id

    def is_owner_user(self, user: discord.abc.User | None) -> bool:
        if user is None or getattr(user, "bot", False):
            return False
        return self.is_owner_id(user.id)

    def is_owner_message(self, message: discord.Message) -> bool:
        if message.author.bot:
            return False
        return self.is_owner_id(message.author.id)

    def ensure_interaction(self, interaction: discord.Interaction) -> bool:
        allowed = self.is_owner_user(interaction.user)
        if not allowed:
            logger.info(
                "Blocked non-owner AI/memory interaction | user_id=%s guild_id=%s",
                getattr(interaction.user, "id", None),
                getattr(interaction.guild, "id", None),
            )
        return allowed


def owner_only_command(
    guard_getter: Callable[[discord.Interaction], OwnerGuard],
) -> Callable[[T], T]:
    """Slash-command check decorator enforcing strict owner-only access before handler runs."""

    async def predicate(interaction: discord.Interaction) -> bool:
        guard = guard_getter(interaction)
        if not guard.ensure_interaction(interaction):
            raise OwnerAccessDeniedError(OWNER_ONLY_NOTICE)
        return True

    return app_commands.check(predicate)


class OwnerOnlyView(discord.ui.View):
    """Base Discord UI View that rejects all component interactions from non-owners."""

    def __init__(self, guard: OwnerGuard, *, timeout: float | None = 180.0) -> None:
        super().__init__(timeout=timeout)
        self._guard = guard

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self._guard.ensure_interaction(interaction):
            return True
        if not interaction.response.is_done():
            await interaction.response.send_message(OWNER_ONLY_NOTICE, ephemeral=True)
        return False


class OwnerOnlyModal(discord.ui.Modal):
    """Base Discord UI Modal enforcing owner-only submission."""

    def __init__(self, guard: OwnerGuard, *, title: str, timeout: float | None = 300.0) -> None:
        super().__init__(title=title, timeout=timeout)
        self._guard = guard

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self._guard.ensure_interaction(interaction):
            return True
        if not interaction.response.is_done():
            await interaction.response.send_message(OWNER_ONLY_NOTICE, ephemeral=True)
        return False
