"""The `scatch` command: start / save / stop.

    scatch start --buffer 2m --dir ~/Samples --format flac
    scatch save      # bind this to a keyboard shortcut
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

def cmd_start(args: argparse.Namespace) -> int:
    if ipc.daemon_running():
        print("scatch is already running (use `scatch stop` first).")
        return 1
    if not shutil.which("parec"):
        print("`parec` not found: sudo apt install pulseaudio-utils")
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
        "--source", args.source,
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
            print("Press your shortcut (or run `scatch save`) to keep what you just heard.")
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
    s.add_argument("--buffer", type=parse_duration, default=parse_duration("2m"),
                   help="how much audio to keep, e.g. 30s, 2m, 1m30s (default 2m)")
    s.add_argument("--dir", type=Path, default=Path("~/Samples"),
                   help="default save folder (default ~/Samples)")
    s.add_argument("--format", choices=["flac", "wav"], default="flac",
                   help="file format (default flac: lossless, about half the size of wav)")
    s.add_argument("--rate", type=int, default=48000, help="sample rate in Hz (default 48000)")
    s.add_argument("--source", default="@DEFAULT_MONITOR@",
                   help="PulseAudio/PipeWire source to record (default: monitor of the default output)")
    s.add_argument("--foreground", action="store_true",
                   help="run in this terminal instead of the background")
    s.set_defaults(func=cmd_start)

    sub.add_parser("save", help="save the buffer (opens a file picker)").set_defaults(func=cmd_save)
    sub.add_parser("stop", help="stop capturing").set_defaults(func=cmd_stop)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
