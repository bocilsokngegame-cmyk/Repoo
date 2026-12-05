from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from urllib.parse import urlparse

from music.models import Track

PROHIBITED_DOMAINS = frozenset(
    {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
        "spotify.com",
        "open.spotify.com",
        "soundcloud.com",
        "www.soundcloud.com",
        "music.apple.com",
        "deezer.com",
        "www.deezer.com",
        "tidal.com",
        "listen.tidal.com",
    }
)


class SourceError(Exception):
    """Base error for audio provider operations."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.user_message = message


class TrackNotFoundError(SourceError):
    """Raised when a search or URL lookup yields no playable permitted track."""


class UnsupportedSourceError(SourceError):
    """Raised when a URL or query targets a non-permitted or DRM-restricted platform."""


class ProviderUnavailableError(SourceError):
    """Raised when the upstream audio provider is unreachable or disabled."""


@dataclass(frozen=True)
class ResolvedStream:
    """Ephemeral playback target resolved immediately before streaming (never persisted)."""

    stream_source: str
    is_local_file: bool = False
    before_options: str = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
    options: str = "-vn"


class AudioSourceAdapter(ABC):
    """Abstract interface for permitted audio providers."""

    @property
    @abstractmethod
    def provider_name(self) -> str: ...

    @abstractmethod
    def can_handle_query(self, query: str) -> bool: ...

    @abstractmethod
    async def resolve_query(
        self,
        query: str,
        *,
        requester_id: int,
        requester_name: str,
    ) -> Track: ...

    @abstractmethod
    async def resolve_stream(self, track: Track) -> ResolvedStream: ...

    async def get_recommendations(self, seed_track: Track, *, limit: int = 5) -> list[Track]:
        return []

    async def close(self) -> None:
        return None


def is_url(text: str) -> bool:
    parsed = urlparse(text.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def check_prohibited_url(query: str) -> None:
    cleaned = query.strip()
    if not is_url(cleaned):
        return
    host = (urlparse(cleaned).hostname or "").lower()
    if host in PROHIBITED_DOMAINS or any(host.endswith("." + dom) for dom in PROHIBITED_DOMAINS):
        raise UnsupportedSourceError(
            "Link dari platform tersebut tidak didukung karena batasan DRM/ketentuan layanan. "
            "Gunakan judul lagu untuk mencari di Audius, link `audius.co`, atau sumber audio resmi yang diizinkan."
        )


class CompositeAudioProvider(AudioSourceAdapter):
    """Routes queries, fresh stream resolution, and autoplay across permitted adapters."""

    def __init__(self, providers: list[AudioSourceAdapter]) -> None:
        self._providers = list(providers)
        self._by_name = {p.provider_name: p for p in providers}

    @property
    def provider_name(self) -> str:
        return "composite"

    def can_handle_query(self, query: str) -> bool:
        return any(p.can_handle_query(query) for p in self._providers)

    async def resolve_query(
        self,
        query: str,
        *,
        requester_id: int,
        requester_name: str,
    ) -> Track:
        cleaned = query.strip()
        if not cleaned:
            raise TrackNotFoundError("Masukkan judul lagu atau URL audio yang valid.")

        check_prohibited_url(cleaned)

        if not self._providers:
            raise ProviderUnavailableError(
                "Belum ada audio provider resmi yang diaktifkan di konfigurasi server."
            )

        # URL queries must match a specific URL-capable provider rather than falling back to search
        if is_url(cleaned):
            for provider in self._providers:
                if provider.can_handle_query(cleaned):
                    return await provider.resolve_query(
                        cleaned,
                        requester_id=requester_id,
                        requester_name=requester_name,
                    )
            raise UnsupportedSourceError(
                "Domain URL tersebut tidak termasuk dalam daftar sumber audio yang diizinkan."
            )

        last_not_found: TrackNotFoundError | None = None
        for provider in self._providers:
            if provider.can_handle_query(cleaned):
                try:
                    return await provider.resolve_query(
                        cleaned,
                        requester_id=requester_id,
                        requester_name=requester_name,
                    )
                except TrackNotFoundError as exc:
                    last_not_found = exc
                    continue

        if last_not_found is not None:
            raise last_not_found
        raise ProviderUnavailableError(
            "Tidak ada provider audio aktif yang bisa memproses permintaan ini."
        )

    async def resolve_stream(self, track: Track) -> ResolvedStream:
        provider = self._by_name.get(track.provider_name)
        if provider is None:
            raise ProviderUnavailableError(
                f"Provider audio `{track.provider_name}` tidak tersedia saat ini."
            )
        return await provider.resolve_stream(track)

    async def get_recommendations(self, seed_track: Track, *, limit: int = 5) -> list[Track]:
        provider = self._by_name.get(seed_track.provider_name)
        if provider is None:
            return []
        return await provider.get_recommendations(seed_track, limit=limit)

    async def close(self) -> None:
        for provider in self._providers:
            await provider.close()
