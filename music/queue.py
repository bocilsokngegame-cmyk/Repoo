from __future__ import annotations

import math

from music.models import Track


class QueueFullError(Exception):
    """Raised when adding a track would exceed the guild's maximum queue capacity."""

    def __init__(self, max_size: int) -> None:
        super().__init__(f"Antrean penuh (maksimal {max_size} lagu).")
        self.max_size = max_size
        self.user_message = f"Antrean sudah penuh (maksimal {max_size} lagu)."


class GuildMusicQueue:
    """Ordered per-guild track queue and bounded recent playback history."""

    def __init__(
        self,
        *,
        initial_queue: list[Track] | None = None,
        initial_history: list[Track] | None = None,
        max_queue_size: int = 200,
        max_history_size: int = 50,
    ) -> None:
        self._max_queue_size = max(1, max_queue_size)
        self._max_history_size = max(1, max_history_size)
        self._items: list[Track] = list(initial_queue or [])[: self._max_queue_size]
        self._history: list[Track] = list(initial_history or [])[-self._max_history_size :]

    @property
    def items(self) -> list[Track]:
        return list(self._items)

    @property
    def history(self) -> list[Track]:
        return list(self._history)

    def __len__(self) -> int:
        return len(self._items)

    def enqueue(self, track: Track) -> int:
        if len(self._items) >= self._max_queue_size:
            raise QueueFullError(self._max_queue_size)
        self._items.append(track)
        return len(self._items)

    def enqueue_many(self, tracks: list[Track]) -> list[Track]:
        added: list[Track] = []
        for track in tracks:
            if len(self._items) >= self._max_queue_size:
                break
            self._items.append(track)
            added.append(track)
        return added

    def enqueue_front(self, track: Track) -> None:
        if len(self._items) >= self._max_queue_size:
            self._items.pop()
        self._items.insert(0, track)

    def pop_next(self) -> Track | None:
        if not self._items:
            return None
        return self._items.pop(0)

    def peek_next(self) -> Track | None:
        return self._items[0] if self._items else None

    def clear(self) -> int:
        count = len(self._items)
        self._items.clear()
        return count

    def record_history(self, track: Track) -> None:
        self._history.append(track)
        if len(self._history) > self._max_history_size:
            excess = len(self._history) - self._max_history_size
            del self._history[:excess]

    def known_dedup_keys(self, current_track: Track | None = None) -> set[str]:
        keys = {t.dedup_key for t in self._items}
        keys.update(t.dedup_key for t in self._history)
        if current_track is not None:
            keys.add(current_track.dedup_key)
        return keys

    def get_page(
        self, page: int = 1, *, per_page: int = 10
    ) -> tuple[list[tuple[int, Track]], int, int]:
        total = len(self._items)
        if total == 0:
            return [], 1, 1
        total_pages = max(1, math.ceil(total / per_page))
        clamped_page = max(1, min(page, total_pages))
        start = (clamped_page - 1) * per_page
        end = start + per_page
        sliced = [(idx + 1, self._items[idx]) for idx in range(start, min(end, total))]
        return sliced, clamped_page, total_pages
