from __future__ import annotations

import asyncio
import logging
from typing import Any

from database.music_repository import MusicRepositoryProtocol
from music.autoplay import AutoplayEngine
from music.models import GuildPlayerState, PlayerStatus
from music.player import (
    AudioSourceFactory,
    GuildPlayer,
    NoticeCallback,
    StateChangeCallback,
    build_default_ffmpeg_audio_source,
)
from music.sources.base import AudioSourceAdapter

logger = logging.getLogger(__name__)


class GuildPlayerManager:
    """Manages one independent GuildPlayer per Discord guild with startup restore & shutdown."""

    def __init__(
        self,
        *,
        provider: AudioSourceAdapter,
        repository: MusicRepositoryProtocol,
        audio_factory: AudioSourceFactory | None = None,
        ffmpeg_executable: str = "ffmpeg",
        default_volume: int = 70,
        max_queue_size: int = 200,
        max_history_size: int = 50,
        autoplay_batch_size: int = 3,
        on_state_change: StateChangeCallback | None = None,
        on_notice: NoticeCallback | None = None,
    ) -> None:
        self._provider = provider
        self._repo = repository
        self._audio_factory = audio_factory or build_default_ffmpeg_audio_source(ffmpeg_executable)
        self._default_volume = default_volume
        self._max_queue_size = max_queue_size
        self._max_history_size = max_history_size
        self._autoplay_batch_size = autoplay_batch_size
        self._on_state_change = on_state_change
        self._on_notice = on_notice
        self._players: dict[int, GuildPlayer] = {}
        self._lock = asyncio.Lock()

    def set_callbacks(
        self,
        *,
        on_state_change: StateChangeCallback | None = None,
        on_notice: NoticeCallback | None = None,
    ) -> None:
        self._on_state_change = on_state_change
        self._on_notice = on_notice

    def _build_player(
        self, guild_id: int, initial_state: GuildPlayerState | None = None
    ) -> GuildPlayer:
        autoplay = AutoplayEngine(self._provider, batch_size=self._autoplay_batch_size)
        return GuildPlayer(
            guild_id=guild_id,
            provider=self._provider,
            repository=self._repo,
            autoplay_engine=autoplay,
            initial_state=initial_state,
            audio_factory=self._audio_factory,
            on_state_change=self._on_state_change,
            on_notice=self._on_notice,
            default_volume=self._default_volume,
            max_queue_size=self._max_queue_size,
            max_history_size=self._max_history_size,
        )

    async def restore_from_database(self) -> int:
        """Restores persisted guild queues and settings on startup without auto-joining voice."""
        async with self._lock:
            saved_states = await self._repo.load_all_guild_states(
                default_volume=self._default_volume
            )
            for saved in saved_states:
                saved.status = PlayerStatus.IDLE
                saved.is_paused = False
                self._players[saved.guild_id] = self._build_player(
                    saved.guild_id, initial_state=saved
                )
            logger.info("Restored %d guild player state(s) from database.", len(saved_states))
            return len(saved_states)

    def get_existing(self, guild_id: int) -> GuildPlayer | None:
        return self._players.get(guild_id)

    async def get_or_create(self, guild_id: int) -> GuildPlayer:
        existing = self._players.get(guild_id)
        if existing is not None:
            return existing

        async with self._lock:
            existing = self._players.get(guild_id)
            if existing is not None:
                return existing
            saved = await self._repo.load_guild_state(guild_id, default_volume=self._default_volume)
            player = self._build_player(guild_id, initial_state=saved)
            self._players[guild_id] = player
            return player

    def get_ai_snapshot(self, guild_id: int | None) -> dict[str, Any] | None:
        """Returns read-only sanitized music snapshot strictly scoped to `guild_id`."""
        if guild_id is None:
            return None
        player = self._players.get(guild_id)
        if player is None:
            return GuildPlayerState(guild_id=guild_id, volume=self._default_volume).to_ai_snapshot()
        return player.state.to_ai_snapshot()

    async def shutdown_all(self) -> None:
        async with self._lock:
            players = list(self._players.values())
        if players:
            await asyncio.gather(*(p.shutdown() for p in players), return_exceptions=True)
        await self._provider.close()
        logger.info("Shut down %d guild player(s) cleanly.", len(players))
