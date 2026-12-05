from __future__ import annotations

import asyncio
import logging
import shutil
import time
from collections.abc import Awaitable, Callable
from typing import Any

import discord

from database.music_repository import MusicRepositoryProtocol
from music.autoplay import AutoplayEngine
from music.models import GuildPlayerState, PlayerStatus, Track
from music.queue import GuildMusicQueue
from music.sources.base import AudioSourceAdapter, ResolvedStream, SourceError

logger = logging.getLogger(__name__)

StateChangeCallback = Callable[[GuildPlayerState], Awaitable[None]]
NoticeCallback = Callable[[int, int | None, str], Awaitable[None]]
AudioSourceFactory = Callable[[ResolvedStream, float], Any]


def resolve_ffmpeg_executable(preferred: str = "ffmpeg") -> str:
    """Finds system ffmpeg or falls back to pip-bundled imageio-ffmpeg (for rootless Pterodactyl)."""
    found = shutil.which(preferred)
    if found:
        return found
    try:
        import imageio_ffmpeg

        bundled = str(imageio_ffmpeg.get_ffmpeg_exe())
        if bundled:
            return bundled
    except Exception:
        pass
    return preferred


def _ensure_opus_checked() -> bool:
    if discord.opus.is_loaded():
        return True
    try:
        discord.opus._load_default()
    except Exception:
        pass
    return discord.opus.is_loaded()


def build_default_ffmpeg_audio_source(
    ffmpeg_executable: str = "ffmpeg",
) -> AudioSourceFactory:
    def _factory(resolved: ResolvedStream, volume_ratio: float) -> discord.AudioSource:
        exe = resolve_ffmpeg_executable(ffmpeg_executable)
        clamped_vol = max(0.0, min(1.0, volume_ratio))
        before_opts = (
            resolved.before_options
            if (not resolved.is_local_file and resolved.before_options)
            else None
        )

        # Standard path when native libopus is present; rootless Pterodactyl fallback uses FFmpegOpusAudio
        if _ensure_opus_checked():
            pcm = discord.FFmpegPCMAudio(
                resolved.stream_source,
                executable=exe,
                before_options=before_opts,
                options=resolved.options,
            )
            return discord.PCMVolumeTransformer(pcm, volume=clamped_vol)

        opus_opts = f'{resolved.options} -filter:a "volume={clamped_vol:.2f}"'.strip()
        return discord.FFmpegOpusAudio(
            resolved.stream_source,
            executable=exe,
            before_options=before_opts,
            options=opus_opts,
        )

    return _factory


class PlayerOperationError(Exception):
    """User-facing error raised when a playback state transition cannot be performed."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.user_message = message


class GuildPlayer:
    """Isolated async audio player and state machine for a single Discord guild."""

    def __init__(
        self,
        *,
        guild_id: int,
        provider: AudioSourceAdapter,
        repository: MusicRepositoryProtocol,
        autoplay_engine: AutoplayEngine,
        initial_state: GuildPlayerState | None = None,
        audio_factory: AudioSourceFactory | None = None,
        on_state_change: StateChangeCallback | None = None,
        on_notice: NoticeCallback | None = None,
        default_volume: int = 70,
        max_queue_size: int = 200,
        max_history_size: int = 50,
        max_stream_retries: int = 2,
        retry_base_delay: float = 0.35,
    ) -> None:
        self.guild_id = guild_id
        self._provider = provider
        self._repo = repository
        self._autoplay = autoplay_engine
        self._audio_factory = audio_factory or build_default_ffmpeg_audio_source()
        self._on_state_change = on_state_change
        self._on_notice = on_notice
        self._max_history = max_history_size
        self._max_retries = max(0, max_stream_retries)
        self._retry_base_delay = max(0.01, retry_base_delay)

        base = initial_state or GuildPlayerState(guild_id=guild_id, volume=default_volume)
        self._queue = GuildMusicQueue(
            initial_queue=base.queue,
            initial_history=base.history,
            max_queue_size=max_queue_size,
            max_history_size=max_history_size,
        )
        self._state = GuildPlayerState(
            guild_id=guild_id,
            voice_channel_id=base.voice_channel_id,
            text_channel_id=base.text_channel_id,
            current_track=base.current_track,
            queue=self._queue.items,
            history=self._queue.history,
            status=PlayerStatus.IDLE,
            is_paused=False,
            interrupted=base.interrupted,
            autoplay_enabled=base.autoplay_enabled,
            volume=base.volume,
            panel_message_id=base.panel_message_id,
            updated_at=base.updated_at,
        )

        self._voice_client: Any | None = None
        self._current_audio_source: Any | None = None
        self._lock = asyncio.Lock()
        self._playback_generation: int = 0
        self._consecutive_failures: int = 0
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._closed: bool = False

    @property
    def state(self) -> GuildPlayerState:
        self._sync_collections_onto_state()
        return self._state

    @property
    def active_voice_channel_id(self) -> int | None:
        vc = self._voice_client
        if vc is not None and callable(getattr(vc, "is_connected", None)) and vc.is_connected():
            ch = getattr(vc, "channel", None)
            if ch is not None and getattr(ch, "id", None) is not None:
                return int(ch.id)
        return None

    def _sync_collections_onto_state(self) -> None:
        self._state.queue = self._queue.items
        self._state.history = self._queue.history

    def set_panel_message_id(
        self, message_id: int | None, text_channel_id: int | None = None
    ) -> None:
        self._state.panel_message_id = message_id
        if text_channel_id is not None:
            self._state.text_channel_id = text_channel_id

    async def _persist_locked(self, *, mark_interrupted: bool = False) -> None:
        self._sync_collections_onto_state()
        self._state.touch()
        await self._repo.save_guild_state(
            self._state,
            mark_interrupted=mark_interrupted,
            max_history=self._max_history,
        )

    async def _emit_state_change(self) -> None:
        if self._on_state_change is not None and not self._closed:
            try:
                await self._on_state_change(self.state)
            except Exception:
                logger.exception("Failed updating player panel | guild_id=%s", self.guild_id)

    async def _emit_notice(self, message: str) -> None:
        if self._on_notice is not None and not self._closed:
            try:
                await self._on_notice(self.guild_id, self._state.text_channel_id, message)
            except Exception:
                logger.exception("Failed sending music notice | guild_id=%s", self.guild_id)

    async def connect_voice(
        self, voice_channel: Any, *, text_channel_id: int | None = None
    ) -> None:
        async with self._lock:
            await self._ensure_voice_connected_locked(
                voice_channel, text_channel_id=text_channel_id
            )
            await self._persist_locked()

    async def _ensure_voice_connected_locked(
        self, voice_channel: Any, *, text_channel_id: int | None = None
    ) -> Any:
        if text_channel_id is not None:
            self._state.text_channel_id = text_channel_id

        vc = self._voice_client
        target_id = int(voice_channel.id)

        if vc is not None and callable(getattr(vc, "is_connected", None)) and vc.is_connected():
            current_ch = getattr(vc, "channel", None)
            if current_ch is not None and int(current_ch.id) != target_id:
                await vc.move_to(voice_channel)
            self._state.voice_channel_id = target_id
            return vc

        try:
            vc = await voice_channel.connect(self_deaf=True, reconnect=True)
        except discord.ClientException:
            # Handle case where guild already holds a voice_client reference on Discord guild object
            guild_obj = getattr(voice_channel, "guild", None)
            existing_vc = getattr(guild_obj, "voice_client", None)
            if existing_vc is not None:
                vc = existing_vc
                if getattr(getattr(vc, "channel", None), "id", None) != target_id:
                    await vc.move_to(voice_channel)
            else:
                raise

        # If connected to a StageChannel and bot has permission, unsuppress / request to speak
        guild_obj = getattr(voice_channel, "guild", None)
        bot_member = getattr(guild_obj, "me", None)
        if isinstance(voice_channel, discord.StageChannel) and bot_member is not None:
            try:
                perms = voice_channel.permissions_for(bot_member)
                if perms.mute_members:
                    await bot_member.edit(suppress=False)
                elif perms.request_to_speak:
                    await bot_member.request_to_speak()
            except discord.HTTPException:
                logger.warning(
                    "Could not auto-unsuppress in stage channel | guild_id=%s",
                    self.guild_id,
                )

        self._voice_client = vc
        self._state.voice_channel_id = target_id
        logger.info("Voice connected | guild_id=%s channel_id=%s", self.guild_id, target_id)
        return vc

    async def enqueue_and_play(
        self,
        track: Track,
        *,
        voice_channel: Any,
        text_channel_id: int | None = None,
    ) -> tuple[bool, int]:
        """Adds track and starts playback immediately if idle, or queues it otherwise.

        Returns `(started_immediately, queue_position)`.
        """
        notify_state = False
        started_now = False
        position = 0

        async with self._lock:
            await self._ensure_voice_connected_locked(
                voice_channel, text_channel_id=text_channel_id
            )

            # If a previous session left an interrupted track unplayed, push it to front of queue first
            if (
                self._state.status == PlayerStatus.IDLE
                and self._state.interrupted
                and self._state.current_track is not None
            ):
                interrupted_track = self._state.current_track
                self._state.current_track = None
                self._state.interrupted = False
                self._queue.enqueue_front(interrupted_track)

            is_idle = self._state.status == PlayerStatus.IDLE and self._state.current_track is None
            if is_idle and len(self._queue) == 0:
                started_now = await self._start_track_locked(track)
                if not started_now:
                    await self._advance_after_track_locked(previous_track=None)
                notify_state = True
            else:
                position = self._queue.enqueue(track)
                if self._state.status == PlayerStatus.IDLE:
                    next_track = self._queue.pop_next()
                    if next_track is not None:
                        started_now = await self._start_track_locked(next_track)
                        position = 0
                await self._persist_locked()
                notify_state = True

        if notify_state:
            await self._emit_state_change()
        return started_now, position

    async def pause(self) -> GuildPlayerState:
        async with self._lock:
            vc = self._voice_client
            if vc is None or self._state.status != PlayerStatus.PLAYING or not vc.is_playing():
                raise PlayerOperationError("Tidak ada lagu yang sedang diputar saat ini.")

            vc.pause()
            if not vc.is_paused():
                raise PlayerOperationError("Gagal menjeda pemutar audio.")

            if self._state.started_at_monotonic is not None:
                self._state.elapsed_before_pause += max(
                    0.0, time.monotonic() - self._state.started_at_monotonic
                )
                self._state.started_at_monotonic = None

            self._state.status = PlayerStatus.PAUSED
            self._state.is_paused = True
            logger.info("Playback paused | guild_id=%s", self.guild_id)
            await self._persist_locked()

        await self._emit_state_change()
        return self.state

    async def resume(
        self,
        *,
        voice_channel: Any | None = None,
        text_channel_id: int | None = None,
    ) -> GuildPlayerState:
        async with self._lock:
            vc = self._voice_client
            if vc is not None and self._state.status == PlayerStatus.PAUSED and vc.is_paused():
                vc.resume()
                if not vc.is_playing():
                    raise PlayerOperationError("Gagal melanjutkan pemutaran audio.")
                self._state.status = PlayerStatus.PLAYING
                self._state.is_paused = False
                self._state.started_at_monotonic = time.monotonic()
                logger.info("Playback resumed | guild_id=%s", self.guild_id)
                await self._persist_locked()
                need_emit = True
            elif (
                self._state.status == PlayerStatus.IDLE
                and (self._state.current_track is not None or len(self._queue) > 0)
                and voice_channel is not None
            ):
                # Restart recovery resume: resolve fresh stream URL from provider!
                await self._ensure_voice_connected_locked(
                    voice_channel, text_channel_id=text_channel_id
                )
                target = self._state.current_track or self._queue.pop_next()
                self._state.interrupted = False
                if target is None:
                    raise PlayerOperationError("Tidak ada lagu untuk dilanjutkan.")
                ok = await self._start_track_locked(target)
                if not ok:
                    await self._advance_after_track_locked(previous_track=None)
                need_emit = True
            else:
                raise PlayerOperationError("Pemutar sedang tidak dijeda.")

        if need_emit:
            await self._emit_state_change()
        return self.state

    async def skip(self) -> Track | None:
        async with self._lock:
            if self._state.current_track is None and len(self._queue) == 0:
                raise PlayerOperationError("Tidak ada lagu yang bisa dilewati.")

            skipped = self._state.current_track
            # Bump generation BEFORE stopping voice_client so the old after-callback is ignored
            self._playback_generation += 1
            vc = self._voice_client
            if vc is not None and (vc.is_playing() or vc.is_paused()):
                vc.stop()

            logger.info(
                "Track skipped | guild_id=%s skipped=%s",
                self.guild_id,
                skipped.title if skipped else None,
            )
            await self._advance_after_track_locked(previous_track=skipped)

        await self._emit_state_change()
        return skipped

    async def stop(self) -> GuildPlayerState:
        async with self._lock:
            self._playback_generation += 1
            self._queue.clear()
            if self._state.current_track is not None:
                self._queue.record_history(self._state.current_track)

            vc = self._voice_client
            if vc is not None and (vc.is_playing() or vc.is_paused()):
                vc.stop()

            self._current_audio_source = None
            self._state.current_track = None
            self._state.status = PlayerStatus.IDLE
            self._state.is_paused = False
            self._state.interrupted = False
            self._state.started_at_monotonic = None
            self._state.elapsed_before_pause = 0.0
            logger.info("Playback stopped and queue cleared | guild_id=%s", self.guild_id)
            await self._persist_locked()

        await self._emit_state_change()
        return self.state

    async def leave(self) -> GuildPlayerState:
        async with self._lock:
            self._playback_generation += 1
            vc = self._voice_client
            if vc is not None:
                try:
                    if vc.is_playing() or vc.is_paused():
                        vc.stop()
                    if vc.is_connected():
                        await vc.disconnect(force=True)
                except Exception:
                    logger.warning(
                        "Error disconnecting voice client | guild_id=%s",
                        self.guild_id,
                        exc_info=True,
                    )
            self._voice_client = None
            self._current_audio_source = None
            if self._state.current_track is not None:
                self._queue.record_history(self._state.current_track)
            self._state.current_track = None
            self._state.voice_channel_id = None
            self._state.status = PlayerStatus.IDLE
            self._state.is_paused = False
            self._state.interrupted = False
            self._state.started_at_monotonic = None
            self._state.elapsed_before_pause = 0.0
            logger.info("Left voice channel | guild_id=%s", self.guild_id)
            await self._persist_locked()

        await self._emit_state_change()
        return self.state

    async def set_volume(self, volume: int) -> GuildPlayerState:
        if not 0 <= volume <= 100:
            raise PlayerOperationError("Volume harus berada di antara 0 hingga 100.")
        async with self._lock:
            self._state.volume = volume
            if self._current_audio_source is not None and hasattr(
                self._current_audio_source, "volume"
            ):
                self._current_audio_source.volume = volume / 100.0
            logger.info("Volume updated | guild_id=%s volume=%s", self.guild_id, volume)
            await self._persist_locked()

        await self._emit_state_change()
        return self.state

    async def set_autoplay(self, enabled: bool | None = None) -> bool:
        async with self._lock:
            new_val = (not self._state.autoplay_enabled) if enabled is None else enabled
            self._state.autoplay_enabled = new_val
            logger.info("Autoplay updated | guild_id=%s enabled=%s", self.guild_id, new_val)
            await self._persist_locked()

        await self._emit_state_change()
        return new_val

    async def handle_voice_disconnect(self) -> None:
        """Handles external voice disconnect without losing persisted queue or settings."""
        async with self._lock:
            self._playback_generation += 1
            was_active = self._state.status in {
                PlayerStatus.LOADING,
                PlayerStatus.PLAYING,
                PlayerStatus.PAUSED,
                PlayerStatus.RECOVERING,
            }
            if was_active and self._state.current_track is not None:
                self._state.interrupted = True
            self._voice_client = None
            self._current_audio_source = None
            self._state.voice_channel_id = None
            self._state.status = PlayerStatus.IDLE
            self._state.is_paused = False
            self._state.started_at_monotonic = None
            self._state.elapsed_before_pause = 0.0
            logger.warning(
                "Handled unexpected voice disconnect | guild_id=%s interrupted=%s",
                self.guild_id,
                self._state.interrupted,
            )
            await self._persist_locked(mark_interrupted=self._state.interrupted)

        await self._emit_state_change()

    async def shutdown(self) -> None:
        """Graceful shutdown: persists state with interrupted marker, stops audio, disconnects."""
        self._closed = True
        async with self._lock:
            self._playback_generation += 1
            await self._persist_locked(mark_interrupted=True)
            vc = self._voice_client
            if vc is not None:
                try:
                    if vc.is_playing() or vc.is_paused():
                        vc.stop()
                    if vc.is_connected():
                        await vc.disconnect(force=True)
                except Exception:
                    logger.debug("Ignoring voice disconnect error on shutdown", exc_info=True)
            self._voice_client = None
            self._current_audio_source = None
            self._state.status = PlayerStatus.IDLE
            self._state.is_paused = False

        for task in list(self._bg_tasks):
            task.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)

    async def _start_track_locked(self, track: Track) -> bool:
        """Resolves fresh stream with capped backoff retries and starts FFmpeg playback."""
        vc = self._voice_client
        if vc is None or not vc.is_connected():
            self._state.status = PlayerStatus.IDLE
            return False

        self._state.current_track = track
        self._state.status = PlayerStatus.LOADING
        self._state.is_paused = False
        self._state.interrupted = False
        self._state.started_at_monotonic = None
        self._state.elapsed_before_pause = 0.0

        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            if attempt > 0:
                self._state.status = PlayerStatus.RECOVERING
                delay = self._retry_base_delay * (2 ** (attempt - 1))
                await asyncio.sleep(delay)

            try:
                resolved = await self._provider.resolve_stream(track)
                audio_source = self._audio_factory(resolved, self._state.volume / 100.0)

                self._playback_generation += 1
                expected_gen = self._playback_generation
                loop = asyncio.get_running_loop()

                def _after_callback(
                    err: Exception | None,
                    gen: int = expected_gen,
                    ev_loop: asyncio.AbstractEventLoop = loop,
                ) -> None:
                    if not ev_loop.is_closed() and not self._closed:
                        ev_loop.call_soon_threadsafe(self._schedule_completion_task, gen, err)

                vc.play(audio_source, after=_after_callback)
                if not vc.is_playing() and not vc.is_paused():
                    raise PlayerOperationError("Pemutar gagal memulai stream audio.")

                self._current_audio_source = audio_source
                self._state.status = PlayerStatus.PLAYING
                self._state.started_at_monotonic = time.monotonic()
                self._consecutive_failures = 0
                logger.info(
                    "Track started | guild_id=%s title=%s provider=%s",
                    self.guild_id,
                    track.title,
                    track.provider_name,
                )
                await self._persist_locked()
                return True
            except (SourceError, PlayerOperationError, discord.ClientException, OSError) as exc:
                last_error = exc
                logger.warning(
                    "Stream attempt %s/%s failed | guild_id=%s track=%s err=%s",
                    attempt + 1,
                    self._max_retries + 1,
                    self.guild_id,
                    track.title,
                    exc,
                )

        self._consecutive_failures += 1
        self._current_audio_source = None
        self._state.current_track = None
        self._state.status = PlayerStatus.IDLE
        err_detail = (
            last_error.user_message
            if isinstance(last_error, SourceError)
            else f"Gagal memutar `{track.title}`."
        )
        await self._emit_notice(f"⚠️ {err_detail} Melewati ke lagu berikutnya...")
        return False

    def _schedule_completion_task(self, generation: int, error: Exception | None) -> None:
        if self._closed:
            return
        task = asyncio.create_task(self._on_track_complete(generation, error))
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _on_track_complete(self, generation: int, error: Exception | None) -> None:
        state_changed = False
        async with self._lock:
            if generation != self._playback_generation or self._closed:
                return

            finished_track = self._state.current_track
            if error is not None:
                logger.warning(
                    "Playback ended with error | guild_id=%s track=%s err=%s",
                    self.guild_id,
                    finished_track.title if finished_track else None,
                    error,
                )
                if finished_track is not None:
                    await self._emit_notice(
                        f"⚠️ Pemutaran `{finished_track.title}` terputus karena gangguan stream."
                    )

            await self._advance_after_track_locked(previous_track=finished_track)
            state_changed = True

        if state_changed:
            await self._emit_state_change()

    async def _advance_after_track_locked(self, *, previous_track: Track | None) -> None:
        if previous_track is not None:
            self._queue.record_history(previous_track)

        self._current_audio_source = None
        self._state.current_track = None
        self._state.is_paused = False
        self._state.started_at_monotonic = None
        self._state.elapsed_before_pause = 0.0

        while self._consecutive_failures < 3:
            next_track = self._queue.pop_next()
            if next_track is None and self._state.autoplay_enabled:
                excluded = self._queue.known_dedup_keys(current_track=previous_track)
                recommendations = await self._autoplay.get_next_batch(
                    seed_track=previous_track,
                    history=self._queue.history,
                    excluded_keys=excluded,
                )
                if recommendations:
                    self._queue.enqueue_many(recommendations)
                    next_track = self._queue.pop_next()
                else:
                    await self._emit_notice(
                        "ℹ️ Autoplay aktif, tetapi tidak ditemukan lagu lanjutan yang tersedia. Player kembali ke mode Idle."
                    )

            if next_track is None:
                break

            started = await self._start_track_locked(next_track)
            if started:
                return

        self._state.status = PlayerStatus.IDLE
        self._consecutive_failures = 0
        await self._persist_locked()
