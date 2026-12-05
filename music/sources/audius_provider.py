from __future__ import annotations

import logging
import time
from typing import Any
from urllib.parse import urlparse

import aiohttp

from music.models import SafeMetadataValue, Track
from music.sources.base import (
    AudioSourceAdapter,
    ProviderUnavailableError,
    ResolvedStream,
    SourceError,
    TrackNotFoundError,
    is_url,
)

logger = logging.getLogger(__name__)


class AudiusProvider(AudioSourceAdapter):
    """Official Audius REST API v1 provider for permitted search, streaming, and autoplay."""

    def __init__(
        self,
        *,
        app_name: str = "YukaDiscordCompanion",
        discovery_url: str = "https://api.audius.co",
        session: aiohttp.ClientSession | None = None,
        request_timeout: float = 12.0,
    ) -> None:
        self._app_name = app_name
        self._discovery_url = discovery_url.rstrip("/")
        self._external_session = session is not None
        self._session = session
        self._timeout = aiohttp.ClientTimeout(total=request_timeout)
        self._hosts: list[str] = []
        self._hosts_fetched_at: float = 0.0

    @property
    def provider_name(self) -> str:
        return "audius"

    def can_handle_query(self, query: str) -> bool:
        cleaned = query.strip()
        if not cleaned:
            return False
        if is_url(cleaned):
            host = (urlparse(cleaned).hostname or "").lower()
            return host == "audius.co" or host.endswith(".audius.co")
        if cleaned.lower().startswith("local:"):
            return False
        return True

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
            self._external_session = False
        return self._session

    async def _get_discovery_hosts(self, *, force_refresh: bool = False) -> list[str]:
        now = time.monotonic()
        if not force_refresh and self._hosts and (now - self._hosts_fetched_at) < 900.0:
            return self._hosts

        session = await self._get_session()
        try:
            async with session.get(self._discovery_url) as resp:
                if resp.status >= 400:
                    raise ProviderUnavailableError(
                        f"Audius discovery gagal merespons (HTTP {resp.status})."
                    )
                payload = await resp.json()
        except aiohttp.ClientError as exc:
            if self._hosts:
                return self._hosts
            raise ProviderUnavailableError(
                "Tidak bisa menghubungi jaringan Audius saat ini."
            ) from exc

        raw_hosts = payload.get("data") if isinstance(payload, dict) else None
        hosts = [
            str(h).rstrip("/")
            for h in (raw_hosts or [])
            if isinstance(h, str) and h.startswith("https://")
        ]
        if not hosts:
            hosts = [self._discovery_url]
        self._hosts = hosts
        self._hosts_fetched_at = now
        return self._hosts

    async def _request_json(
        self, path: str, *, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        hosts = await self._get_discovery_hosts()
        session = await self._get_session()
        query_params = dict(params or {})
        query_params["app_name"] = self._app_name

        last_err: Exception | None = None
        for host in hosts[:3]:
            url = f"{host}{path}"
            try:
                async with session.get(url, params=query_params) as resp:
                    if resp.status == 404:
                        raise TrackNotFoundError("Lagu tidak ditemukan di Audius.")
                    if resp.status >= 500:
                        last_err = ProviderUnavailableError(
                            f"Node Audius mengembalikan HTTP {resp.status}."
                        )
                        continue
                    if resp.status >= 400:
                        raise ProviderUnavailableError(
                            f"Permintaan ke Audius ditolak (HTTP {resp.status})."
                        )
                    data = await resp.json()
                    if isinstance(data, dict):
                        return data
            except (aiohttp.ClientError, TimeoutError) as exc:
                last_err = exc
                continue

        raise ProviderUnavailableError(
            "Layanan Audius sedang sibuk atau tidak dapat dijangkau. Coba lagi sebentar ya!"
        ) from last_err

    def _parse_track(
        self,
        raw: dict[str, Any],
        *,
        requester_id: int,
        requester_name: str,
    ) -> Track | None:
        track_id = str(raw.get("id") or "").strip()
        title = str(raw.get("title") or "").strip()
        if not track_id or not title:
            return None
        if raw.get("is_delete") is True or raw.get("is_streamable") is False:
            return None

        raw_user = raw.get("user")
        user_obj: dict[str, Any] = raw_user if isinstance(raw_user, dict) else {}
        artist = str(user_obj.get("name") or user_obj.get("handle") or "Unknown Artist")

        duration_raw = raw.get("duration")
        duration_seconds = (
            int(duration_raw)
            if isinstance(duration_raw, (int, float)) and duration_raw > 0
            else None
        )

        artwork_url: str | None = None
        artwork_obj = raw.get("artwork")
        if isinstance(artwork_obj, dict):
            for size_key in ("480x480", "1000x1000", "150x150"):
                candidate = artwork_obj.get(size_key)
                if isinstance(candidate, str) and candidate.startswith("https://"):
                    artwork_url = candidate
                    break

        permalink = str(raw.get("permalink") or "").strip()
        if permalink:
            if permalink.startswith("http://") or permalink.startswith("https://"):
                page_url = permalink
            else:
                page_url = f"https://audius.co/{permalink.lstrip('/')}"
        else:
            page_url = None

        safe_meta: dict[str, SafeMetadataValue] = {}
        genre = raw.get("genre")
        if isinstance(genre, str) and genre.strip():
            safe_meta["genre"] = genre.strip()

        return Track(
            title=title,
            artist=artist,
            duration_seconds=duration_seconds,
            provider_name=self.provider_name,
            provider_track_id=track_id,
            provider_page_url=page_url,
            artwork_url=artwork_url,
            requester_id=requester_id,
            requester_name=requester_name,
            metadata=safe_meta,
        )

    async def resolve_query(
        self,
        query: str,
        *,
        requester_id: int,
        requester_name: str,
    ) -> Track:
        cleaned = query.strip()
        if is_url(cleaned):
            payload = await self._request_json("/v1/resolve", params={"url": cleaned})
            data = payload.get("data")
            if isinstance(data, list) and data:
                data = data[0]
            if not isinstance(data, dict):
                raise TrackNotFoundError("Link Audius tersebut tidak berisi lagu yang valid.")
            track = self._parse_track(
                data, requester_id=requester_id, requester_name=requester_name
            )
            if track is None:
                raise TrackNotFoundError("Lagu Audius tersebut tidak tersedia untuk diputar.")
            return track

        payload = await self._request_json("/v1/tracks/search", params={"query": cleaned})
        items = payload.get("data")
        if not isinstance(items, list) or not items:
            raise TrackNotFoundError(f"Tidak ditemukan lagu di Audius untuk `{cleaned}`.")

        for raw in items:
            if isinstance(raw, dict):
                track = self._parse_track(
                    raw, requester_id=requester_id, requester_name=requester_name
                )
                if track is not None:
                    return track

        raise TrackNotFoundError(
            f"Lagu `{cleaned}` ditemukan tetapi tidak dapat di-stream saat ini."
        )

    async def resolve_stream(self, track: Track) -> ResolvedStream:
        """Resolves a fresh signed/redirected stream URL on every playback/resume."""
        hosts = await self._get_discovery_hosts()
        session = await self._get_session()

        last_err: Exception | None = None
        for host in hosts[:3]:
            endpoint = f"{host}/v1/tracks/{track.provider_track_id}/stream"
            try:
                async with session.get(
                    endpoint,
                    params={"app_name": self._app_name},
                    allow_redirects=False,
                ) as resp:
                    if resp.status in {301, 302, 303, 307, 308}:
                        location = resp.headers.get("Location", "").strip()
                        if location.startswith("https://") or location.startswith("http://"):
                            return ResolvedStream(stream_source=location)
                    if resp.status == 200:
                        return ResolvedStream(stream_source=f"{endpoint}?app_name={self._app_name}")
                    if resp.status == 404:
                        raise TrackNotFoundError(
                            f"Stream untuk `{track.title}` sudah tidak tersedia di Audius."
                        )
                    last_err = ProviderUnavailableError(
                        f"Stream Audius mengembalikan HTTP {resp.status}."
                    )
            except (aiohttp.ClientError, TimeoutError) as exc:
                last_err = exc
                continue

        raise ProviderUnavailableError(
            f"Gagal mengambil stream segar untuk `{track.title}`."
        ) from last_err

    async def get_recommendations(self, seed_track: Track, *, limit: int = 5) -> list[Track]:
        recommendations: list[Track] = []
        genre = seed_track.metadata.get("genre")

        # 1. Search by artist or genre on official /v1/tracks/search for closely related tracks
        query_seed = (
            f"{seed_track.artist} {genre}"
            if isinstance(genre, str) and genre
            else seed_track.artist
        )
        try:
            search_payload = await self._request_json(
                "/v1/tracks/search",
                params={"query": query_seed},
            )
            items = search_payload.get("data")
            if isinstance(items, list):
                for raw in items:
                    if isinstance(raw, dict):
                        parsed = self._parse_track(
                            raw,
                            requester_id=0,
                            requester_name="Autoplay",
                        )
                        if (
                            parsed is not None
                            and parsed.provider_track_id != seed_track.provider_track_id
                        ):
                            recommendations.append(parsed)
                        if len(recommendations) >= limit:
                            return recommendations[:limit]
        except SourceError as exc:
            logger.debug("Audius related search lookup skipped: %s", exc)

        # 2. Fallback: same-genre trending on /v1/tracks/trending
        params: dict[str, Any] = {"limit": max(1, min(20, limit))}
        if isinstance(genre, str) and genre:
            params["genre"] = genre
        try:
            trending_payload = await self._request_json("/v1/tracks/trending", params=params)
            items = trending_payload.get("data")
            if isinstance(items, list):
                for raw in items:
                    if isinstance(raw, dict):
                        parsed = self._parse_track(
                            raw,
                            requester_id=0,
                            requester_name="Autoplay",
                        )
                        if (
                            parsed is not None
                            and parsed.provider_track_id != seed_track.provider_track_id
                        ):
                            recommendations.append(parsed)
                        if len(recommendations) >= limit:
                            break
        except SourceError as exc:
            logger.warning("Audius trending fallback failed: %s", exc)

        return recommendations[:limit]

    async def close(self) -> None:
        if not self._external_session and self._session is not None and not self._session.closed:
            await self._session.close()
