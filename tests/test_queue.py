from __future__ import annotations

import pytest

from music.queue import GuildMusicQueue, QueueFullError
from tests.conftest import make_track


def test_queue_fifo_ordering_and_capacity() -> None:
    q = GuildMusicQueue(max_queue_size=3, max_history_size=2)
    t1, t2, t3, t4 = make_track(1), make_track(2), make_track(3), make_track(4)

    assert q.enqueue(t1) == 1
    assert q.enqueue(t2) == 2
    assert q.enqueue(t3) == 3

    with pytest.raises(QueueFullError):
        q.enqueue(t4)

    assert q.peek_next() == t1
    assert q.pop_next() == t1
    assert q.pop_next() == t2
    assert q.pop_next() == t3
    assert q.pop_next() is None


def test_queue_bounded_history_and_dedup_keys() -> None:
    q = GuildMusicQueue(max_queue_size=10, max_history_size=2)
    t1, t2, t3, t4, t5 = (make_track(i) for i in range(1, 6))

    q.record_history(t1)
    q.record_history(t2)
    q.record_history(t3)

    # Oldest (t1) trimmed when max_history_size=2
    assert [t.provider_track_id for t in q.history] == ["tid-2", "tid-3"]

    q.enqueue(t4)
    keys = q.known_dedup_keys(current_track=t5)
    assert keys == {"mock:tid-2", "mock:tid-3", "mock:tid-4", "mock:tid-5"}


def test_queue_pagination() -> None:
    tracks = [make_track(i) for i in range(1, 13)]
    q = GuildMusicQueue(initial_queue=tracks, max_queue_size=20)

    page1, p1, total = q.get_page(1, per_page=5)
    assert p1 == 1
    assert total == 3
    assert len(page1) == 5
    assert page1[0][0] == 1 and page1[0][1].title == "Track 1"

    page3, p3, _ = q.get_page(99, per_page=5)
    assert p3 == 3
    assert len(page3) == 2
    assert page3[0][0] == 11
