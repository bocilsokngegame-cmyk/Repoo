from __future__ import annotations

import asyncio

from database.music_repository import SQLiteMusicRepository
from music.autoplay import AutoplayEngine
from music.manager import GuildPlayerManager
from music.models import PlayerStatus
from music.service import MusicService
from tests.conftest import (
    FakeAudioSource,
    FakeGuild,
    FakeMember,
    FakeVoiceChannel,
    FakeVoiceState,
    MockAudioProvider,
    make_track,
)


async def test_autoplay_deduplicates_against_queue_history_and_batch() -> None:
    provider = MockAudioProvider()
    seed = make_track(1)
    in_history = make_track(2)
    in_queue = make_track(3)
    fresh_a = make_track(4)
    fresh_b = make_track(5)

    # Include seed, history item, queued item, and duplicate fresh_a in recommendations
    provider.recommendations = [seed, in_history, in_queue, fresh_a, fresh_a, fresh_b]

    engine = AutoplayEngine(provider, batch_size=3)
    excluded = {seed.dedup_key, in_history.dedup_key, in_queue.dedup_key}
    chosen = await engine.get_next_batch(
        seed_track=seed,
        history=[in_history],
        excluded_keys=excluded,
    )

    assert [t.provider_track_id for t in chosen] == ["tid-4", "tid-5"]


async def test_autoplay_per_guild_toggle_and_empty_fallback_to_idle(
    music_repo: SQLiteMusicRepository,
) -> None:
    notices: list[tuple[int, str]] = []

    async def capture_notice(guild_id: int, _ch_id: int | None, text: str) -> None:
        notices.append((guild_id, text))

    provider = MockAudioProvider()
    rec_track = make_track(99)
    provider.recommendations = [rec_track]

    manager = GuildPlayerManager(
        provider=provider,
        repository=music_repo,
        audio_factory=lambda res, vol: FakeAudioSource(res.stream_source, vol),
        on_notice=capture_notice,
    )
    service = MusicService(manager=manager, provider=provider)

    guild_a = FakeGuild(id=1)
    vc_a = FakeVoiceChannel(id=11, guild=guild_a)
    user_a = FakeMember(id=100, guild=guild_a, voice=FakeVoiceState(channel=vc_a))

    guild_b = FakeGuild(id=2)

    # Enable autoplay ONLY in Guild A; Guild B stays OFF
    await service.toggle_autoplay(guild=guild_a, member=user_a, enabled=True)
    p_b = await manager.get_or_create(guild_b.id)
    assert p_b.state.autoplay_enabled is False

    # Play one track in Guild A and finish it naturally -> autoplay plays rec_track!
    await service.play(guild=guild_a, member=user_a, query="starter", text_channel_id=500)
    assert guild_a.voice_client is not None
    guild_a.voice_client.finish_current_track()
    await asyncio.sleep(0.05)

    p_a = await manager.get_or_create(guild_a.id)
    assert p_a.state.status == PlayerStatus.PLAYING
    assert p_a.state.current_track is not None
    assert p_a.state.current_track.provider_track_id == "tid-99"

    # Now finish tid-99 when no new non-duplicate recommendation is available -> returns to IDLE with notice
    guild_a.voice_client.finish_current_track()
    await asyncio.sleep(0.05)

    assert p_a.state.status == PlayerStatus.IDLE
    assert p_a.state.current_track is None
    assert any("Autoplay" in msg for _, msg in notices)

    await manager.shutdown_all()
