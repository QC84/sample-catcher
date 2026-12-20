"""Ring buffer tests: the place where off-by-one bugs hide.

Trick used throughout: we write frames whose value is their own number
(0, 1, 2, ...), so after a snapshot we can check *which* frames we got and
in which order, just by reading the values.
"""

import numpy as np

from scatch.ringbuffer import RingBuffer


def numbered(start: int, count: int, channels: int = 2) -> np.ndarray:
    """Frames start..start+count-1, each channel holding the frame number."""
    col = np.arange(start, start + count, dtype=np.float32).reshape(-1, 1)
    return np.repeat(col, channels, axis=1)


def values(snapshot: np.ndarray) -> list[int]:
    return snapshot[:, 0].astype(int).tolist()


def test_empty_buffer_gives_empty_snapshot():
    rb = RingBuffer(8, 2)
    assert rb.snapshot().shape == (0, 2)


def test_partial_fill_returns_only_written_frames():
    rb = RingBuffer(8, 2)
    rb.write(numbered(0, 3))
    assert values(rb.snapshot()) == [0, 1, 2]


def test_exact_fill():
    rb = RingBuffer(8, 2)
    rb.write(numbered(0, 8))
    assert values(rb.snapshot()) == list(range(8))


def test_wrap_around_keeps_newest_in_order():
    rb = RingBuffer(8, 2)
    rb.write(numbered(0, 6))
    rb.write(numbered(6, 4))  # 10 frames total: 0 and 1 are overwritten
    assert values(rb.snapshot()) == list(range(2, 10))


def test_many_small_writes():
    rb = RingBuffer(8, 2)
    for i in range(25):
        rb.write(numbered(i, 1))
    assert values(rb.snapshot()) == list(range(17, 25))


def test_write_larger_than_capacity_keeps_tail():
    rb = RingBuffer(8, 2)
    rb.write(numbered(0, 20))
    assert values(rb.snapshot()) == list(range(12, 20))


def test_snapshot_is_a_copy():
    rb = RingBuffer(4, 2)
    rb.write(numbered(0, 4))
    snap = rb.snapshot()
    rb.write(numbered(4, 4))  # overwrite everything
    assert values(snap) == [0, 1, 2, 3]  # the frozen copy didn't change


def test_exact_capacity_write_when_head_is_not_at_zero():
    rb = RingBuffer(8, 2)
    rb.write(numbered(0, 3))
    rb.write(numbered(3, 8))  # exactly one full buffer, starting mid-array
    assert values(rb.snapshot()) == list(range(3, 11))


def test_oversized_write_when_head_is_not_at_zero():
    rb = RingBuffer(8, 2)
    rb.write(numbered(0, 5))
    rb.write(numbered(5, 20))
    assert values(rb.snapshot()) == list(range(17, 25))


def test_capacity_one():
    rb = RingBuffer(1, 2)
    rb.write(numbered(0, 3))
    rb.write(numbered(3, 1))
    assert values(rb.snapshot()) == [3]
