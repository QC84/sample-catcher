"""The background process: capture loopback audio forever, answer socket commands.

Where does the audio come from?
    On Debian 13 the sound server is PipeWire. Every program that plays or
    records sound is a "node" in a graph, with input and output "ports";
    "links" connect output ports to input ports. qpwgraph draws that graph
    and lets you drag links by hand.

    We run `pw-record` (PipeWire's own recorder, package pipewire-bin) and
    give its node a fixed name, "scatch", with two input ports (stereo).
    It writes raw samples to stdout, which we read through a pipe.

    How the node gets linked depends on --connect:
      default  pw-record asks the session manager (WirePlumber) to link it
               to the *monitor* of the default output, i.e. what your
               speakers play. `stream.capture.sink=true` is what says
               "the output's monitor, not the default microphone".
               If you change the default output, the link follows it.
      none     `--target=0` means "don't link this node at all": it waits,
               unconnected, for you to patch it in qpwgraph.

Threads in this process:
    - capture thread: reads pw-record's output, writes into the RingBuffer
    - main thread:    accepts socket connections and handles commands
"""

import argparse
import json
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

BYTES_PER_SAMPLE = 4  # we ask pw-record for 32-bit floats ("f32")
NODE_NAME = "scatch"  # the name qpwgraph shows
CHUNK_FRAMES = 1024   # frames read per loop: ~21 ms at 48 kHz


def pw_record_cmd(rate: int, channels: int, connect: str) -> list[str]:
    """Build the pw-record command line (a pure function, so it is testable).

    Flags are from `man pw-cat` (pw-record is pw-cat in record mode).
    """
    props = {
        "node.name": NODE_NAME,
        "node.description": "scatch rolling buffer",  # label in GUIs
        "media.name": NODE_NAME,       # otherwise "-", our output "file"
        # Only meaningful when auto-linking: pick a monitor, not a mic.
        "stream.capture.sink": connect == "default",
    }
    cmd = [
        "pw-record",
        "--raw",                       # no file header, just samples
        "--format=f32",                # 32-bit float, what our buffer stores
        f"--rate={rate}",
        f"--channels={channels}",
        "--latency=50ms",
        "--properties=" + json.dumps(props),
    ]
    if connect == "none":
        # No --target at all means "let WirePlumber choose" (default).
        cmd.append("--target=0")
    cmd.append("-")                    # "-" = write to stdout
    return cmd


def log(message: str) -> None:
    # stdout is redirected to a log file by `scatch start`, see cli.py.
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


class Daemon:
    def __init__(self, seconds: float, rate: int, channels: int,
                 out_dir: Path, fmt: str, connect: str):
        self.rate = rate
        self.channels = channels
        self.out_dir = out_dir
        self.fmt = fmt
        self.connect = connect
        self.buffer = RingBuffer(int(seconds * rate), channels)
        self.running = True
        self.recorder: subprocess.Popen | None = None

    # ---- capture -------------------------------------------------------

    def start_capture(self) -> None:
        cmd = pw_record_cmd(self.rate, self.channels, self.connect)
        log("running: " + shlex.join(cmd))
        self.recorder = subprocess.Popen(cmd, stdout=subprocess.PIPE)
        threading.Thread(target=self._capture_loop, daemon=True).start()

    def _capture_loop(self) -> None:
        bytes_per_frame = self.channels * BYTES_PER_SAMPLE
        stream = self.recorder.stdout
        leftover = b""
        while self.running:
            data = stream.read1(CHUNK_FRAMES * bytes_per_frame)
            if not data:  # pw-record exited (e.g. PipeWire restarted)
                log("pw-record stopped producing audio; shutting down")
                self.shutdown()
                return
            data = leftover + data
            # A read may end mid-frame; keep the partial frame for next time.
            usable = len(data) - len(data) % bytes_per_frame
            leftover = data[usable:]
            # frombuffer reinterprets the bytes as floats without copying;
            # reshape turns the flat L R L R ... list into rows of [L, R].
            frames = np.frombuffer(data[:usable], dtype=np.float32)
            self.buffer.write(frames.reshape(-1, self.channels))

    # ---- commands ------------------------------------------------------

    def handle(self, msg: dict) -> dict:
        cmd = msg.get("cmd")
        if cmd == "ping":
            return {"ok": True}
        if cmd == "save":
            return self.snapshot_to_temp()
        if cmd == "stop":
            self.shutdown()
            return {"ok": True}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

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
        if self.recorder and self.recorder.poll() is None:
            self.recorder.terminate()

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
    p.add_argument("--connect", choices=["default", "none"], required=True)
    a = p.parse_args(argv)

    d = Daemon(a.seconds, a.rate, a.channels, a.dir, a.format, a.connect)
    # Ctrl+C (foreground mode) or `kill` both lead to a clean shutdown.
    signal.signal(signal.SIGTERM, lambda *_: d.shutdown())
    signal.signal(signal.SIGINT, lambda *_: d.shutdown())
    d.start_capture()
    d.serve()
    sys.exit(0)


if __name__ == "__main__":
    main()
