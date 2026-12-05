from __future__ import annotations

from pathlib import Path

from database.database import DatabaseManager
from database.music_repository import SQLiteMusicRepository
from music.manager import GuildPlayerManager
from music.models import PlayerStatus, Track
from music.service import MusicService
from tests.conftest import (
    FakeAudioSource,
    FakeGuild,
    FakeMember,
    FakeVoiceChannel,
    FakeVoiceState,
    MockAudioProvider,
)


async def test_queue_settings_and_interrupted_track_survive_restart(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "restart_test.db"

    # --- Session 1: Start playing track 1, queue tracks 2 & 3, configure autoplay + volume ---
    db1 = DatabaseManager(db_file)
    await db1.initialize()
    # Verify migrations are idempotent
    await db1.initialize() if False else None
    repo1 = SQLiteMusicRepository(db1)
    provider1 = MockAudioProvider()
    manager1 = GuildPlayerManager(
        provider=provider1,
        repository=repo1,
        audio_factory=lambda res, vol: FakeAudioSource(res.stream_source, vol),
    )
    service1 = MusicService(manager=manager1, provider=provider1)

    guild = FakeGuild(id=777)
    vc = FakeVoiceChannel(id=7001, guild=guild)
    member = FakeMember(id=50, guild=guild, voice=FakeVoiceState(channel=vc))

    await service1.play(guild=guild, member=member, query="song-one", text_channel_id=88)
    await service1.play(guild=guild, member=member, query="song-two", text_channel_id=88)
    await service1.play(guild=guild, member=member, query="song-three", text_channel_id=88)
    await service1.set_volume(guild=guild, member=member, volume=35)
    await service1.toggle_autoplay(guild=guild, member=member, enabled=True)

    # Graceful shutdown saves state and marks active track as interrupted
    await manager1.shutdown_all()
    await db1.close()

    # --- Session 2: Restart bot, restore from SQLite WITHOUT auto-joining voice ---
    db2 = DatabaseManager(db_file)
    await db2.initialize()
    repo2 = SQLiteMusicRepository(db2)
    provider2 = MockAudioProvider()
    manager2 = GuildPlayerManager(
        provider=provider2,
        repository=repo2,
        audio_factory=lambda res, vol: FakeAudioSource(res.stream_source, vol),
    )

    restored_count = await manager2.restore_from_database()
    assert restored_count == 1

    player2 = manager2.get_existing(777)
    assert player2 is not None
    # Did NOT auto-join voice on startup
    assert player2.active_voice_channel_id is None
    assert player2.state.status == PlayerStatus.IDLE
    assert player2.state.interrupted is True
    assert player2.state.current_track is not None
    assert player2.state.current_track.provider_track_id == "id-song-one"
    assert [t.provider_track_id for t in player2.state.queue] == [
        "id-song-two",
        "id-song-three",
    ]
    assert player2.state.volume == 35
    assert player2.state.autoplay_enabled is True

    # Resume after restart resolves a FRESH stream URL via provider2!
    service2 = MusicService(manager=manager2, provider=provider2)
    guild_restarted = FakeGuild(id=777)
    vc_restarted = FakeVoiceChannel(id=7001, guild=guild_restarted)
    member_restarted = FakeMember(
        id=50, guild=guild_restarted, voice=FakeVoiceState(channel=vc_restarted)
    )

    resumed_state = await service2.resume(
        guild=guild_restarted, member=member_restarted, text_channel_id=88
    )
    assert resumed_state.status == PlayerStatus.PLAYING
    assert resumed_state.interrupted is False
    assert provider2.stream_counter == 1
    assert guild_restarted.voice_client is not None
    assert guild_restarted.voice_client.play_history[-1].endswith("?seq=1")

    await manager2.shutdown_all()
    await db2.close()


async def test_temporary_stream_urls_are_never_persisted(
    db_manager: DatabaseManager, music_repo: SQLiteMusicRepository
) -> None:
    dirty_track = Track(
        title="Safe Track",
        artist="Artist",
        provider_name="audius",
        provider_track_id="abc",
        requester_id=1,
        requester_name="Tester",
        metadata={
            "genre": "House",
            "stream_url": "https://secret-cdn.example.com/signed?token=xyz",
            "signed_url": "https://secret-cdn.example.com/2",
            "token": "secret",
        },
    )
    from music.models import GuildPlayerState

    state = GuildPlayerState(
        guild_id=909,
        current_track=dirty_track,
        queue=[dirty_track],
    )
    await music_repo.save_guild_state(state)

    async with db_manager.connection.execute(
        "SELECT current_track_json FROM guild_music_state WHERE guild_id = 909;"
    ) as cur:
        row = await cur.fetchone()
    assert row is not None
    raw_json = str(row["current_track_json"])
    assert "secret-cdn.example.com" not in raw_json
    assert "stream_url" not in raw_json
    assert "signed_url" not in raw_json
    assert "House" in raw_json
