from __future__ import annotations

from pathlib import Path

import pytest

from core.ai_engine import YukaAIEngine
from core.context import ConversationContextManager
from core.memory import OwnerMemoryService
from core.owner_guard import OwnerAccessDeniedError, OwnerGuard
from core.personality import PersonalityLoader
from database.memory_repository import SQLiteMemoryRepository
from database.music_repository import SQLiteMusicRepository
from music.manager import GuildPlayerManager
from music.permissions import MusicPermissionError, MusicPermissionPolicy
from music.service import MusicService
from music.sources import CompositeAudioProvider, DirectAudioProvider, UnsupportedSourceError
from tests.conftest import (
    FakeAudioSource,
    FakeGuild,
    FakeMember,
    FakePermissions,
    FakeVoiceChannel,
    FakeVoiceState,
    MockAudioProvider,
)

OWNER_ID = 999000111222
MEMBER_ID = 555666777888
OTHER_VC_MEMBER_ID = 444333222111
ADMIN_ID = 888777666555


async def test_non_owner_can_control_music_in_same_vc_but_cannot_use_ai(
    music_repo: SQLiteMusicRepository,
    memory_repo: SQLiteMemoryRepository,
) -> None:
    provider = MockAudioProvider()
    manager = GuildPlayerManager(
        provider=provider,
        repository=music_repo,
        audio_factory=lambda res, vol: FakeAudioSource(res.stream_source, vol),
    )
    music_service = MusicService(
        manager=manager,
        provider=provider,
        permissions=MusicPermissionPolicy(),
    )

    guild = FakeGuild(id=101)
    vc1 = FakeVoiceChannel(id=1001, guild=guild)
    vc2 = FakeVoiceChannel(id=1002, guild=guild)

    non_owner_same_vc = FakeMember(
        id=MEMBER_ID,
        guild=guild,
        display_name="CasualMember",
        voice=FakeVoiceState(channel=vc1),
    )
    member_other_vc = FakeMember(
        id=OTHER_VC_MEMBER_ID,
        guild=guild,
        display_name="OtherRoomUser",
        voice=FakeVoiceState(channel=vc2),
    )
    member_no_vc = FakeMember(
        id=333111,
        guild=guild,
        display_name="TextOnlyUser",
        voice=None,
    )
    admin_other_vc = FakeMember(
        id=ADMIN_ID,
        guild=guild,
        display_name="ServerAdmin",
        voice=FakeVoiceState(channel=vc2),
        guild_permissions=FakePermissions(administrator=True),
    )

    # 1. Non-owner in VC1 starts music successfully
    play_res = await music_service.play(
        guild=guild, member=non_owner_same_vc, query="synthwave", text_channel_id=50
    )
    assert play_res.started_immediately is True
    assert play_res.state.current_track is not None

    # 2. Same non-owner can pause, resume, toggle autoplay, and adjust volume
    paused = await music_service.pause(guild=guild, member=non_owner_same_vc)
    assert paused.is_paused is True

    resumed = await music_service.resume(guild=guild, member=non_owner_same_vc)
    assert resumed.is_paused is False

    auto_on, _ = await music_service.toggle_autoplay(
        guild=guild, member=non_owner_same_vc, enabled=True
    )
    assert auto_on is True

    vol_state = await music_service.set_volume(guild=guild, member=non_owner_same_vc, volume=45)
    assert vol_state.volume == 45

    # 3. Member in a DIFFERENT voice channel (VC2) CANNOT control playback
    with pytest.raises(MusicPermissionError):
        await music_service.pause(guild=guild, member=member_other_vc)
    with pytest.raises(MusicPermissionError):
        await music_service.skip(guild=guild, member=member_other_vc)
    with pytest.raises(MusicPermissionError):
        await music_service.play(guild=guild, member=member_other_vc, query="hijack")
    with pytest.raises(MusicPermissionError):
        await music_service.set_volume(guild=guild, member=member_other_vc, volume=10)
    with pytest.raises(MusicPermissionError):
        await music_service.stop(guild=guild, member=member_other_vc)

    # 4. Member NOT in any VC CAN view /queue and /nowplaying, but CANNOT control playback
    np = await music_service.get_now_playing(guild=guild, member=member_no_vc)
    assert np.current_track is not None
    q_page = await music_service.get_queue_page(guild=guild, member=member_no_vc)
    assert q_page.page == 1
    with pytest.raises(MusicPermissionError):
        await music_service.pause(guild=guild, member=member_no_vc)

    # 5. Administrator override CAN stop even from another voice channel
    stopped = await music_service.stop(guild=guild, member=admin_other_vc)
    assert stopped.current_track is None

    # 6. Despite having full music access, non_owner_same_vc is STILL strictly blocked from Yuka AI & Memory!
    guard = OwnerGuard(OWNER_ID)
    prompts_dir = Path(__file__).resolve().parent.parent / "prompts"
    mem_service = OwnerMemoryService(memory_repo, guard)
    ctx = ConversationContextManager(personality=PersonalityLoader(prompts_dir), guard=guard)

    class DummyLLM:
        async def complete(self, messages: list[dict[str, str]]) -> str:
            return "ok"

    ai_engine = YukaAIEngine(
        guard=guard,
        memory_service=mem_service,
        context_manager=ctx,
        llm_client=DummyLLM(),
        music_snapshot_provider=music_service.get_ai_music_snapshot,
    )
    with pytest.raises(OwnerAccessDeniedError):
        await ai_engine.generate_reply(
            user_id=non_owner_same_vc.id,
            channel_id=50,
            guild_id=guild.id,
            message_text="Apa lagu yang diputar?",
        )

    await manager.shutdown_all()


async def test_dm_and_missing_bot_permissions_rejected(
    music_repo: SQLiteMusicRepository,
) -> None:
    provider = MockAudioProvider()
    manager = GuildPlayerManager(provider=provider, repository=music_repo)
    service = MusicService(manager=manager, provider=provider)

    # DMs (guild=None) rejected gracefully
    with pytest.raises(MusicPermissionError, match="server Discord"):
        await service.get_now_playing(guild=None, member=None)

    guild = FakeGuild(id=202)
    no_speak_vc = FakeVoiceChannel(
        id=2001,
        guild=guild,
        channel_perms=FakePermissions(view_channel=True, connect=True, speak=False),
    )
    member = FakeMember(id=10, guild=guild, voice=FakeVoiceState(channel=no_speak_vc))
    with pytest.raises(MusicPermissionError, match="Speak"):
        await service.play(guild=guild, member=member, query="lofi")

    await manager.shutdown_all()


@pytest.mark.parametrize(
    "forbidden_url",
    [
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ",
        "https://open.spotify.com/track/12345",
        "https://soundcloud.com/artist/track",
        "http://127.0.0.1:8080/internal.mp3",
    ],
)
async def test_prohibited_and_ssrf_urls_rejected(forbidden_url: str) -> None:
    composite = CompositeAudioProvider(
        [DirectAudioProvider(allowed_domains=frozenset({"cdn.example.com"}))]
    )
    with pytest.raises(UnsupportedSourceError):
        await composite.resolve_query(forbidden_url, requester_id=1, requester_name="Tester")
