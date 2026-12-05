from __future__ import annotations

import logging

from music.models import Track
from music.sources.base import AudioSourceAdapter, SourceError

logger = logging.getLogger(__name__)


class AutoplayEngine:
    """Fetches and deduplicates permitted track recommendations when manual queue empties."""

    def __init__(
        self,
        provider: AudioSourceAdapter,
        *,
        batch_size: int = 3,
    ) -> None:
        self._provider = provider
        self._batch_size = max(1, min(10, batch_size))

    async def get_next_batch(
        self,
        *,
        seed_track: Track | None,
        history: list[Track],
        excluded_keys: set[str],
    ) -> list[Track]:
        seed = seed_track or (history[-1] if history else None)
        if seed is None:
            return []

        fetch_limit = max(self._batch_size * 4, 10)
        try:
            candidates = await self._provider.get_recommendations(seed, limit=fetch_limit)
        except SourceError as exc:
            logger.warning(
                "Autoplay recommendation lookup failed for %s: %s",
                seed.dedup_key,
                exc,
            )
            return []
        except Exception:
            logger.exception(
                "Unexpected error fetching autoplay recommendations for %s",
                seed.dedup_key,
            )
            return []

        seen = set(excluded_keys)
        seen.add(seed.dedup_key)
        accepted: list[Track] = []

        for track in candidates:
            if not track.title.strip() or not track.provider_track_id.strip():
                continue
            key = track.dedup_key
            if key in seen:
                continue
            seen.add(key)
            accepted.append(track)
            if len(accepted) >= self._batch_size:
                break

        return accepted
