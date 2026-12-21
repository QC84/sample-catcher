"""A fixed-size audio ring buffer backed by a numpy array.

A ring buffer is a plain array plus a "write head". New audio is written at
the head, and when the head reaches the end it wraps back to 0, overwriting
the oldest audio. Memory use never grows: 2 minutes of stereo float32 audio
at 48 kHz is 2 * 60 * 48000 * 2 channels * 4 bytes ≈ 46 MB, forever.

    capacity = 8 frames, after writing frames A..J (10 frames):

        index:  0  1  2  3  4  5  6  7
        data:   I  J  C  D  E  F  G  H
                      ^ head (next write goes here = oldest frame)

    snapshot() returns data[head:] + data[:head] = C D E F G H I J (oldest → newest)
"""

import threading

import numpy as np


class RingBuffer:
    def __init__(self, capacity_frames: int, channels: int):
        if capacity_frames < 1:
            # With 0, write() would misbehave: frames[-0:] is the whole array.
            raise ValueError(f"capacity must be at least 1 frame, got {capacity_frames}")
        # One row per audio frame, one column per channel (left, right).
        self._data = np.zeros((capacity_frames, channels), dtype=np.float32)
        # For a big array, np.zeros only gets a *promise* of memory from
        # Linux: real RAM is handed over page by page, the first time each
        # page is written. The buffer would then take its RAM gradually as it
        # fills, maybe an hour later, when other apps may have used it (and
        # the out-of-memory killer would pick this, the biggest process).
        # Writing every page once now takes the RAM right away, while the
        # confirmation `scatch start` showed is still true.
        self._data.fill(0)
        self._capacity = capacity_frames
        self._head = 0          # where the next frame will be written
        self._filled = False    # becomes True once we've wrapped around once
        # The capture thread writes while the socket thread reads: a lock makes
        # sure a snapshot never sees a half-finished write.
        self._lock = threading.Lock()

    def write(self, frames: np.ndarray) -> None:
        """Append frames (shape: n x channels), overwriting the oldest audio."""
        n = len(frames)
        if n >= self._capacity:
            # More audio than fits: only the most recent `capacity` frames matter.
            frames = frames[-self._capacity:]
            n = self._capacity
        with self._lock:
            end = self._head + n
            if end <= self._capacity:
                # Fits without wrapping: one copy.
                self._data[self._head:end] = frames
            else:
                # Wraps: fill to the end of the array, put the rest at the start.
                first = self._capacity - self._head
                self._data[self._head:] = frames[:first]
                self._data[:n - first] = frames[first:]
                self._filled = True
            if end == self._capacity:
                self._filled = True
            self._head = end % self._capacity

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def nbytes(self) -> int:
        """RAM used by the samples (the array is allocated once, up front)."""
        return self._data.nbytes

    def __len__(self) -> int:
        """Number of valid frames: grows until full, then stays at capacity."""
        return self._capacity if self._filled else self._head

    def snapshot(self) -> np.ndarray:
        """Return a copy of the buffered audio in chronological order.

        This is the "freeze" moment of `scatch save`: it only copies memory,
        so it takes a few milliseconds even for several minutes of audio.
        """
        with self._lock:
            if not self._filled:
                # Not wrapped yet: the valid audio is simply 0..head.
                return self._data[:self._head].copy()
            # np.concatenate always returns a new array, so this is a copy.
            return np.concatenate((self._data[self._head:], self._data[:self._head]))
