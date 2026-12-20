"""Daemon tests without real audio.

We build a Daemon but never call start_capture(), so `parec` never runs.
Instead we push a synthetic sine wave straight into its ring buffer.
"""

import threading
import time

import numpy as np
import pytest
import soundfile as sf

from scatch import ipc
from scatch.daemon import Daemon

RATE = 48000


@pytest.fixture(autouse=True)
def private_runtime_dir(tmp_path, monkeypatch):
    # Point $XDG_RUNTIME_DIR at a temp folder so tests never touch the real
    # socket of a scatch you might have running.
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))


def make_daemon(fmt: str, seconds: float = 1.0) -> Daemon:
    d = Daemon(seconds=seconds, rate=RATE, channels=2,
               out_dir=ipc.runtime_dir(), fmt=fmt, source="unused")
    t = np.arange(int(0.5 * RATE)) / RATE              # half a second
    sine = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    d.buffer.write(np.column_stack([sine, sine]))       # stereo
    return d


@pytest.mark.parametrize("fmt", ["flac", "wav"])
def test_snapshot_writes_readable_file(fmt):
    reply = make_daemon(fmt).snapshot_to_temp()
    assert reply["ok"]
    assert reply["path"].endswith(f".{fmt}")

    data, rate = sf.read(reply["path"])
    assert rate == RATE
    assert data.shape == (RATE // 2, 2)
    # 24-bit encoding is lossy only by ~1e-7, far below anything audible.
    assert abs(data.max() - 0.5) < 1e-3


def test_empty_buffer_is_an_error():
    d = Daemon(1.0, RATE, 2, ipc.runtime_dir(), "flac", "unused")
    assert d.snapshot_to_temp() == {"ok": False, "error": "buffer is empty"}


def test_ipc_round_trip():
    d = make_daemon("flac")
    server = threading.Thread(target=d.serve, daemon=True)
    server.start()
    # Wait for the socket to appear before talking to it.
    for _ in range(50):
        if ipc.daemon_running():
            break
        threading.Event().wait(0.1)

    assert ipc.request({"cmd": "ping"}) == {"ok": True}
    assert ipc.request({"cmd": "save"})["ok"]
    assert ipc.request({"cmd": "nope"})["ok"] is False
    assert ipc.request({"cmd": "stop"}) == {"ok": True}

    server.join(timeout=5)
    assert not server.is_alive()
    assert not ipc.socket_path().exists()  # cleaned up on exit


# ---- status (used by `scatch monitor`) ------------------------------------

def test_status_reports_fill_peaks_and_activity():
    d = Daemon(2.0, RATE, 2, ipc.runtime_dir(), "flac", "unused")
    t = np.arange(RATE // 2) / RATE                     # half a second
    sine = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    frames = np.column_stack([sine, 0.25 * sine])       # R quieter than L
    d.buffer.write(frames)
    d.feed_envelope(frames)

    st = d.status(width=60)
    assert st["filled_s"] == 0.5 and st["capacity_s"] == 2.0
    assert st["peak"][0] == pytest.approx(0.5, abs=1e-3)
    assert st["peak"][1] == pytest.approx(0.125, abs=1e-3)
    assert st["peak_window"] == pytest.approx(0.5, abs=1e-3)
    assert st["clip"] is False
    assert st["silent_s"] < 1
    activity = st["activity"]
    assert len(activity) == 60                          # one column per second
    # Only the last half second has sound: everything before is silent.
    assert max(activity[:-1]) == 0 and activity[-1] > 0.4


def test_silence_is_timed(monkeypatch):
    d = Daemon(1.0, RATE, 2, ipc.runtime_dir(), "flac", "unused")
    d.feed_envelope(np.full((d.block, 2), 0.0005, dtype=np.float32))  # -66 dBFS
    later = time.monotonic() + 7
    monkeypatch.setattr(time, "monotonic", lambda: later)
    assert d.status(10)["silent_s"] >= 7


def test_envelope_keeps_partial_blocks():
    d = Daemon(1.0, RATE, 2, ipc.runtime_dir(), "flac", "unused")
    d.feed_envelope(np.full((d.block - 1, 2), 0.1, dtype=np.float32))
    assert len(d.envelope) == 0                         # not a full block yet
    d.feed_envelope(np.full((1, 2), 0.1, dtype=np.float32))
    assert len(d.envelope) == 1


def test_clip_flag():
    d = Daemon(1.0, RATE, 2, ipc.runtime_dir(), "flac", "unused")
    d.feed_envelope(np.full((d.block, 2), 1.2, dtype=np.float32))
    assert d.status(10)["clip"] is True


def test_saved_updates_count():
    d = Daemon(1.0, RATE, 2, ipc.runtime_dir(), "flac", "unused")
    d.handle({"cmd": "saved", "path": "/x/kick.flac"})
    st = d.status(10)
    assert st["saves"] == 1 and st["last_file"] == "/x/kick.flac"
