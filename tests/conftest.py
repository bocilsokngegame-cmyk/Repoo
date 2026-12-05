from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from database.database import DatabaseManager
from database.memory_repository import SQLiteMemoryRepository
from database.music_repository import SQLiteMusicRepository
from music.models import Track
from music.sources.base import AudioSourceAdapter, ResolvedStream, TrackNotFoundError


def make_track(
    idx: int = 1,
    *,
    provider: str = "mock",
    requester_id: int = 200,
    requester_name: str = "MemberOne",
    duration: int | None = 180,
) -> Track:
    return Track(
        title=f"Track {idx}",
        artist=f"Artist {idx}",
        duration_seconds=duration,
        provider_name=provider,
        provider_track_id=f"tid-{idx}",
        provider_page_url=f"https://audius.co/artist-{idx}/track-{idx}",
        artwork_url=f"https://cdn.example.com/art-{idx}.jpg",
        requester_id=requester_id,
        requester_name=requester_name,
        metadata={"genre": "Electronic"},
    )


class FakeAudioSource:
    def __init__(self, stream_source: str, volume: float) -> None:
        self.stream_source = stream_source
        self.volume = volume


class FakeVoiceClient:
    """Deterministic fake Discord VoiceClient supporting play, pause, resume, stop, and callbacks."""

    def __init__(self, channel: FakeVoiceChannel) -> None:
        self.channel: FakeVoiceChannel | None = channel
        self._connected: bool = True
        self._playing: bool = False
        self._paused: bool = False
        self.current_source: Any | None = None
        self._after: Callable[[Exception | None], None] | None = None
        self.play_history: list[str] = []

    def is_connected(self) -> bool:
        return self._connected

    def is_playing(self) -> bool:
        return self._playing

    def is_paused(self) -> bool:
        return self._paused

    def play(
        self,
        source: Any,
        *,
        after: Callable[[Exception | None], None] | None = None,
    ) -> None:
        self.current_source = source
        self._playing = True
        self._paused = False
        self._after = after
        if hasattr(source, "stream_source"):
            self.play_history.append(str(source.stream_source))

    def pause(self) -> None:
        if self._playing:
            self._playing = False
            self._paused = True

    def resume(self) -> None:
        if self._paused:
            self._paused = False
            self._playing = True

    def stop(self) -> None:
        was_active = self._playing or self._paused
        self._playing = False
        self._paused = False
        cb = self._after
        self._after = None
        if was_active and cb is not None:
            cb(None)

    def finish_current_track(self, error: Exception | None = None) -> None:
        """Simulates FFmpeg finishing playback naturally or with a stream error."""
        self._playing = False
        self._paused = False
        cb = self._after
        self._after = None
        if cb is not None:
            cb(error)

    async def move_to(self, channel: FakeVoiceChannel) -> None:
        self.channel = channel

    async def disconnect(self, *, force: bool = False) -> None:
        self._connected = False
        self._playing = False
        self._paused = False
        self.channel = None


@dataclass
class FakePermissions:
    view_channel: bool = True
    connect: bool = True
    speak: bool = True
    request_to_speak: bool = False
    mute_members: bool = False
    administrator: bool = False


@dataclass
class FakeVoiceChannel:
    id: int
    guild: FakeGuild
    channel_perms: FakePermissions = field(default_factory=FakePermissions)
    type_name: str = "voice"

    def permissions_for(self, member: Any) -> FakePermissions:
        return self.channel_perms

    async def connect(self, *, self_deaf: bool = True, reconnect: bool = True) -> FakeVoiceClient:
        vc = FakeVoiceClient(self)
        self.guild.voice_client = vc
        return vc


@dataclass
class FakeVoiceState:
    channel: FakeVoiceChannel | None


@dataclass
class FakeMember:
    id: int
    guild: FakeGuild
    display_name: str = "Member"
    bot: bool = False
    voice: FakeVoiceState | None = None
    guild_permissions: FakePermissions = field(default_factory=FakePermissions)


@dataclass
class FakeGuild:
    id: int
    me: Any = field(default_factory=object)
    voice_client: FakeVoiceClient | None = None
    _members: dict[int, FakeMember] = field(default_factory=dict)

    def get_member(self, user_id: int) -> FakeMember | None:
        return self._members.get(user_id)


class MockAudioProvider(AudioSourceAdapter):
    """Controllable permitted provider for deterministic unit & lifecycle tests."""

    def __init__(self) -> None:
        self.catalog: dict[str, Track] = {}
        self.recommendations: list[Track] = []
        self.failing_track_ids: set[str] = set()
        self.stream_counter: int = 0
        self.closed: bool = False

    @property
    def provider_name(self) -> str:
        return "mock"

    def can_handle_query(self, query: str) -> bool:
        return True

    async def resolve_query(
        self,
        query: str,
        *,
        requester_id: int,
        requester_name: str,
    ) -> Track:
        found = self.catalog.get(query)
        if found is not None:
            return Track(
                title=found.title,
                artist=found.artist,
                duration_seconds=found.duration_seconds,
                provider_name=self.provider_name,
                provider_track_id=found.provider_track_id,
                provider_page_url=found.provider_page_url,
                artwork_url=found.artwork_url,
                requester_id=requester_id,
                requester_name=requester_name,
                metadata=dict(found.metadata),
            )
        if query.startswith("notfound"):
            raise TrackNotFoundError("Track tidak ditemukan.")
        return Track(
            title=f"Title for {query}",
            artist="Mock Artist",
            duration_seconds=200,
            provider_name=self.provider_name,
            provider_track_id=f"id-{query}",
            provider_page_url=f"https://audius.co/mock/{query}",
            artwork_url="https://cdn.example.com/cover.jpg",
            requester_id=requester_id,
            requester_name=requester_name,
            metadata={"genre": "Lofi"},
        )

    async def resolve_stream(self, track: Track) -> ResolvedStream:
        self.stream_counter += 1
        if track.provider_track_id in self.failing_track_ids:
            raise TrackNotFoundError(f"Stream gagal untuk {track.title}")
        return ResolvedStream(
            stream_source=f"https://stream.example.com/{track.provider_track_id}?seq={self.stream_counter}"
        )

    async def get_recommendations(self, seed_track: Track, *, limit: int = 5) -> list[Track]:
        return list(self.recommendations[:limit])

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
async def db_manager(tmp_path: Path) -> Any:
    db_file = tmp_path / "test_yuka.db"
    manager = DatabaseManager(db_file)
    await manager.initialize()
    yield manager
    await manager.close()


@pytest.fixture
def music_repo(db_manager: DatabaseManager) -> SQLiteMusicRepository:
    return SQLiteMusicRepository(db_manager)


@pytest.fixture
def memory_repo(db_manager: DatabaseManager) -> SQLiteMemoryRepository:
    return SQLiteMemoryRepository(db_manager)
