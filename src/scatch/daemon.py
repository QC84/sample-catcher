"""The background process: capture loopback audio forever, answer socket commands.

Where does "loopback" audio come from?
    On Debian 13 the sound server is PipeWire, which also speaks the
    PulseAudio protocol (package pipewire-pulse). Every output device
    ("sink") has a matching "monitor" source that carries exactly what is
    being played. `@DEFAULT_MONITOR@` is a special name meaning "the monitor
    of whatever output is currently the default".

    We run `parec` (from pulseaudio-utils) to record that monitor. It writes
    raw samples to its standard output, which is a pipe we read from.

    PipeWire turns parec's stream into a node in its graph. We name that
    node "scatch" (`--property=node.name=scatch`) so it is easy to find in
    qpwgraph, where you can add or remove links to record anything else.
    This is simpler and more reliable than asking PortAudio to find a monitor device, and works the same under
    X11 and Wayland, since audio has nothing to do with the display server.

Level data for `scatch monitor`:
    Scanning the audio buffer 30 times a second would be wasteful, so the
    capture thread also keeps an "envelope": the loudest sample of every
    25 ms block, per channel, for the last 10 s, in a second, tiny ring
    buffer (400 blocks x 2 channels). The `status` command answers from
    that: meter levels (see meter_levels), how long it has been silent and
    the loudest peak of the last 10 s (gain check).

When capture stops on its own:
    parec can end without being asked: PipeWire restarted or crashed, the
    source you named was unplugged, or the capture code hit an error. The
    daemon then stops capturing but stays alive, so the buffer (the audio
    right up to the failure) can still be saved. You get a notification;
    `scatch monitor` shows NOT RECORDING; `scatch stop` ends it as usual.
    parec is not restarted automatically.

Threads in this process:
    - capture thread: reads parec's output, writes into the RingBuffer
    - main thread:    accepts socket connections
    - one short-lived thread per connection, which answers it. So a save
      that takes a minute to encode doesn't stop `status`, `ping` or `stop`
      from being answered meanwhile.
"""

import argparse
import os
import secrets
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
from .picker import notify
from .ringbuffer import RingBuffer
from .sysinfo import available_ram

BYTES_PER_SAMPLE = 4  # we ask parec for 32-bit floats ("float32le")
CHUNK_FRAMES = 1024   # frames read per loop: ~21 ms at 48 kHz
NODE_NAME = "scatch"  # the name qpwgraph shows
DEFAULT_SOURCE = ipc.DEFAULT_SOURCE
SUBTYPE, SAMPLE_FORMAT_LABEL = "PCM_24", "24-bit"  # how saved files are encoded
BLOCKS_PER_SECOND = 40  # envelope resolution: one peak per 25 ms,
                        # enough new data for `scatch monitor --fps 30`
CLIP_HOLD_S = 2.0       # keep the CLIP flag lit this long after a clip
# How the level meters move, like the peak meters of common DAWs:
METER_FALL_DB_PER_S = 20.0  # they rise at once, then fall at this speed
MARKER_HOLD_S = 0.75        # the peak marker waits this long before falling
CLIENT_TIMEOUT_S = 5.0  # a client must send its whole request within this time
LOCK_RETRY_S = 0.5      # how long a new daemon waits for the single-instance lock
STARTUP_WAIT_S = 3.0    # how long to wait for the first audio from parec
PARTIAL_GLOB = ".scatch-*.partial.*"  # temp files of saves in progress
PARTIAL_MAX_AGE_S = 3600
SAVE_RAM_MARGIN = 200 * 1024**2  # keep this much RAM free for everything else

# Sanity-check thresholds for `scatch monitor`. They are sent with every
# status reply, so the monitor displays exactly what is being applied.
THRESHOLDS = {
    "silence_dbfs": -60.0,  # below this counts as "nothing coming in"
    "silence_after_s": 5,   # ...for this long before warning
    "quiet_dbfs": -30.0,    # loudest peak of the window below this = too quiet
    "window_s": 10,         # gain check window
}
SILENCE_PEAK = 10 ** (THRESHOLDS["silence_dbfs"] / 20)   # dBFS -> linear: 0.001


def is_monitor(source: str) -> bool:
    """True for "what an output plays": the default, or any "<output>.monitor"."""
    return source == DEFAULT_SOURCE or source.endswith(".monitor")


def meter_levels(envelope: np.ndarray, since_last: float) -> tuple[np.ndarray, np.ndarray]:
    """Bar level and peak marker of each channel, in dBFS.

    `envelope` is one peak per block and channel, oldest first; `since_last`
    is how many seconds ago its last block arrived.

    Imagine each past peak falling at a steady speed since it was heard: the
    bar is whichever is highest now. So a loud peak shows at once, then the
    bar slides down until something louder comes in. The marker is the same,
    except that each peak waits MARKER_HOLD_S before it starts falling.

    Nothing is remembered between calls, so the meter falls at the same speed
    whatever the --fps, and two monitors can run at once. Counting
    `since_last` keeps it moving between two deliveries of audio, and brings
    it down to nothing if audio stops coming.
    """
    if len(envelope) == 0:
        nothing = np.full(envelope.shape[1], -120.0)
        return nothing, nothing
    db = 20 * np.log10(np.maximum(envelope, 1e-6))  # 1e-6 = -120 dBFS: log(0) is an error
    age = np.arange(len(db))[::-1] / BLOCKS_PER_SECOND + since_last
    age = age[:, None]  # one column, so it applies to every channel
    level = (db - METER_FALL_DB_PER_S * age).max(axis=0)
    marker = (db - METER_FALL_DB_PER_S * np.maximum(age - MARKER_HOLD_S, 0)).max(axis=0)
    return level, marker


def parec_cmd(source: str, rate: int, channels: int) -> list[str]:
    """Build the parec command line (a pure function, so it is testable)."""
    # Never record something other than what was asked. By default, when
    # the requested source doesn't exist, WirePlumber (PipeWire's session
    # manager) quietly links the stream to the default *input*: usually
    # your microphone. These properties forbid that.
    if is_monitor(source):
        # "I want an output's monitor": whenever WirePlumber picks a target
        # itself (output unplugged, unknown name...), it chooses among
        # outputs only, never a microphone.
        # Not node.dont-fallback here: WirePlumber re-checks targets on any
        # graph change (even a volume key), fails to find a monitor by its
        # ".monitor" name, and with that property kills the stream.
        safety = ["--property=stream.capture.sink=true"]
    else:
        # A source you named (e.g. a microphone): missing at start, fail;
        # disappearing later, stop. Never record a substitute.
        safety = ["--property=node.dont-fallback=true",
                  "--property=node.dont-reconnect=true"]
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
        *safety,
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
        # Only as long as the gain check window: nothing reads further back.
        self.envelope = RingBuffer(THRESHOLDS["window_s"] * BLOCKS_PER_SECOND, channels)
        self._pending = np.zeros((0, channels), dtype=np.float32)
        self.last_block = time.monotonic()   # when the envelope last grew
        self.last_clip = float("-inf")   # time.monotonic() of the last clip
        self.last_signal = time.monotonic()  # ...of the last non-silent block
        self.saves = 0
        self.last_file: str | None = None
        # One save at a time: each one holds a full copy of the buffer in
        # RAM, and the RAM limit at start only allows for one copy.
        self._save_lock = threading.Lock()
        self.first_audio = threading.Event()  # set when parec's first data arrives
        # False once parec has ended on its own (see module docstring).
        self.capturing = True
        self.stopped_reason: str | None = None
        self.stopped_at: float | None = None  # time.monotonic() of the stop

    # ---- capture -------------------------------------------------------

    def start_capture(self) -> None:
        cmd = parec_cmd(self.source, self.rate, self.channels)
        log("running: " + shlex.join(cmd))
        # process_group=0 puts parec in its own process group, so Ctrl+C in
        # the terminal (foreground mode) reaches only us; we then stop parec
        # ourselves, in order, instead of both dying at the same moment.
        self.parec = subprocess.Popen(cmd, stdout=subprocess.PIPE, process_group=0)
        threading.Thread(target=self._capture_loop, daemon=True).start()

    def wait_until_capturing(self, timeout: float = STARTUP_WAIT_S) -> str:
        """Before opening the socket, check that parec actually works.

        Returns "audio" (data is flowing), "failed" (parec exited, e.g. a
        wrong --source), "interrupted" (Ctrl+C or `kill` meanwhile) or
        "timeout" (parec runs but sent nothing yet).
        Without this, `scatch start` could report success for a daemon
        whose parec died a moment later.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.first_audio.wait(0.05):
                return "audio"
            if not self.running:  # shutdown() was called: Ctrl+C or `kill`
                return "interrupted"
            if not self.capturing or self.parec.poll() is not None:
                return "failed"
        return "timeout"

    def _capture_loop(self) -> None:
        # Any unexpected error must be visible. Otherwise this thread would
        # die alone, and the daemon would look healthy while recording nothing.
        try:
            self._capture()
        except Exception as exc:  # noqa: BLE001 -- log whatever it is, then stop capturing
            self.capture_stopped("an unexpected error, described in scatch's log",
                                 f"capture failed: {exc!r}")

    def capture_stopped(self, reason: str, detail: str) -> None:
        """Stop capturing, but keep the buffer and keep answering clients.

        Exiting here (as scatch did before) would throw away the buffer,
        which holds exactly the moments before the failure.
        `reason` is shown to the user, so it is in plain words; `detail`
        is the technical version, for the log.
        """
        # Reason and time first: a `status` request in another thread may
        # read them as soon as `capturing` is False.
        self.stopped_reason = reason
        self.stopped_at = time.monotonic()
        self.capturing = False
        if self.parec and self.parec.poll() is None:
            self.parec.terminate()  # after a capture error parec may still run
        if not self.first_audio.is_set():
            # Nothing recorded yet, so no buffer to keep. At start-up,
            # main() reports the failure and exits.
            log(detail)
            return
        log(f"{detail}. Stopped recording, the buffer is kept.")
        notify(f"scatch stopped recording: {reason}. "
               "What it recorded before that is kept: run `scatch save` to keep it.")

    def _capture(self) -> None:
        bytes_per_frame = self.channels * BYTES_PER_SAMPLE
        stream = self.parec.stdout
        leftover = b""
        while self.running:
            data = stream.read1(CHUNK_FRAMES * bytes_per_frame)
            if not data:  # parec exited
                if self.running:  # not because we asked it to (scatch stop)
                    self.capture_stopped(
                        "the computer's sound system restarted, or the audio "
                        "device scatch was recording from was disconnected",
                        "parec stopped unexpectedly")
                return
            self.first_audio.set()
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
            self.last_block = time.monotonic()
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
            return self.status()
        if cmd == "saved":  # sent by `scatch save` once the file is in place
            self.saves += 1
            self.last_file = msg.get("path")
            return {"ok": True}
        if cmd == "stop":
            self.shutdown()
            return {"ok": True}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    def status(self) -> dict:
        """Everything `scatch monitor` draws, cheap enough to ask 30x/second."""
        env = self.envelope.snapshot()                 # oldest -> newest
        loudest = env.max(axis=1) if len(env) else np.zeros(0, np.float32)
        level, marker = meter_levels(env, time.monotonic() - self.last_block)
        # Gain check: loudest peak over the last 10 s, L and R together.
        window = loudest[-THRESHOLDS["window_s"] * BLOCKS_PER_SECOND:]
        peak_window = float(window.max()) if len(window) else 0.0
        return {
            "ok": True,
            "filled_s": len(self.buffer) / self.rate,
            "capacity_s": self.buffer.capacity / self.rate,
            "ram_bytes": self.buffer.nbytes,
            "source": self.source,
            "format": self.fmt,
            "rate": self.rate,
            "sample_format": SAMPLE_FORMAT_LABEL,
            "dir": str(self.out_dir),
            "level_db": [round(float(x), 2) for x in level],
            "marker_db": [round(float(x), 2) for x in marker],
            "clip": time.monotonic() - self.last_clip < CLIP_HOLD_S,
            "silent_s": round(time.monotonic() - self.last_signal, 1),
            "peak_window": round(peak_window, 5),
            "thresholds": THRESHOLDS,
            "saves": self.saves,
            "last_file": self.last_file,
            **self.capture_state(),
        }

    def capture_state(self) -> dict:
        """Whether audio is still coming in; if not, why and since when."""
        if self.capturing:
            return {"capturing": True}
        return {"capturing": False, "stopped_reason": self.stopped_reason,
                "stopped_s": round(time.monotonic() - self.stopped_at, 1)}

    def snapshot_to_temp(self) -> dict:
        # acquire(blocking=False) returns False at once if a save holds the
        # lock, instead of waiting (and stacking up copies of the buffer).
        if not self._save_lock.acquire(blocking=False):
            return {"ok": False, "error": "another save is still in progress"}
        try:
            return self._snapshot_to_temp()
        finally:
            self._save_lock.release()

    def _snapshot_to_temp(self) -> dict:
        # 0) The copy below needs as much RAM as the audio in the buffer. RAM
        #    was checked at start, but other apps may have used it since: if
        #    it doesn't fit now, the kernel's out-of-memory killer could kill
        #    this daemon and the whole buffer would be lost. Refuse instead.
        need = len(self.buffer) * self.channels * BYTES_PER_SAMPLE
        avail = available_ram()
        if avail is not None and need + SAVE_RAM_MARGIN > avail:
            mb = 1024**2
            return {"ok": False, "error": (
                f"not enough free RAM to copy the buffer (needs {need // mb} MB, "
                f"{avail // mb} MB available): close some apps and try again")}
        # 1) Freeze: copy the buffer right now, before anything slow happens.
        #    The capture thread can't write while this copy runs (they share a
        #    lock), so its duration is logged: a long copy could drop audio.
        started = time.perf_counter()
        audio = self.buffer.snapshot()
        copy_ms = (time.perf_counter() - started) * 1000
        if len(audio) == 0:
            return {"ok": False, "error": "buffer is empty"}
        log(f"froze {len(audio) / self.rate:.1f}s of audio in {copy_ms:.0f} ms")
        # 2) Encode to a hidden temp file in the save folder. The client
        #    renames it once the user has picked a name (instant when it stays
        #    on the same disk), or deletes it on cancel.
        #    Why not /run/user? It lives in RAM and is capped at ~10% of it,
        #    so a long buffer would not fit.
        stamp = time.strftime("%Y%m%d-%H%M%S")
        # The random part keeps two saves within the same second apart.
        # (Not tempfile.mkstemp: it creates files readable by you only, and
        # the saved sample would keep those permissions.)
        tmp = self.out_dir / f".scatch-{stamp}-{secrets.token_hex(4)}.partial.{self.fmt}"
        try:
            # 24-bit PCM: more headroom than CD's 16-bit, readable by every DAW.
            sf.write(tmp, audio, self.rate, format=self.fmt.upper(), subtype=SUBTYPE)
        except BaseException:
            # Disk full, folder deleted...: don't leave half a file behind.
            tmp.unlink(missing_ok=True)
            raise
        log(f"snapshot: {len(audio) / self.rate:.1f}s -> {tmp}")
        return {"ok": True, "path": str(tmp), "dir": str(self.out_dir),
                "format": self.fmt, "stamp": stamp, **self.capture_state()}

    def clean_old_partials(self) -> None:
        """Delete temp files left behind by a crash or a killed `scatch save`.

        Only those older than an hour: a younger one may still belong to a
        save whose dialog is open right now.
        """
        for tmp in self.out_dir.glob(PARTIAL_GLOB):
            try:
                if time.time() - tmp.stat().st_mtime > PARTIAL_MAX_AGE_S:
                    tmp.unlink()
                    log(f"deleted leftover temp file {tmp}")
            except OSError:
                pass  # already gone, or not ours to delete: not worth failing for

    def shutdown(self) -> None:
        self.running = False
        if self.parec and self.parec.poll() is None:
            self.parec.terminate()

    # ---- socket server -------------------------------------------------

    def serve(self) -> None:
        path = ipc.socket_path()
        # A socket file left by a crashed run would make bind() fail. Deleting
        # it is safe: main() holds the single-instance lock, so no other
        # daemon can be using it.
        path.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        os.chmod(path, 0o600)         # only you may talk to your daemon
        server.listen()
        # Wake up every second so we notice `running = False` and exit.
        server.settimeout(1.0)
        log(f"listening on {path}")
        workers: list[threading.Thread] = []
        try:
            while self.running:
                try:
                    conn, _ = server.accept()
                except TimeoutError:  # accept() timed out after 1 s
                    if not path.exists():
                        # Our socket was deleted, typically because you logged
                        # out and systemd emptied /run/user/<uid>. Nobody can
                        # reach us any more: exit instead of recording forever.
                        log("socket file is gone (logged out?); shutting down")
                        self.shutdown()
                    continue
                # Answer in a separate thread, so the next client is accepted
                # right away even if this one asked for a long save.
                worker = threading.Thread(target=self.serve_one, args=(conn,))
                worker.start()
                workers = [w for w in workers if w.is_alive()] + [worker]
        finally:
            server.close()
            path.unlink(missing_ok=True)
            # Let a save in progress finish, so its file is complete and its
            # client gets an answer, before the process exits.
            for worker in workers:
                worker.join()
            log("stopped")

    def serve_one(self, conn: socket.socket) -> None:
        """Answer one client. Never lets an error escape: the daemon must not die
        because of a client."""
        with conn:
            # Without a timeout, a client that connects and never sends
            # anything would keep this thread waiting forever (and `serve`
            # waits for every thread before exiting).
            conn.settimeout(CLIENT_TIMEOUT_S)
            try:
                msg = ipc.recv_line(conn, total_timeout=CLIENT_TIMEOUT_S)
            except (OSError, ValueError) as exc:  # hung up, too slow, or not JSON
                log(f"ignored a bad request: {exc!r}")
                return
            try:
                reply = self.handle(msg)
            except Exception as exc:  # noqa: BLE001 -- on purpose: report any error to the client, never crash
                reply = {"ok": False, "error": str(exc)}
            try:
                ipc.send_line(conn, reply)
            except OSError as exc:
                # The client gave up before we answered (its timeout, Ctrl+C...).
                # Writing to a closed connection raises BrokenPipeError; before,
                # that error escaped and killed the daemon with its buffer.
                log(f"client left before the reply: {exc!r}")
                if reply.get("path"):  # a snapshot nobody will pick up
                    Path(reply["path"]).unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="scatch-daemon")
    p.add_argument("--seconds", type=float, required=True)
    p.add_argument("--rate", type=int, default=48000)
    p.add_argument("--channels", type=int, default=2)
    p.add_argument("--dir", type=Path, required=True)
    p.add_argument("--format", choices=["flac", "wav"], default="flac")
    p.add_argument("--source", default=DEFAULT_SOURCE)
    p.add_argument("--reset-log", action="store_true",
                   help="empty the log (our stdout) once the lock is ours")
    a = p.parse_args(argv)

    # Single instance: keep the lock until this process exits (the kernel
    # then releases it). Taken before anything else, so a second daemon
    # leaves without touching the first one's socket or parec.
    # Retry for a moment: `scatch stop` and `scatch start` check the lock by
    # taking it for an instant, and we must not give up because of that.
    lock_fd = ipc.acquire_lock()
    deadline = time.monotonic() + LOCK_RETRY_S
    while lock_fd is None and time.monotonic() < deadline:
        time.sleep(0.05)
        lock_fd = ipc.acquire_lock()
    if lock_fd is None:
        log("another scatch daemon is already running; exiting")
        sys.exit(1)
    if a.reset_log:
        # The log is ours now: start it afresh (`scatch start` opened it in
        # append mode, so this run's lines then begin at the top).
        try:
            os.ftruncate(sys.stdout.fileno(), 0)
        except (OSError, ValueError):  # not a regular file: nothing to empty
            pass

    d = Daemon(a.seconds, a.rate, a.channels, a.dir, a.format, a.source)
    # Ctrl+C (foreground mode) or `kill` both lead to a clean shutdown.
    signal.signal(signal.SIGTERM, lambda *_: d.shutdown())
    signal.signal(signal.SIGINT, lambda *_: d.shutdown())
    d.clean_old_partials()
    d.start_capture()
    state = d.wait_until_capturing()
    if state == "failed":
        # parec's own error message is just above in the log. Nothing has
        # been recorded yet, so there is no buffer worth keeping: exit.
        log("parec failed to start; check --source and that PipeWire is running")
        d.shutdown()
        sys.exit(1)
    if state == "interrupted":
        log("interrupted while starting; stopped")
        d.shutdown()
        sys.exit(130)
    if state == "timeout":
        log(f"no audio from parec after {STARTUP_WAIT_S:g}s; starting anyway")
    d.serve()
    sys.exit(0)


if __name__ == "__main__":
    main()
