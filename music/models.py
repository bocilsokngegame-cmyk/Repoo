from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

SafeMetadataValue = str | int | bool


class PlayerStatus(StrEnum):
    IDLE = "idle"
    LOADING = "loading"
    PLAYING = "playing"
    PAUSED = "paused"
    RECOVERING = "recovering"


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True)
class Track:
    """Immutable track metadata persisted safely without temporary stream URLs."""

    title: str
    artist: str
    provider_name: str
    provider_track_id: str
    requester_id: int
    requester_name: str
    duration_seconds: int | None = None
    provider_page_url: str | None = None
    artwork_url: str | None = None
    metadata: dict[str, SafeMetadataValue] = field(default_factory=dict)
    internal_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    @property
    def dedup_key(self) -> str:
        return f"{self.provider_name}:{self.provider_track_id}"

    def to_record(self) -> dict[str, Any]:
        # Explicitly exclude any accidental transient stream keys from metadata
        safe_meta = {
            k: v
            for k, v in self.metadata.items()
            if k.lower() not in {"stream_url", "temp_url", "signed_url", "token"}
            and isinstance(v, (str, int, bool))
        }
        return {
            "internal_id": self.internal_id,
            "title": self.title,
            "artist": self.artist,
            "duration_seconds": self.duration_seconds,
            "provider_name": self.provider_name,
            "provider_track_id": self.provider_track_id,
            "provider_page_url": self.provider_page_url,
            "artwork_url": self.artwork_url,
            "requester_id": self.requester_id,
            "requester_name": self.requester_name,
            "metadata": safe_meta,
        }

    @classmethod
    def from_record(cls, data: dict[str, Any]) -> Track:
        raw_meta = data.get("metadata") or {}
        safe_meta: dict[str, SafeMetadataValue] = {
            str(k): v for k, v in raw_meta.items() if isinstance(v, (str, int, bool))
        }
        return cls(
            internal_id=str(data.get("internal_id") or uuid.uuid4()),
            title=str(data["title"]),
            artist=str(data["artist"]),
            duration_seconds=(
                int(data["duration_seconds"]) if data.get("duration_seconds") is not None else None
            ),
            provider_name=str(data["provider_name"]),
            provider_track_id=str(data["provider_track_id"]),
            provider_page_url=data.get("provider_page_url"),
            artwork_url=data.get("artwork_url"),
            requester_id=int(data["requester_id"]),
            requester_name=str(data["requester_name"]),
            metadata=safe_meta,
        )


@dataclass
class GuildPlayerState:
    """In-memory and persistable state for a single Discord guild's player."""

    guild_id: int
    voice_channel_id: int | None = None
    text_channel_id: int | None = None
    current_track: Track | None = None
    queue: list[Track] = field(default_factory=list)
    history: list[Track] = field(default_factory=list)
    status: PlayerStatus = PlayerStatus.IDLE
    is_paused: bool = False
    interrupted: bool = False
    autoplay_enabled: bool = False
    volume: int = 70
    panel_message_id: int | None = None
    started_at_monotonic: float | None = None
    elapsed_before_pause: float = 0.0
    updated_at: str = field(default_factory=utc_now_iso)

    def touch(self) -> None:
        self.updated_at = utc_now_iso()

    def current_elapsed_seconds(self) -> int | None:
        """Returns reliable elapsed playback seconds when playing or paused."""
        if self.current_track is None:
            return None
        total = self.elapsed_before_pause
        if self.status == PlayerStatus.PLAYING and self.started_at_monotonic is not None:
            total += max(0.0, time.monotonic() - self.started_at_monotonic)
        elapsed = int(total)
        if self.current_track.duration_seconds is not None:
            elapsed = min(elapsed, self.current_track.duration_seconds)
        return elapsed

    def to_ai_snapshot(self) -> dict[str, Any]:
        """Sanitized read-only music snapshot scoped strictly to this guild."""
        current_payload: dict[str, Any] | None = None
        if self.current_track is not None:
            current_payload = {
                "title": self.current_track.title,
                "artist": self.current_track.artist,
                "duration_seconds": self.current_track.duration_seconds,
            }
        return {
            "guild_id": str(self.guild_id),
            "status": self.status.value,
            "current_track": current_payload,
            "queue_count": len(self.queue),
            "autoplay_enabled": self.autoplay_enabled,
        }
