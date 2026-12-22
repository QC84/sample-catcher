"""Daemon tests without real audio.

We build a Daemon but never call start_capture(), so `parec` never runs.
Instead we push a synthetic sine wave straight into its ring buffer.
"""

import os
import socket
import threading
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from scatch import daemon, ipc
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

def test_status_reports_fill_and_peaks():
    d = Daemon(2.0, RATE, 2, ipc.runtime_dir(), "flac", "unused")
    t = np.arange(RATE // 2) / RATE                     # half a second
    sine = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    frames = np.column_stack([sine, 0.25 * sine])       # R quieter than L
    d.buffer.write(frames)
    d.feed_envelope(frames)

    st = d.status()
    assert st["filled_s"] == 0.5 and st["capacity_s"] == 2.0
    assert st["marker_db"] == pytest.approx([-6.02, -18.06], abs=0.02)
    assert st["level_db"] == pytest.approx([-6.02, -18.06], abs=1)  # already falling
    assert st["peak_window"] == pytest.approx(0.5, abs=1e-3)
    assert st["clip"] is False
    assert st["silent_s"] < 1


def test_meter_rises_at_once_then_falls_steadily():
    # One block at 0 dBFS on the left, -20 dBFS on the right.
    hit = np.array([[1.0, 0.1]], dtype=np.float32)
    for since, level, marker in [
        (0.0, 0, 0),
        (0.5, -10, 0),      # the bar falls 20 dB per second, the marker waits...
        (0.75, -15, 0),
        (1.75, -35, -20),   # ...0.75 s, then falls at the same speed
    ]:
        got_level, got_marker = daemon.meter_levels(hit, since)
        assert got_level == pytest.approx([level, level - 20], abs=0.01)
        assert got_marker == pytest.approx([marker, marker - 20], abs=0.01)


def test_meter_does_not_jump_when_audio_arrives():
    # 50 ms after a hit, two silent blocks (50 ms) arrive: same level.
    hit = np.ones((1, 2), dtype=np.float32)
    longer = np.concatenate((hit, np.zeros((2, 2), dtype=np.float32)))
    before, after = daemon.meter_levels(hit, 0.05), daemon.meter_levels(longer, 0.0)
    assert before[0] == pytest.approx(after[0]) and before[1] == pytest.approx(after[1])


def test_meter_shows_the_louder_of_old_and_new():
    # A quiet hit right after a loud one doesn't pull the bar down.
    env = np.array([[1.0, 1.0], [0.01, 0.01]], dtype=np.float32)
    assert daemon.meter_levels(env, 0.0)[0] == pytest.approx([-0.5, -0.5], abs=0.01)


def test_meter_empties_when_audio_stops_coming(monkeypatch):
    d = Daemon(1.0, RATE, 2, ipc.runtime_dir(), "flac", "unused")
    assert max(d.status()["level_db"]) <= -60            # nothing heard yet
    d.feed_envelope(np.full((d.block, 2), 1.0, dtype=np.float32))
    later = time.monotonic() + 4
    monkeypatch.setattr(time, "monotonic", lambda: later)
    st = d.status()
    assert max(st["level_db"] + st["marker_db"]) <= -60


def test_silence_is_timed(monkeypatch):
    d = Daemon(1.0, RATE, 2, ipc.runtime_dir(), "flac", "unused")
    d.feed_envelope(np.full((d.block, 2), 0.0005, dtype=np.float32))  # -66 dBFS
    later = time.monotonic() + 7
    monkeypatch.setattr(time, "monotonic", lambda: later)
    assert d.status()["silent_s"] >= 7


def test_envelope_keeps_partial_blocks():
    d = Daemon(1.0, RATE, 2, ipc.runtime_dir(), "flac", "unused")
    d.feed_envelope(np.full((d.block - 1, 2), 0.1, dtype=np.float32))
    assert len(d.envelope) == 0                         # not a full block yet
    d.feed_envelope(np.full((1, 2), 0.1, dtype=np.float32))
    assert len(d.envelope) == 1


def test_clip_flag():
    d = Daemon(1.0, RATE, 2, ipc.runtime_dir(), "flac", "unused")
    d.feed_envelope(np.full((d.block, 2), 1.2, dtype=np.float32))
    assert d.status()["clip"] is True


def test_saved_updates_count():
    d = Daemon(1.0, RATE, 2, ipc.runtime_dir(), "flac", "unused")
    d.handle({"cmd": "saved", "path": "/x/kick.flac"})
    st = d.status()
    assert st["saves"] == 1 and st["last_file"] == "/x/kick.flac"


# ---- server robustness (a client must never be able to kill the daemon) ----

def start_server(d: Daemon) -> threading.Thread:
    server = threading.Thread(target=d.serve, daemon=True)
    server.start()
    # Wait until it really answers. The socket *file* appears at bind(),
    # slightly before listen(): connecting in between is refused.
    for _ in range(50):
        if ipc.daemon_running():
            break
        time.sleep(0.05)
    return server


def stop_server(d: Daemon, server: threading.Thread) -> None:
    assert ipc.request({"cmd": "stop"}) == {"ok": True}
    server.join(timeout=5)
    assert not server.is_alive()


def raw_send(message: bytes) -> socket.socket:
    """Connect and send bytes, without waiting for the reply."""
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.connect(str(ipc.socket_path()))
    conn.sendall(message)
    return conn


def test_client_hanging_up_early_does_not_kill_daemon(monkeypatch):
    d = make_daemon("flac")
    answered = threading.Event()

    def slow_status():
        time.sleep(0.3)        # like a long save: the client gives up first
        answered.set()
        return {"ok": True}
    monkeypatch.setattr(d, "status", slow_status)
    server = start_server(d)

    raw_send(b'{"cmd": "status"}\n').close()   # ask, then hang up at once
    assert answered.wait(2)
    time.sleep(0.1)                            # the failed reply happens here
    assert ipc.request({"cmd": "ping"}) == {"ok": True}   # still alive
    stop_server(d, server)


def test_ping_answered_during_a_long_save(monkeypatch):
    d = make_daemon("flac")
    release = threading.Event()
    real_snapshot = d._snapshot_to_temp

    def slow_snapshot():
        release.wait(5)        # "encoding" until the test says so
        return real_snapshot()
    monkeypatch.setattr(d, "_snapshot_to_temp", slow_snapshot)
    server = start_server(d)

    saver = raw_send(b'{"cmd": "save"}\n')
    time.sleep(0.1)
    assert ipc.request({"cmd": "ping"}, timeout=1) == {"ok": True}
    # A second save is refused while the first holds its copy of the buffer.
    second = ipc.request({"cmd": "save"}, timeout=1)
    assert second == {"ok": False, "error": "another save is still in progress"}

    release.set()
    saver.settimeout(5)
    assert ipc.recv_line(saver)["ok"]
    saver.close()
    stop_server(d, server)


def test_silent_client_does_not_block_others(monkeypatch):
    monkeypatch.setattr(daemon, "CLIENT_TIMEOUT_S", 0.2)
    d = make_daemon("flac")
    server = start_server(d)
    silent = raw_send(b"")                     # connects, never sends
    assert ipc.request({"cmd": "ping"}, timeout=1) == {"ok": True}
    stop_server(d, server)
    silent.close()


def test_snapshot_of_a_vanished_client_is_deleted(monkeypatch):
    d = make_daemon("flac")
    paths = []
    real_snapshot = d._snapshot_to_temp

    def slow_snapshot():
        time.sleep(0.3)        # the client hangs up meanwhile
        reply = real_snapshot()
        paths.append(reply["path"])
        return reply
    monkeypatch.setattr(d, "_snapshot_to_temp", slow_snapshot)
    server = start_server(d)

    raw_send(b'{"cmd": "save"}\n').close()
    for _ in range(40):                        # wait for the reply attempt
        if paths and not Path(paths[0]).exists():
            break
        time.sleep(0.05)
    assert paths and not Path(paths[0]).exists()  # no orphan .partial file
    stop_server(d, server)


# ---- temp files of saves ---------------------------------------------------

def test_two_saves_in_the_same_second_get_different_files():
    d = make_daemon("flac")
    first, second = d.snapshot_to_temp(), d.snapshot_to_temp()
    assert first["path"] != second["path"]   # even within the same second


def test_failed_encoding_leaves_no_partial_file(monkeypatch):
    d = make_daemon("flac")

    def half_write(path, *args, **kwargs):
        Path(path).write_bytes(b"half a file")
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(sf, "write", half_write)
    with pytest.raises(OSError):
        d.snapshot_to_temp()
    assert list(d.out_dir.glob(daemon.PARTIAL_GLOB)) == []


def test_old_partials_are_cleaned_at_start():
    d = make_daemon("flac")
    old = d.out_dir / ".scatch-20200101-000000-dead.partial.flac"
    fresh = d.out_dir / ".scatch-20261220-210000-beef.partial.flac"
    sample = d.out_dir / "kick.flac"
    for f in (old, fresh, sample):
        f.write_bytes(b"x")
    two_hours_ago = time.time() - 7200
    os.utime(old, (two_hours_ago, two_hours_ago))
    os.utime(sample, (two_hours_ago, two_hours_ago))

    d.clean_old_partials()
    assert not old.exists()
    assert fresh.exists()       # may belong to a dialog open right now
    assert sample.exists()      # real samples are never touched


# ---- RAM at save time, copy duration --------------------------------------

def test_save_refused_when_ram_is_short(monkeypatch):
    d = make_daemon("flac")
    monkeypatch.setattr(daemon, "available_ram", lambda: 50 * 1024**2)   # 50 MB
    reply = d.snapshot_to_temp()
    assert reply["ok"] is False
    assert "not enough free RAM" in reply["error"]
    assert list(d.out_dir.glob(daemon.PARTIAL_GLOB)) == []


def test_save_goes_ahead_when_ram_is_unknown(monkeypatch):
    monkeypatch.setattr(daemon, "available_ram", lambda: None)
    assert make_daemon("flac").snapshot_to_temp()["ok"]


def test_copy_duration_is_logged(capsys):
    make_daemon("flac").snapshot_to_temp()
    assert "froze 0.5s of audio in" in capsys.readouterr().out
