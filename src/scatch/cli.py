"""The `scatch` command: start / save / stop.

    scatch start --buffer 2m --dir ~/Samples --format flac
    scatch save      # keep what you just heard
    scatch stop
"""

import argparse
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import ipc
from .picker import ask_save_path, notify


def parse_duration(text: str) -> float:
    """Turn "90", "90s", "2m", "1m30s" or "1h" into seconds."""
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)  # bare number = seconds
    parts = re.findall(r"(\d+(?:\.\d+)?)([hms])", text)
    # Rebuilding the string from the matches checks nothing was ignored.
    if not parts or "".join(n + u for n, u in parts) != text:
        raise argparse.ArgumentTypeError(f"invalid duration: {text!r} (try 90s, 2m, 1m30s)")
    unit = {"h": 3600, "m": 60, "s": 1}
    return sum(float(n) * unit[u] for n, u in parts)


# ---- start ---------------------------------------------------------------

def buffer_bytes(seconds: float, rate: int, channels: int = 2) -> int:
    """RAM used by the ring buffer: one 4-byte float per sample per channel."""
    return int(seconds * rate) * channels * 4


def available_ram() -> int | None:
    """Memory the kernel says is available for new programs, in bytes.

    /proc/meminfo is a text file the Linux kernel generates on the fly;
    "MemAvailable" accounts for caches that can be freed if needed.
    """
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024  # value is in kB
    except OSError:
        pass
    return None


def human(n: float) -> str:
    """Format a byte count, e.g. 48234496 -> "46 MB"."""
    if n >= 1024**3:
        return f"{n / 1024**3:.1f} GB"
    return f"{n / 1024**2:.0f} MB"


def confirm_memory(args: argparse.Namespace) -> bool:
    """Tell the user how much RAM the buffer takes and ask whether to go on."""
    size = buffer_bytes(args.buffer, args.rate)
    print(f"Buffer of {args.buffer:g}s uses {human(size)} of RAM "
          f"(up to {human(2 * size)} for a moment while saving).")
    avail = available_ram()
    if avail is not None:
        print(f"Available RAM right now: {human(avail)}.")
        if 2 * size > avail:
            print("Warning: that is more than your available RAM; "
                  "saving could fail or make the system swap.")
    if args.yes:
        return True
    if not sys.stdin.isatty():
        # No one can answer (e.g. called from a script): refuse rather than hang.
        print("Not a terminal: add --yes to start without confirmation.")
        return False
    answer = input("Continue? [Y/n] ").strip().lower()
    return answer in ("", "y", "yes")


START_USAGE = """\
scatch start needs three settings:

  --buffer DURATION   how much recent audio to keep in memory: 30s, 2m, 1m30s, 1h
                      (about 22 MB of RAM per minute)
  --dir FOLDER        folder the save dialog opens in (created if missing)
  --format flac|wav   flac: lossless, about half the size of wav, stores tags
                      wav:  plain uncompressed audio, opens anywhere

Optional:
  --connect default|none
                      default: record what your default output plays (default)
                      none:    start unconnected; wire it yourself in qpwgraph
                               (the node is called "scatch")
  -y, --yes           start without asking to confirm the memory use

Example:
  scatch start --buffer 2m --dir ~/Samples --format flac

All options: scatch start --help"""


def default_output_name() -> str | None:
    """Human name of the current default output, e.g. "Built-in Audio".

    `wpctl` is WirePlumber's command-line tool (always there with PipeWire
    on Debian). `inspect @DEFAULT_AUDIO_SINK@` prints the default output's
    properties, one per line, like:   * node.description = "Built-in Audio"
    Best effort: if anything goes wrong we just don't show the name.
    """
    try:
        out = subprocess.run(["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"],
                             capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r'node\.description = "(.*)"', out)
    return match.group(1) if match else None


def describe_source(connect: str) -> str:
    """Say plainly what will be recorded, since --connect may be omitted."""
    if connect == "none":
        return ('Recording: nothing yet. The "scatch" node starts unconnected;\n'
                "wire sources into it in qpwgraph.")
    name = default_output_name()
    now = f" (now: {name})" if name else ""
    return (f"Recording: everything your default output plays{now}.\n"
            "If you switch outputs, scatch follows. To pick sources yourself\n"
            "in qpwgraph, start with --connect none.")


def cmd_start(args: argparse.Namespace) -> int:
    required = (("--buffer", args.buffer), ("--dir", args.dir), ("--format", args.format))
    missing = [flag for flag, value in required if value is None]
    if missing:
        print(f"Missing: {', '.join(missing)}\n")
        print(START_USAGE)
        return 2  # 2 = "wrong usage", the Unix convention argparse also follows

    if ipc.daemon_running():
        print("scatch is already running (use `scatch stop` first).")
        return 1
    if not shutil.which("pw-record"):
        print("`pw-record` not found: sudo apt install pipewire-bin")
        return 1

    print(describe_source(args.connect))
    if not confirm_memory(args):
        print("Not started.")
        return 1

    out_dir = args.dir.expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    # We start the daemon as a separate Python process running daemon.py.
    daemon_cmd = [
        sys.executable, "-m", "scatch.daemon",
        "--seconds", str(args.buffer),
        "--rate", str(args.rate),
        "--dir", str(out_dir),
        "--format", args.format,
        "--connect", args.connect,
    ]
    if args.foreground:
        # Stay attached to this terminal; Ctrl+C stops it. Handy for debugging.
        return subprocess.call(daemon_cmd)

    log_path = ipc.runtime_dir() / "daemon.log"
    with open(log_path, "w") as log:
        # start_new_session=True detaches the daemon from this terminal, so it
        # keeps running after you close it.
        subprocess.Popen(daemon_cmd, stdout=log, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)

    # Wait up to 5 s for the daemon to open its socket.
    for _ in range(50):
        time.sleep(0.1)
        if ipc.daemon_running():
            print(f"scatch: keeping the last {args.buffer:g}s of audio; "
                  f"saving to {out_dir} as {args.format}.")
            print("Run `scatch save` to keep what you just heard.")
            return 0
    print(f"scatch failed to start, see {log_path}")
    return 1


# ---- save ----------------------------------------------------------------

def cmd_save(args: argparse.Namespace) -> int:
    # Step 1: ask the daemon to freeze the buffer into a temp file. This
    # happens before the dialog opens, so time spent typing a name
    # doesn't change what gets saved.
    try:
        reply = ipc.request({"cmd": "save"})
    except OSError:
        notify("not running: start it with `scatch start`")
        print("scatch is not running.")
        return 1
    if not reply.get("ok"):
        notify(f"save failed: {reply.get('error')}")
        print(f"save failed: {reply.get('error')}")
        return 1

    tmp = Path(reply["path"])
    fmt = reply["format"]
    default = Path(reply["dir"]) / f"scatch-{reply['stamp']}.{fmt}"

    # Step 2: let the user choose where to put it.
    try:
        target = ask_save_path(default, fmt)
    except RuntimeError as exc:
        tmp.unlink(missing_ok=True)
        notify(str(exc))
        print(exc)
        return 1

    if target is None:  # cancelled: throw the snapshot away
        tmp.unlink(missing_ok=True)
        print("cancelled.")
        return 0

    # Step 3: move the temp file into place (copies across filesystems).
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(tmp, target)
    notify(f"saved {target.name}")
    print(f"saved {target}")
    return 0


# ---- stop ----------------------------------------------------------------

def cmd_stop(args: argparse.Namespace) -> int:
    try:
        ipc.request({"cmd": "stop"})
    except OSError:
        print("scatch is not running.")
        return 1
    print("scatch stopped.")
    return 0


# ---- argument parsing ----------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="scatch",
                                description="Rolling audio buffer: save what you just heard.")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("start", help="start capturing in the background")
    # --buffer, --dir and --format have no default on purpose: scatch never
    # guesses. cmd_start explains them if any is missing.
    s.add_argument("--buffer", type=parse_duration,
                   help="REQUIRED. How much audio to keep, e.g. 30s, 2m, 1m30s")
    s.add_argument("--dir", type=Path,
                   help="REQUIRED. Folder the save dialog opens in")
    s.add_argument("--format", choices=["flac", "wav"],
                   help="REQUIRED. flac (lossless, about half the size) or wav")
    s.add_argument("--rate", type=int, default=48000, help="sample rate in Hz (default 48000)")
    s.add_argument("--connect", choices=["default", "none"], default="default",
                   help="default: record what your default output plays (default); "
                        "none: leave the \"scatch\" node unlinked, to patch in qpwgraph")
    s.add_argument("-y", "--yes", action="store_true",
                   help="don't ask for confirmation of the memory use")
    s.add_argument("--foreground", action="store_true",
                   help="run in this terminal instead of the background")
    s.set_defaults(func=cmd_start)

    sub.add_parser("save", help="save the buffer (opens a file picker)").set_defaults(func=cmd_save)
    sub.add_parser("stop", help="stop capturing").set_defaults(func=cmd_stop)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
