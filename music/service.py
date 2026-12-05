from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from music.manager import GuildPlayerManager
from music.models import GuildPlayerState, Track
from music.permissions import MusicAction, MusicPermissionPolicy
from music.queue import GuildMusicQueue
from music.sources.base import AudioSourceAdapter


@dataclass(frozen=True)
class PlayResult:
    track: Track
    started_immediately: bool
    queue_position: int
    state: GuildPlayerState


@dataclass(frozen=True)
class QueuePageResult:
    state: GuildPlayerState
    items: list[tuple[int, Track]]
    page: int
    total_pages: int


class MusicService:
    """Unified music domain service shared by slash commands and player panel buttons."""

    def __init__(
        self,
        *,
        manager: GuildPlayerManager,
        provider: AudioSourceAdapter,
        permissions: MusicPermissionPolicy | None = None,
    ) -> None:
        self._manager = manager
        self._provider = provider
        self._permissions = permissions or MusicPermissionPolicy()

    @property
    def manager(self) -> GuildPlayerManager:
        return self._manager

    @property
    def permissions(self) -> MusicPermissionPolicy:
        return self._permissions

    def _bot_vc_id(self, guild: Any | None) -> int | None:
        if guild is None:
            return None
        player = self._manager.get_existing(int(guild.id))
        if player is not None and player.active_voice_channel_id is not None:
            return player.active_voice_channel_id
        vc = getattr(guild, "voice_client", None)
        if vc is not None and callable(getattr(vc, "is_connected", None)) and vc.is_connected():
            ch = getattr(vc, "channel", None)
            if ch is not None and getattr(ch, "id", None) is not None:
                return int(ch.id)
        return None

    async def join(
        self,
        *,
        guild: Any | None,
        member: Any | None,
        text_channel_id: int | None = None,
    ) -> GuildPlayerState:
        voice_channel = self._permissions.require(
            guild=guild,
            member=member,
            action=MusicAction.PLAY_OR_JOIN,
            bot_voice_channel_id=self._bot_vc_id(guild),
        )
        assert guild is not None and voice_channel is not None
        player = await self._manager.get_or_create(int(guild.id))
        await player.connect_voice(voice_channel, text_channel_id=text_channel_id)
        return player.state

    async def play(
        self,
        *,
        guild: Any | None,
        member: Any | None,
        query: str,
        text_channel_id: int | None = None,
    ) -> PlayResult:
        voice_channel = self._permissions.require(
            guild=guild,
            member=member,
            action=MusicAction.PLAY_OR_JOIN,
            bot_voice_channel_id=self._bot_vc_id(guild),
        )
        assert guild is not None and member is not None and voice_channel is not None
        requester_name = str(
            getattr(member, "display_name", None) or getattr(member, "name", "Member")
        )
        track = await self._provider.resolve_query(
            query,
            requester_id=int(member.id),
            requester_name=requester_name,
        )
        player = await self._manager.get_or_create(int(guild.id))
        started_now, pos = await player.enqueue_and_play(
            track,
            voice_channel=voice_channel,
            text_channel_id=text_channel_id,
        )
        return PlayResult(
            track=track,
            started_immediately=started_now,
            queue_position=pos,
            state=player.state,
        )

    async def pause(self, *, guild: Any | None, member: Any | None) -> GuildPlayerState:
        self._permissions.require(
            guild=guild,
            member=member,
            action=MusicAction.CONTROL_PLAYBACK,
            bot_voice_channel_id=self._bot_vc_id(guild),
        )
        assert guild is not None
        player = await self._manager.get_or_create(int(guild.id))
        return await player.pause()

    async def resume(
        self,
        *,
        guild: Any | None,
        member: Any | None,
        text_channel_id: int | None = None,
    ) -> GuildPlayerState:
        bot_vc_id = self._bot_vc_id(guild)
        action = MusicAction.CONTROL_PLAYBACK if bot_vc_id is not None else MusicAction.PLAY_OR_JOIN
        voice_channel = self._permissions.require(
            guild=guild,
            member=member,
            action=action,
            bot_voice_channel_id=bot_vc_id,
        )
        assert guild is not None
        player = await self._manager.get_or_create(int(guild.id))
        return await player.resume(voice_channel=voice_channel, text_channel_id=text_channel_id)

    async def skip(
        self, *, guild: Any | None, member: Any | None
    ) -> tuple[Track | None, GuildPlayerState]:
        self._permissions.require(
            guild=guild,
            member=member,
            action=MusicAction.CONTROL_PLAYBACK,
            bot_voice_channel_id=self._bot_vc_id(guild),
        )
        assert guild is not None
        player = await self._manager.get_or_create(int(guild.id))
        skipped = await player.skip()
        return skipped, player.state

    async def stop(self, *, guild: Any | None, member: Any | None) -> GuildPlayerState:
        self._permissions.require(
            guild=guild,
            member=member,
            action=MusicAction.STOP_OR_LEAVE,
            bot_voice_channel_id=self._bot_vc_id(guild),
        )
        assert guild is not None
        player = await self._manager.get_or_create(int(guild.id))
        return await player.stop()

    async def leave(self, *, guild: Any | None, member: Any | None) -> GuildPlayerState:
        self._permissions.require(
            guild=guild,
            member=member,
            action=MusicAction.STOP_OR_LEAVE,
            bot_voice_channel_id=self._bot_vc_id(guild),
        )
        assert guild is not None
        player = await self._manager.get_or_create(int(guild.id))
        return await player.leave()

    async def set_volume(
        self, *, guild: Any | None, member: Any | None, volume: int
    ) -> GuildPlayerState:
        self._permissions.require(
            guild=guild,
            member=member,
            action=MusicAction.CONFIGURE_SETTINGS,
            bot_voice_channel_id=self._bot_vc_id(guild),
        )
        assert guild is not None
        player = await self._manager.get_or_create(int(guild.id))
        return await player.set_volume(volume)

    async def toggle_autoplay(
        self,
        *,
        guild: Any | None,
        member: Any | None,
        enabled: bool | None = None,
    ) -> tuple[bool, GuildPlayerState]:
        self._permissions.require(
            guild=guild,
            member=member,
            action=MusicAction.CONFIGURE_SETTINGS,
            bot_voice_channel_id=self._bot_vc_id(guild),
        )
        assert guild is not None
        player = await self._manager.get_or_create(int(guild.id))
        new_val = await player.set_autoplay(enabled)
        return new_val, player.state

    async def get_now_playing(self, *, guild: Any | None, member: Any | None) -> GuildPlayerState:
        self._permissions.require(
            guild=guild,
            member=member,
            action=MusicAction.VIEW_QUEUE,
            bot_voice_channel_id=self._bot_vc_id(guild),
        )
        assert guild is not None
        player = await self._manager.get_or_create(int(guild.id))
        return player.state

    async def get_queue_page(
        self,
        *,
        guild: Any | None,
        member: Any | None,
        page: int = 1,
        per_page: int = 10,
    ) -> QueuePageResult:
        self._permissions.require(
            guild=guild,
            member=member,
            action=MusicAction.VIEW_QUEUE,
            bot_voice_channel_id=self._bot_vc_id(guild),
        )
        assert guild is not None
        player = await self._manager.get_or_create(int(guild.id))
        state = player.state
        helper = GuildMusicQueue(initial_queue=state.queue)
        items, clamped_page, total_pages = helper.get_page(page, per_page=per_page)
        return QueuePageResult(
            state=state,
            items=items,
            page=clamped_page,
            total_pages=total_pages,
        )

    def get_ai_music_snapshot(self, guild_id: int | None) -> dict[str, Any] | None:
        return self._manager.get_ai_snapshot(guild_id)
