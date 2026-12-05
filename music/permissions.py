from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import discord

logger = logging.getLogger(__name__)


class MusicAction(StrEnum):
    VIEW_QUEUE = "view_queue"
    PLAY_OR_JOIN = "play_or_join"
    CONTROL_PLAYBACK = "control_playback"
    CONFIGURE_SETTINGS = "configure_settings"
    STOP_OR_LEAVE = "stop_or_leave"


@dataclass(frozen=True)
class PermissionDecision:
    allowed: bool
    reason: str | None = None
    voice_channel: Any | None = None


class MusicPermissionError(Exception):
    """User-facing authorization error for music slash commands and panel buttons."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.user_message = message


class MusicPermissionPolicy:
    """Server-member music authorization policy — completely separate from AI OwnerGuard.

    Rules:
    - Rejects DMs gracefully.
    - `VIEW_QUEUE` (`/queue`, `/nowplaying`, Queue button): any member in the guild.
    - `PLAY_OR_JOIN` (`/join`, `/play`): member must be in a voice channel; if Yuka is
      already connected to a voice channel in that guild, it must be the SAME channel;
      validates bot `Connect` & `Speak` (or Stage permissions).
    - `CONTROL_PLAYBACK` (`/pause`, `/resume`, `/skip`, Pause/Skip buttons): member must
      be connected to Yuka's active voice channel.
    - `CONFIGURE_SETTINGS` (`/autoplay`, `/volume`, Autoplay button): member must be in
      Yuka's active voice channel (or in any voice channel in the guild if Yuka is idle).
    - `STOP_OR_LEAVE` (`/stop`, `/leave`, Stop button): member must be in Yuka's active
      voice channel, with optional Administrator override.
    """

    def evaluate(
        self,
        *,
        guild: Any | None,
        member: Any | None,
        action: MusicAction,
        bot_voice_channel_id: int | None,
        allow_admin_override: bool = True,
    ) -> PermissionDecision:
        if guild is None or member is None:
            return PermissionDecision(
                allowed=False,
                reason="Perintah musik hanya bisa dipakai di dalam server Discord, bukan lewat DM.",
            )

        if getattr(member, "bot", False):
            return PermissionDecision(
                allowed=False,
                reason="Akun bot tidak bisa mengontrol pemutar musik.",
            )

        # Ensure the caller belongs to the target guild when guild_id attribute is present
        member_guild = getattr(member, "guild", None)
        if member_guild is not None and getattr(member_guild, "id", None) != getattr(
            guild, "id", None
        ):
            return PermissionDecision(
                allowed=False,
                reason="Kamu tidak berada di server ini.",
            )

        if action == MusicAction.VIEW_QUEUE:
            return PermissionDecision(allowed=True)

        voice_state = getattr(member, "voice", None)
        user_channel = getattr(voice_state, "channel", None) if voice_state is not None else None
        user_channel_id = getattr(user_channel, "id", None)

        guild_perms = getattr(member, "guild_permissions", None)
        is_admin = bool(allow_admin_override and getattr(guild_perms, "administrator", False))

        if action == MusicAction.STOP_OR_LEAVE and is_admin:
            return PermissionDecision(allowed=True, voice_channel=user_channel)

        if action == MusicAction.PLAY_OR_JOIN:
            if user_channel is None or user_channel_id is None:
                return PermissionDecision(
                    allowed=False,
                    reason="Kamu harus masuk ke voice channel terlebih dahulu sebelum memutar musik!",
                )
            if bot_voice_channel_id is not None and user_channel_id != bot_voice_channel_id:
                return PermissionDecision(
                    allowed=False,
                    reason="Kamu harus berada di voice channel yang sama dengan Yuka untuk mengontrol musik!",
                )
            perm_issue = self._check_bot_channel_permissions(guild=guild, channel=user_channel)
            if perm_issue is not None:
                return PermissionDecision(allowed=False, reason=perm_issue)
            return PermissionDecision(allowed=True, voice_channel=user_channel)

        if action == MusicAction.CONFIGURE_SETTINGS:
            if user_channel is None or user_channel_id is None:
                return PermissionDecision(
                    allowed=False,
                    reason="Kamu harus berada di voice channel untuk mengubah pengaturan musik.",
                )
            if bot_voice_channel_id is not None and user_channel_id != bot_voice_channel_id:
                return PermissionDecision(
                    allowed=False,
                    reason="Kamu harus berada di voice channel yang sama dengan Yuka!",
                )
            return PermissionDecision(allowed=True, voice_channel=user_channel)

        # CONTROL_PLAYBACK and non-admin STOP_OR_LEAVE
        if bot_voice_channel_id is None:
            if action == MusicAction.STOP_OR_LEAVE and user_channel is not None:
                return PermissionDecision(allowed=True, voice_channel=user_channel)
            return PermissionDecision(
                allowed=False,
                reason="Yuka sedang tidak berada di voice channel aktif saat ini.",
            )

        if user_channel is None or user_channel_id != bot_voice_channel_id:
            return PermissionDecision(
                allowed=False,
                reason="Kamu harus berada di voice channel yang sama dengan Yuka untuk mengontrol musik!",
            )

        return PermissionDecision(allowed=True, voice_channel=user_channel)

    def require(
        self,
        *,
        guild: Any | None,
        member: Any | None,
        action: MusicAction,
        bot_voice_channel_id: int | None,
    ) -> Any | None:
        decision = self.evaluate(
            guild=guild,
            member=member,
            action=action,
            bot_voice_channel_id=bot_voice_channel_id,
        )
        if not decision.allowed:
            logger.info(
                "Music permission denied | guild_id=%s user_id=%s action=%s bot_vc=%s",
                getattr(guild, "id", None),
                getattr(member, "id", None),
                action.value,
                bot_voice_channel_id,
            )
            raise MusicPermissionError(
                decision.reason or "Kamu tidak memiliki izin untuk aksi musik ini."
            )
        return decision.voice_channel

    def require_interaction(
        self,
        interaction: discord.Interaction,
        *,
        action: MusicAction,
        bot_voice_channel_id: int | None,
    ) -> Any | None:
        member = interaction.user if isinstance(interaction.user, discord.Member) else None
        if member is None and interaction.guild is not None:
            # Fallback if discord.Member wasn't hydrated on partial interaction
            member = interaction.guild.get_member(interaction.user.id)
        return self.require(
            guild=interaction.guild,
            member=member,
            action=action,
            bot_voice_channel_id=bot_voice_channel_id,
        )

    @staticmethod
    def _check_bot_channel_permissions(guild: Any, channel: Any) -> str | None:
        bot_member = getattr(guild, "me", None)
        perms_for = getattr(channel, "permissions_for", None)
        if bot_member is None or not callable(perms_for):
            return None

        perms = perms_for(bot_member)
        if not getattr(perms, "view_channel", True) or not getattr(perms, "connect", True):
            return "Yuka tidak punya izin `Connect` / `View Channel` di voice channel tersebut."

        is_stage = (
            isinstance(channel, discord.StageChannel)
            or getattr(getattr(channel, "type", None), "name", "") == "stage_voice"
        )

        if is_stage:
            can_stage = (
                getattr(perms, "speak", False)
                or getattr(perms, "request_to_speak", False)
                or getattr(perms, "mute_members", False)
            )
            if not can_stage:
                return (
                    "Di Stage Channel ini, Yuka butuh izin `Speak`, `Request to Speak`, "
                    "atau Stage Moderator untuk memutar audio."
                )
            return None

        if not getattr(perms, "speak", True):
            return "Yuka tidak punya izin `Speak` di voice channel tersebut."

        return None
