from __future__ import annotations

import ipaddress
from pathlib import Path
from urllib.parse import urlparse

from music.models import Track
from music.sources.base import (
    AudioSourceAdapter,
    ResolvedStream,
    TrackNotFoundError,
    UnsupportedSourceError,
    is_url,
)

ALLOWED_AUDIO_EXTENSIONS = frozenset({".mp3", ".ogg", ".flac", ".wav", ".opus", ".m4a"})


def _is_private_or_loopback_host(hostname: str) -> bool:
    lowered = hostname.lower()
    if lowered in {"localhost", "0.0.0.0"} or lowered.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(lowered)
        return (
            ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
        )
    except ValueError:
        return False


class DirectAudioProvider(AudioSourceAdapter):
    """Permitted local audio folder and allowlisted direct HTTP(S) audio stream adapter."""

    def __init__(
        self,
        *,
        local_audio_dir: Path | None = None,
        allowed_domains: frozenset[str] = frozenset(),
    ) -> None:
        self._local_dir = local_audio_dir.resolve() if local_audio_dir else None
        self._allowed_domains = frozenset(d.lower() for d in allowed_domains)

    @property
    def provider_name(self) -> str:
        return "direct"

    def _is_allowed_domain(self, hostname: str) -> bool:
        host = hostname.lower()
        if _is_private_or_loopback_host(host):
            return False
        for allowed in self._allowed_domains:
            if host == allowed or host.endswith("." + allowed):
                return True
        return False

    def can_handle_query(self, query: str) -> bool:
        cleaned = query.strip()
        if not cleaned:
            return False
        if is_url(cleaned):
            host = (urlparse(cleaned).hostname or "").lower()
            return bool(host) and self._is_allowed_domain(host)
        if cleaned.lower().startswith("local:"):
            return self._local_dir is not None
        return self._local_dir is not None

    async def resolve_query(
        self,
        query: str,
        *,
        requester_id: int,
        requester_name: str,
    ) -> Track:
        cleaned = query.strip()
        if is_url(cleaned):
            parsed = urlparse(cleaned)
            host = (parsed.hostname or "").lower()
            if not host or not self._is_allowed_domain(host):
                raise UnsupportedSourceError(
                    "Domain stream tersebut belum diizinkan di `ALLOWED_STREAM_DOMAINS`."
                )
            path_name = Path(parsed.path).name or host
            title = Path(path_name).stem or host
            return Track(
                title=title,
                artist=host,
                duration_seconds=None,
                provider_name=self.provider_name,
                provider_track_id=cleaned,
                provider_page_url=cleaned,
                artwork_url=None,
                requester_id=requester_id,
                requester_name=requester_name,
                metadata={"source_kind": "http"},
            )

        if self._local_dir is None or not self._local_dir.is_dir():
            raise TrackNotFoundError("Folder audio lokal belum dikonfigurasi.")

        term = cleaned[6:].strip() if cleaned.lower().startswith("local:") else cleaned
        if not term:
            raise TrackNotFoundError("Masukkan nama file audio lokal.")

        # Direct safe path lookup first, then substring filename search
        candidate = (self._local_dir / term).resolve()
        if (
            candidate.is_relative_to(self._local_dir)
            and candidate.is_file()
            and candidate.suffix.lower() in ALLOWED_AUDIO_EXTENSIONS
        ):
            rel = candidate.relative_to(self._local_dir).as_posix()
            return self._track_from_local_file(
                candidate, rel, requester_id=requester_id, requester_name=requester_name
            )

        term_lower = term.lower()
        for file_path in sorted(self._local_dir.rglob("*")):
            if (
                file_path.is_file()
                and file_path.suffix.lower() in ALLOWED_AUDIO_EXTENSIONS
                and file_path.resolve().is_relative_to(self._local_dir)
                and term_lower in file_path.stem.lower()
            ):
                rel = file_path.resolve().relative_to(self._local_dir).as_posix()
                return self._track_from_local_file(
                    file_path, rel, requester_id=requester_id, requester_name=requester_name
                )

        raise TrackNotFoundError(f"File audio lokal `{term}` tidak ditemukan.")

    @staticmethod
    def _track_from_local_file(
        file_path: Path,
        rel_id: str,
        *,
        requester_id: int,
        requester_name: str,
    ) -> Track:
        return Track(
            title=file_path.stem,
            artist="Local Library",
            duration_seconds=None,
            provider_name="direct",
            provider_track_id=f"local:{rel_id}",
            provider_page_url=None,
            artwork_url=None,
            requester_id=requester_id,
            requester_name=requester_name,
            metadata={"source_kind": "local"},
        )

    async def resolve_stream(self, track: Track) -> ResolvedStream:
        tid = track.provider_track_id
        if tid.startswith("local:"):
            if self._local_dir is None:
                raise TrackNotFoundError("Folder audio lokal tidak aktif.")
            rel = tid[6:]
            resolved = (self._local_dir / rel).resolve()
            if (
                not resolved.is_relative_to(self._local_dir)
                or not resolved.is_file()
                or resolved.suffix.lower() not in ALLOWED_AUDIO_EXTENSIONS
            ):
                raise TrackNotFoundError(f"File audio lokal `{track.title}` tidak ditemukan.")
            return ResolvedStream(
                stream_source=str(resolved),
                is_local_file=True,
                before_options="",
                options="-vn",
            )

        if is_url(tid):
            host = (urlparse(tid).hostname or "").lower()
            if not host or not self._is_allowed_domain(host):
                raise UnsupportedSourceError("Domain stream audio tersebut sudah tidak diizinkan.")
            return ResolvedStream(stream_source=tid, is_local_file=False)

        raise TrackNotFoundError(f"Sumber audio `{track.title}` tidak valid.")

    async def get_recommendations(self, seed_track: Track, *, limit: int = 5) -> list[Track]:
        if self._local_dir is None or not self._local_dir.is_dir():
            return []
        results: list[Track] = []
        for file_path in sorted(self._local_dir.rglob("*")):
            if (
                file_path.is_file()
                and file_path.suffix.lower() in ALLOWED_AUDIO_EXTENSIONS
                and file_path.resolve().is_relative_to(self._local_dir)
            ):
                rel = file_path.resolve().relative_to(self._local_dir).as_posix()
                candidate = self._track_from_local_file(
                    file_path, rel, requester_id=0, requester_name="Autoplay"
                )
                if candidate.dedup_key != seed_track.dedup_key:
                    results.append(candidate)
                if len(results) >= limit:
                    break
        return results
