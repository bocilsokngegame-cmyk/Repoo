from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from core.ai_engine import YukaAIEngine
from core.context import ConversationContextManager
from core.memory import OwnerMemoryService
from core.owner_guard import OwnerGuard
from core.personality import PersonalityLoader
from database.memory_repository import SQLiteMemoryRepository
from database.music_repository import SQLiteMusicRepository
from music.manager import GuildPlayerManager
from music.models import PlayerStatus
from music.panel import PlayerPanelView, build_player_embed
from music.service import MusicService
from tests.conftest import (
    FakeAudioSource,
    FakeGuild,
    FakeMember,
    FakeVoiceChannel,
    FakeVoiceState,
    MockAudioProvider,
)

OWNER_ID = 777888999000


async def test_guild_isolation_and_concurrent_skip_does_not_double_advance(
    music_repo: SQLiteMusicRepository,
) -> None:
    provider = MockAudioProvider()
    manager = GuildPlayerManager(
        provider=provider,
        repository=music_repo,
        audio_factory=lambda res, vol: FakeAudioSource(res.stream_source, vol),
    )
    service = MusicService(manager=manager, provider=provider)

    # Guild 1 setup with 3 tracks
    g1 = FakeGuild(id=10)
    vc1 = FakeVoiceChannel(id=101, guild=g1)
    m1 = FakeMember(id=1, guild=g1, voice=FakeVoiceState(channel=vc1))

    # Guild 2 setup with 1 track
    g2 = FakeGuild(id=20)
    vc2 = FakeVoiceChannel(id=201, guild=g2)
    m2 = FakeMember(id=2, guild=g2, voice=FakeVoiceState(channel=vc2))

    await service.play(guild=g1, member=m1, query="g1-track1")
    await service.play(guild=g1, member=m1, query="g1-track2")
    await service.play(guild=g1, member=m1, query="g1-track3")

    await service.play(guild=g2, member=m2, query="g2-only")

    # Skip in Guild 1 while simultaneously firing natural completion callback on g1's voice client!
    # Notice FakeVoiceClient.stop() ALSO invokes `_after(None)` synchronously during skip(),
    # testing that the generation token blocks the old callback from double-popping g1-track3!
    skipped, state_g1 = await service.skip(guild=g1, member=m1)
    await asyncio.sleep(0.05)

    assert skipped is not None and skipped.provider_track_id == "id-g1-track1"
    assert state_g1.status == PlayerStatus.PLAYING
    assert state_g1.current_track is not None
    assert state_g1.current_track.provider_track_id == "id-g1-track2"
    # Track 3 MUST still be waiting in Guild 1's queue (not double-popped!)
    assert [t.provider_track_id for t in state_g1.queue] == ["id-g1-track3"]

    # Guild 2 must be 100% unaffected by Guild 1's skip!
    p2 = await manager.get_or_create(g2.id)
    assert p2.state.status == PlayerStatus.PLAYING
    assert p2.state.current_track is not None
    assert p2.state.current_track.provider_track_id == "id-g2-only"

    await manager.shutdown_all()


async def test_provider_failure_capped_retry_skips_to_next_valid_track(
    music_repo: SQLiteMusicRepository,
) -> None:
    notices: list[str] = []

    async def on_notice(_gid: int, _cid: int | None, msg: str) -> None:
        notices.append(msg)

    provider = MockAudioProvider()
    provider.failing_track_ids.add("id-broken")

    manager = GuildPlayerManager(
        provider=provider,
        repository=music_repo,
        audio_factory=lambda res, vol: FakeAudioSource(res.stream_source, vol),
        on_notice=on_notice,
    )
    service = MusicService(manager=manager, provider=provider)

    guild = FakeGuild(id=30)
    vc = FakeVoiceChannel(id=301, guild=guild)
    member = FakeMember(id=3, guild=guild, voice=FakeVoiceState(channel=vc))

    await service.play(guild=guild, member=member, query="good-first")
    await service.play(guild=guild, member=member, query="broken")
    await service.play(guild=guild, member=member, query="good-third")

    # Skip good-first -> tries "broken" (retries & fails cleanly) -> advances to "good-third"!
    _, state = await service.skip(guild=guild, member=member)
    assert state.status == PlayerStatus.PLAYING
    assert state.current_track is not None
    assert state.current_track.provider_track_id == "id-good-third"
    assert any("Melewati" in n for n in notices)

    await manager.shutdown_all()


async def test_disconnect_recovery_and_chat_while_music_plays_with_ai_snapshot(
    music_repo: SQLiteMusicRepository,
    memory_repo: SQLiteMemoryRepository,
) -> None:
    provider = MockAudioProvider()
    manager = GuildPlayerManager(
        provider=provider,
        repository=music_repo,
        audio_factory=lambda res, vol: FakeAudioSource(res.stream_source, vol),
    )
    service = MusicService(manager=manager, provider=provider)

    guild = FakeGuild(id=40)
    vc = FakeVoiceChannel(id=401, guild=guild)
    owner_member = FakeMember(
        id=OWNER_ID, guild=guild, display_name="General Shao", voice=FakeVoiceState(channel=vc)
    )

    await service.play(guild=guild, member=owner_member, query="mortal-kombat-theme")
    await service.play(guild=guild, member=owner_member, query="minecraft-c418")

    # Set up Yuka AI engine wired to read-only music snapshot
    captured_prompts: list[str] = []

    class SnapshotInspectingLLM:
        async def complete(self, messages: list[dict[str, str]]) -> str:
            captured_prompts.append(messages[0]["content"])
            return "Lagu Title for mortal-kombat-theme lagi jalan nih, General Shao! 🎧"

    guard = OwnerGuard(OWNER_ID)
    prompts_dir = Path(__file__).resolve().parent.parent / "prompts"
    ai = YukaAIEngine(
        guard=guard,
        memory_service=OwnerMemoryService(memory_repo, guard),
        context_manager=ConversationContextManager(
            personality=PersonalityLoader(prompts_dir), guard=guard
        ),
        llm_client=SnapshotInspectingLLM(),
        music_snapshot_provider=service.get_ai_music_snapshot,
    )

    # Chatting with Yuka while music plays:
    reply = await ai.generate_reply(
        user_id=OWNER_ID,
        channel_id=900,
        guild_id=guild.id,
        message_text="Lagu apa yang lagi diputar sekarang?",
    )
    assert "mortal-kombat-theme" in reply
    assert len(captured_prompts) == 1
    assert '"guild_id": "40"' in captured_prompts[0]
    assert '"status": "playing"' in captured_prompts[0]
    assert '"Title for mortal-kombat-theme"' in captured_prompts[0]
    assert '"queue_count": 1' in captured_prompts[0]

    # Verify another guild (guild_id=999) does NOT see Guild 40's track!
    other_snap = service.get_ai_music_snapshot(999)
    assert other_snap is not None
    assert other_snap["status"] == "idle"
    assert other_snap["current_track"] is None

    # Verify music in Guild 40 is STILL playing uninterrupted with queue intact!
    player = await manager.get_or_create(guild.id)
    assert player.state.status == PlayerStatus.PLAYING
    assert len(player.state.queue) == 1

    # Verify embed & stale panel component check
    embed = build_player_embed(player.state)
    assert embed.description is not None
    assert "Title for mortal-kombat-theme" in embed.description
    player.set_panel_message_id(5555, text_channel_id=900)

    view = PlayerPanelView(service, player.state)
    stale_replies: list[str] = []

    async def fake_send(msg: str, *, ephemeral: bool = False) -> None:
        stale_replies.append(msg)

    stale_interaction = SimpleNamespace(
        guild=guild,
        message=SimpleNamespace(id=1111),  # Old message ID != 5555
        response=SimpleNamespace(send_message=fake_send),
    )
    ok = await view._check_not_stale(stale_interaction)  # type: ignore[arg-type]
    assert ok is False
    assert len(stale_replies) == 1 and "kedaluwarsa" in stale_replies[0]

    # Simulate unexpected voice disconnect -> marks interrupted=True and preserves queue!
    await player.handle_voice_disconnect()
    assert player.state.status == PlayerStatus.IDLE
    assert player.state.interrupted is True
    assert len(player.state.queue) == 1

    await manager.shutdown_all()
