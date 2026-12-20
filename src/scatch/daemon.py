"""The background process: capture loopback audio forever, answer socket commands.

Where does "loopback" audio come from?
    On Debian 13 the sound server is PipeWire, which also speaks the
    PulseAudio protocol (package pipewire-pulse). Every output device
    ("sink") has a matching "monitor" source that carries exactly what is
    being played. `@DEFAULT_MONITOR@` is a special name meaning "the monitor
    of whatever output is currently the default".

    We run `parec` (from pulseaudio-utils) to record that monitor and send
    raw samples to our stdin pipe.

    PipeWire turns parec's stream into a node in its graph. We name that
    node "scatch" (`--property=node.name=scatch`) so it is easy to find in
    qpwgraph, where you can add or remove links to record anything else. This is simpler and more reliable than
    asking PortAudio to find a monitor device, and works the same under
    X11 and Wayland, since audio has nothing to do with the display server.

Waveform data for `scatch monitor`:
    Copying a whole 1-hour buffer 10 times a second would be wasteful, so
    the capture thread also keeps an "envelope": the loudest sample of
    every 25 ms block, per channel, in a second, tiny ring buffer
    (1 hour = 144,000 blocks x 2 channels = 1.2 MB). The `status` command
    answers from that: current levels, how long it has been silent, the
    loudest peak of the last 10 s (gain check) and the last 60 s of activity.

Threads in this process:
    - capture thread: reads parec's output, writes into the RingBuffer
    - main thread:    accepts socket connections and handles commands
"""

import argparse
import os
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from . import ipc
from .ringbuffer import RingBuffer

BYTES_PER_SAMPLE = 4  # we ask parec for 32-bit floats ("float32le")
CHUNK_FRAMES = 1024   # frames read per loop: ~21 ms at 48 kHz
NODE_NAME = "scatch"  # the name qpwgraph shows
BLOCKS_PER_SECOND = 40  # envelope resolution: one peak per 25 ms,
                        # enough new data for `scatch monitor --fps 30`
CLIP_HOLD_S = 2.0       # keep the CLIP flag lit this long after a clip

# Sanity-check thresholds for `scatch monitor`. They are sent with every
# status reply, so the monitor displays exactly what is being applied.
THRESHOLDS = {
    "silence_dbfs": -60.0,  # below this counts as "nothing coming in"
    "silence_after_s": 5,   # ...for this long before warning
    "quiet_dbfs": -30.0,    # loudest peak of the window below this = too quiet
    "window_s": 10,         # gain check window
    "activity_s": 60,       # length of the activity line
}
SILENCE_PEAK = 10 ** (THRESHOLDS["silence_dbfs"] / 20)   # dBFS -> linear: 0.001


def parec_cmd(source: str, rate: int, channels: int) -> list[str]:
    """Build the parec command line (a pure function, so it is testable)."""
    return [
        "parec",
        f"--device={source}",
        "--format=float32le",
        f"--rate={rate}",
        f"--channels={channels}",
        "--raw",                  # no file header, just samples
        "--latency-msec=50",
        # Names shown in qpwgraph / pavucontrol instead of "parec".
        f"--client-name={NODE_NAME}",
        "--stream-name=rolling buffer",
        # --property sets a PipeWire node property on the stream.
        f"--property=node.name={NODE_NAME}",
    ]


def log(message: str) -> None:
    # stdout is redirected to a log file by `scatch start`, see cli.py.
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


class Daemon:
    def __init__(self, seconds: float, rate: int, channels: int,
                 out_dir: Path, fmt: str, source: str):
        self.rate = rate
        self.channels = channels
        self.out_dir = out_dir
        self.fmt = fmt
        self.source = source
        self.buffer = RingBuffer(int(seconds * rate), channels)
        self.running = True
        self.parec: subprocess.Popen | None = None
        # Envelope (see module docstring). `block` = frames per peak value.
        self.block = rate // BLOCKS_PER_SECOND
        # At least 60 s, so the activity line works even with a short buffer.
        env_seconds = max(seconds, THRESHOLDS["activity_s"])
        self.envelope = RingBuffer(int(env_seconds * BLOCKS_PER_SECOND), channels)
        self._pending = np.zeros((0, channels), dtype=np.float32)
        self.last_clip = float("-inf")   # time.monotonic() of the last clip
        self.last_signal = time.monotonic()  # ...of the last non-silent block
        self.saves = 0
        self.last_file: str | None = None

    # ---- capture -------------------------------------------------------

    def start_capture(self) -> None:
        cmd = parec_cmd(self.source, self.rate, self.channels)
        log("running: " + shlex.join(cmd))
        self.parec = subprocess.Popen(cmd, stdout=subprocess.PIPE)
        threading.Thread(target=self._capture_loop, daemon=True).start()

    def _capture_loop(self) -> None:
        bytes_per_frame = self.channels * BYTES_PER_SAMPLE
        stream = self.parec.stdout
        leftover = b""
        while self.running:
            data = stream.read1(CHUNK_FRAMES * bytes_per_frame)
            if not data:  # parec exited (e.g. sound server restarted)
                log("parec stopped producing audio; shutting down")
                self.shutdown()
                return
            data = leftover + data
            # A read may end mid-frame; keep the partial frame for next time.
            usable = len(data) - len(data) % bytes_per_frame
            leftover = data[usable:]
            # frombuffer reinterprets the bytes as floats without copying;
            # reshape turns the flat L R L R ... list into rows of [L, R].
            frames = np.frombuffer(data[:usable], dtype=np.float32)
            frames = frames.reshape(-1, self.channels)
            self.buffer.write(frames)
            self.feed_envelope(frames)

    def feed_envelope(self, frames: np.ndarray) -> None:
        """Store the peak of each complete 25 ms block; keep the remainder."""
        pending = np.concatenate((self._pending, frames))
        usable = len(pending) - len(pending) % self.block
        if usable:
            # (n_blocks, block, channels) -> loudest absolute value per block.
            peaks = np.abs(pending[:usable]).reshape(-1, self.block, self.channels).max(axis=1)
            self.envelope.write(peaks)
            # Float audio can go above 1.0 (0 dBFS); a file can't: that's a clip.
            if (peaks >= 1.0).any():
                self.last_clip = time.monotonic()
            if (peaks > SILENCE_PEAK).any():
                self.last_signal = time.monotonic()
        self._pending = pending[usable:]

    # ---- commands ------------------------------------------------------

    def handle(self, msg: dict) -> dict:
        cmd = msg.get("cmd")
        if cmd == "ping":
            return {"ok": True}
        if cmd == "save":
            return self.snapshot_to_temp()
        if cmd == "status":
            return self.status(int(msg.get("width", 60)))
        if cmd == "saved":  # sent by `scatch save` once the file is in place
            self.saves += 1
            self.last_file = msg.get("path")
            return {"ok": True}
        if cmd == "stop":
            self.shutdown()
            return {"ok": True}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    def status(self, width: int) -> dict:
        """Everything `scatch monitor` draws, cheap enough to ask 30x/second."""
        env = self.envelope.snapshot()                 # oldest -> newest
        loudest = env.max(axis=1) if len(env) else np.zeros(0, np.float32)
        # Level meters: loudest sample of the last ~100 ms (4 blocks).
        recent = env[-(BLOCKS_PER_SECOND // 10):]
        peak = recent.max(axis=0) if len(env) else np.zeros(self.channels)
        # Gain check: loudest peak over the last 10 s, L and R together.
        window = loudest[-THRESHOLDS["window_s"] * BLOCKS_PER_SECOND:]
        peak_window = float(window.max()) if len(window) else 0.0
        # Activity line: the last 60 s split into `width` columns, padded
        # with silence on the left until 60 s have been captured.
        width = max(1, min(width, 500))
        n = THRESHOLDS["activity_s"] * BLOCKS_PER_SECOND
        last = np.zeros(n, dtype=np.float32)
        tail = loudest[-n:]
        if len(tail):
            last[-len(tail):] = tail
        activity = [float(c.max()) for c in np.array_split(last, width) if len(c)]
        return {
            "ok": True,
            "filled_s": len(self.buffer) / self.rate,
            "capacity_s": self.buffer.capacity / self.rate,
            "ram_bytes": self.buffer.nbytes,
            "source": self.source,
            "format": self.fmt,
            "rate": self.rate,
            "dir": str(self.out_dir),
            "peak": [round(float(x), 5) for x in peak],
            "clip": time.monotonic() - self.last_clip < CLIP_HOLD_S,
            "silent_s": round(time.monotonic() - self.last_signal, 1),
            "peak_window": round(peak_window, 5),
            "activity": [round(c, 4) for c in activity],
            "thresholds": THRESHOLDS,
            "saves": self.saves,
            "last_file": self.last_file,
        }

    def snapshot_to_temp(self) -> dict:
        # 1) Freeze: copy the buffer right now, before anything slow happens.
        audio = self.buffer.snapshot()
        if len(audio) == 0:
            return {"ok": False, "error": "buffer is empty"}
        # 2) Encode to a hidden temp file in the save folder. The client
        #    renames it once the user has picked a name (instant when it stays
        #    on the same disk), or deletes it on cancel.
        #    Why not /run/user? It lives in RAM and is capped at ~10% of it,
        #    so a long buffer would not fit.
        stamp = time.strftime("%Y%m%d-%H%M%S")
        tmp = self.out_dir / f".scatch-{stamp}.partial.{self.fmt}"
        # 24-bit PCM: more headroom than CD's 16-bit, readable by every DAW.
        sf.write(tmp, audio, self.rate, format=self.fmt.upper(), subtype="PCM_24")
        log(f"snapshot: {len(audio) / self.rate:.1f}s -> {tmp}")
        return {"ok": True, "path": str(tmp), "dir": str(self.out_dir),
                "format": self.fmt, "stamp": stamp}

    def shutdown(self) -> None:
        self.running = False
        if self.parec and self.parec.poll() is None:
            self.parec.terminate()

    # ---- socket server -------------------------------------------------

    def serve(self) -> None:
        path = ipc.socket_path()
        path.unlink(missing_ok=True)  # stale socket from a crashed run
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        os.chmod(path, 0o600)         # only you may talk to your daemon
        server.listen()
        # Wake up every second so we notice `running = False` and exit.
        server.settimeout(1.0)
        log(f"listening on {path}")
        try:
            while self.running:
                try:
                    conn, _ = server.accept()
                except TimeoutError:  # accept() timed out after 1 s
                    continue
                with conn:
                    try:
                        reply = self.handle(ipc.recv_line(conn))
                    except Exception as exc:  # noqa: BLE001 -- on purpose: report any error to the client, never crash
                        reply = {"ok": False, "error": str(exc)}
                    ipc.send_line(conn, reply)
        finally:
            server.close()
            path.unlink(missing_ok=True)
            log("stopped")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="scatch-daemon")
    p.add_argument("--seconds", type=float, required=True)
    p.add_argument("--rate", type=int, default=48000)
    p.add_argument("--channels", type=int, default=2)
    p.add_argument("--dir", type=Path, required=True)
    p.add_argument("--format", choices=["flac", "wav"], default="flac")
    p.add_argument("--source", default="@DEFAULT_MONITOR@")
    a = p.parse_args(argv)

    d = Daemon(a.seconds, a.rate, a.channels, a.dir, a.format, a.source)
    # Ctrl+C (foreground mode) or `kill` both lead to a clean shutdown.
    signal.signal(signal.SIGTERM, lambda *_: d.shutdown())
    signal.signal(signal.SIGINT, lambda *_: d.shutdown())
    d.start_capture()
    d.serve()
    sys.exit(0)


if __name__ == "__main__":
    main()
