"""The `scatch` command: start / save / monitor / stop.

    scatch start --buffer 2m --dir ~/Samples --format flac
    scatch save      # keep what you just heard
    scatch save --quick   # same, without the dialog (e.g. from your phone)
    scatch monitor --fps 10   # live view; q or Ctrl+C closes it, capture continues
    scatch stop
"""

import argparse
import errno
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from fnmatch import fnmatch
from pathlib import Path

from . import ipc
from .picker import PickerError, ask_save_path, free_path, notify
from .sysinfo import available_ram

NUMBER = r"\d+(?:\.\d+)?"
# Each unit at most once, in the order h, m, s: "1h30m" yes, "30s1m" or "1m1m" no.
DURATION = re.compile(rf"(?:({NUMBER})h)?(?:({NUMBER})m)?(?:({NUMBER})s)?")


def parse_duration(text: str) -> float:
    """Turn "90", "90s", "2m", "1m30s" or "1h" into seconds."""
    if re.fullmatch(NUMBER, text):
        return float(text)  # bare number = seconds
    match = DURATION.fullmatch(text)
    if not text or not match:
        raise argparse.ArgumentTypeError(f"invalid duration: {text!r} (try 90s, 2m, 1m30s)")
    hours, minutes, seconds = (float(g) if g else 0.0 for g in match.groups())
    return hours * 3600 + minutes * 60 + seconds


# ---- start ---------------------------------------------------------------

def buffer_bytes(seconds: float, rate: int, channels: int = 2) -> int:
    """RAM used by the ring buffer: one 4-byte float per sample per channel."""
    return int(seconds * rate) * channels * 4


def human(n: float) -> str:
    """Format a byte count, e.g. 48234496 -> "46 MB"."""
    if n >= 1024**3:
        return f"{n / 1024**3:.1f} GB"
    return f"{n / 1024**2:.0f} MB"


def ago(seconds: float) -> str:
    """How long ago, in words: "45 seconds ago", "1 minute ago", "2 hours ago"."""
    for unit, size in (("hour", 3600), ("minute", 60)):
        if seconds >= size:
            n = int(seconds // size)
            return f"{n} {unit}{'s' if n > 1 else ''} ago"
    n = int(seconds)
    return f"{n} second{'' if n == 1 else 's'} ago"


def stopped_explanation(st: dict) -> str:
    """Plain-words account of a recording that stopped on its own.

    Shared by `scatch save` and `scatch start`; `scatch monitor` shows the
    same words. `st` is the daemon's status or save reply.
    """
    return (f"scatch stopped recording {ago(st.get('stopped_s', 0))}.\n"
            f"Why: {st.get('stopped_reason')}.")


MIN_BUFFER_S = 1.0     # shorter than this can't hold anything useful
MIN_RATE, MAX_RATE = 8000, 192000  # Hz: telephone quality to high-end studio
MAX_RAM_SHARE = 0.5    # the buffer may use at most half of available RAM,
                       # because saving briefly needs a second copy of it


def check_folder(folder: Path) -> bool:
    """Say if the save folder will be created, so a typo doesn't go unnoticed.

    Returns False if the path exists but is a file (it can't be used).
    """
    folder = folder.expanduser().resolve()
    if folder.is_dir():
        return True
    if folder.exists():
        print(f"Refused: {folder} exists but is not a folder.")
        return False
    print(f"Folder {folder} doesn't exist and will be created.")
    return True


def confirm_memory(args: argparse.Namespace) -> bool:
    """Tell the user how much RAM the buffer takes and ask whether to go on.

    Also announces a save folder that doesn't exist yet, right before the
    question, so you can answer "n" if it was a typo.

    Hard limit: refuse (even with --yes) a buffer bigger than half the
    available RAM. Otherwise the copy made while saving would not fit, and
    the system would swap or the kernel's out-of-memory killer would step in.
    """
    size = buffer_bytes(args.buffer, args.rate)
    print(f"Buffer of {args.buffer:g}s uses {human(size)} of RAM "
          f"(up to {human(2 * size)} for a moment while saving).")
    avail = available_ram()
    if avail is not None:
        print(f"Available RAM right now: {human(avail)}.")
        limit = MAX_RAM_SHARE * avail
        if size > limit:
            print(f"Refused: the limit is half your available RAM, {human(limit)}, "
                  f"about {limit / buffer_bytes(60, args.rate):.0f} minutes of buffer.")
            return False
    if not check_folder(args.dir):
        return False
    if args.yes:
        return True
    if not sys.stdin.isatty():
        # No one can answer (e.g. called from a script): refuse rather than hang.
        print("Not a terminal: add --yes to start without confirmation.")
        return False
    try:
        answer = input("Continue? [Y/n] ").strip().lower()
    except EOFError:  # Ctrl+D: no answer, so no
        print()
        return False
    return answer in ("", "y", "yes")


START_USAGE = """\
scatch start needs three settings:

  --buffer DURATION   how much recent audio to keep in memory: 30s, 2m, 1m30s, 1h
                      (about 22 MB of RAM per minute)
  --dir FOLDER        folder the save dialog opens in (if it doesn't exist,
                      scatch says so and creates it once you confirm)
  --format flac|wav   flac: lossless, about half the size of wav
                      wav:  plain uncompressed audio, opens anywhere

Optional:
  -y, --yes           start without asking to confirm the memory use

Example:
  scatch start --buffer 2m --dir ~/Samples --format flac

All options: scatch start --help"""


DEFAULT_SOURCE = ipc.DEFAULT_SOURCE


def default_output_name() -> str | None:
    """Human name of the current default output, e.g. "Built-in Audio".

    `wpctl` is WirePlumber's command-line tool (always there with PipeWire
    on Debian). `inspect @DEFAULT_AUDIO_SINK@` prints the default output's
    properties, one per line, like:   * node.description = "Built-in Audio"
    Best effort: if anything goes wrong we just don't show the name.
    """
    try:
        out = subprocess.run(["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"],
                             capture_output=True, text=True, timeout=2,
                             check=False).stdout  # failure = no name, handled below
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r'node\.description = "(.*)"', out)
    return match.group(1) if match else None


def list_sources() -> list[str] | None:
    """Names of the sources the sound server knows, or None if we can't ask.

    `pactl` comes with parec (package pulseaudio-utils). Its short list has
    one source per line, tab-separated: id, name, driver, format, state.
    Monitors of outputs are sources too (their names end in ".monitor").
    """
    try:
        out = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True,
                             text=True, timeout=3, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return [line.split("\t")[1] for line in out.splitlines() if line.count("\t") >= 1]


def check_source(source: str) -> bool:
    """Refuse a source name the sound server doesn't know.

    Otherwise PipeWire would record its default input instead, usually the
    microphone (the daemon also forbids that fallback; this check gives a
    clear message before anything starts).
    """
    if source == DEFAULT_SOURCE:
        return True
    known = list_sources()
    if known is None or source in known:  # can't check: rely on the daemon's guard
        return True
    print(f"Unknown source {source!r}. Sources available now:")
    for name in known:
        print(f"  {name}")
    return False


def describe_source(source: str) -> str:
    """Say plainly what will be recorded, before anything starts."""
    if source != DEFAULT_SOURCE:
        what = f"source {source}"
    else:
        name = default_output_name()
        what = "what you hear on your default output"
        if name:
            what += f" ({name})"
    return (f"Recording: {what}.\n"
            'To record something else, rewire the "scatch" node in qpwgraph.')


def already_running_message() -> str:
    """Why `scatch start` refuses, worded for the daemon's actual state."""
    try:
        st = ipc.request({"cmd": "status"}, timeout=2)
    except (OSError, ValueError):
        st = {}  # busy or starting up: the plain message fits
    if st.get("ok") and not st.get("capturing", True):
        return (stopped_explanation(st) + "\n"
                "What it recorded before that is kept. To save it, run `scatch save` first. Then run `scatch stop`, "
                "and start scatch again.")
    return "scatch is already running (use `scatch stop` first)."


def cmd_start(args: argparse.Namespace) -> int:
    required = (("--buffer", args.buffer), ("--dir", args.dir), ("--format", args.format))
    missing = [flag for flag, value in required if value is None]
    if missing:
        print(f"Missing: {', '.join(missing)}\n")
        print(START_USAGE)
        return 2  # 2 = "wrong usage", the Unix convention argparse also follows

    if args.buffer < MIN_BUFFER_S:
        print(f"--buffer must be at least {MIN_BUFFER_S:g}s.")
        return 2
    if not MIN_RATE <= args.rate <= MAX_RATE:
        # 0 or a tiny rate used to kill the capture thread silently.
        print(f"--rate must be between {MIN_RATE} and {MAX_RATE} Hz (got {args.rate}).")
        return 2

    # The lock, not a ping: a daemon busy encoding a save may not answer a
    # ping in time, and we must never start a second one next to it.
    if ipc.daemon_alive():
        print(already_running_message())
        return 1
    if not shutil.which("parec"):
        print("`parec` not found: sudo apt install pulseaudio-utils")
        return 1
    if not check_source(args.source):
        print("Not started.")
        return 1

    print(describe_source(args.source))
    if not confirm_memory(args):
        print("Not started.")
        return 1

    out_dir = args.dir.expanduser().resolve()
    try:
        out_dir.mkdir(parents=True, exist_ok=True)  # only after confirmation
    except OSError as exc:
        print(f"Can't create {out_dir}: {exc.strerror or exc}")
        return 1

    daemon_args = [
        "--seconds", str(args.buffer),
        "--rate", str(args.rate),
        "--dir", str(out_dir),
        "--format", args.format,
        "--source", args.source,
    ]
    if args.foreground:
        # Run the daemon right here, in this process, attached to the
        # terminal. Ctrl+C then goes to the daemon's own handler, which shuts
        # down cleanly. (It used to run as a child process, which Python's
        # subprocess module killed with SIGKILL on Ctrl+C: no cleanup.)
        from . import daemon
        try:
            daemon.main(daemon_args)
        except SystemExit as exc:  # daemon.main() ends with sys.exit(code)
            return exc.code or 0
        return 0

    # Otherwise, start the daemon as a separate Python process running daemon.py.
    # --reset-log: the daemon empties the log itself, once it holds the
    # single-instance lock. Emptying it here could wipe the log of a daemon
    # that started a moment ago from another terminal.
    daemon_cmd = [sys.executable, "-m", "scatch.daemon", *daemon_args, "--reset-log"]
    log_path = ipc.runtime_dir() / "daemon.log"
    with open(log_path, "a") as log:
        # start_new_session=True detaches the daemon from this terminal, so it
        # keeps running after you close it.
        proc = subprocess.Popen(daemon_cmd, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True,
                                # "/" so the daemon doesn't keep the folder you
                                # ran this from busy (e.g. a USB stick).
                                cwd="/")

    # Wait up to 10 s for the daemon to open its socket. It first waits up
    # to 3 s for parec's first audio, to be sure capture really works.
    for _ in range(100):
        time.sleep(0.1)
        if proc.poll() is not None:
            # It exited: don't let another daemon's reply pass for success
            # (e.g. two `scatch start` at once: the second one exits).
            break
        if ipc.daemon_running():
            print(f"scatch: keeping the last {args.buffer:g}s of audio; "
                  f"saving to {out_dir} as {args.format}.")
            print("Run `scatch save` to keep what you just heard.")
            return 0
    if proc.poll() is not None and ipc.daemon_alive():
        # Ours gave up because another scatch took the lock first.
        print(already_running_message())
        return 1
    print(f"scatch failed to start, see {log_path}")
    return 1


# ---- save ----------------------------------------------------------------

def cmd_save(args: argparse.Namespace) -> int:
    # Step 1: ask the daemon to freeze the buffer into a temp file. This
    # happens before the dialog opens, so time spent typing a name
    # doesn't change what gets saved.
    # No timeout: encoding a long buffer can take a minute, and the daemon
    # always answers (it no longer blocks on other clients).
    print("Encoding the buffer...")
    try:
        reply = ipc.request({"cmd": "save"}, timeout=None)
    except (FileNotFoundError, ConnectionRefusedError):
        # No socket file, or a file nobody listens on.
        notify("not running: start it with `scatch start`")
        print("scatch is not running.")
        return 1
    except (OSError, ValueError) as exc:  # e.g. the daemon died mid-save
        notify(f"save failed: {exc}")
        print(f"save failed: {exc}")
        return 1
    if not reply.get("ok"):
        notify(f"save failed: {reply.get('error')}")
        print(f"save failed: {reply.get('error')}")
        return 1

    if not reply.get("capturing", True):
        # Capture stopped earlier (see daemon.capture_stopped): say so, so
        # nobody wonders why the last few minutes are missing.
        warning = (stopped_explanation(reply) + "\nThis sample ends at that moment.\n"
                   "To record again: `scatch stop`, then `scatch start`.")
        print(warning)
        if args.quick:  # probably no terminal to read it in
            notify(warning)

    tmp = Path(reply["path"])
    fmt = reply["format"]
    # We will move or delete this file, so make sure it is a scatch temp
    # file in the save folder, whatever the socket said.
    if tmp.parent != Path(reply["dir"]) or not fnmatch(tmp.name, ".scatch-*.partial.*"):
        notify(f"save failed: unexpected temp file {tmp}")
        print(f"save failed: unexpected temp file {tmp}")
        return 1
    default = free_path(Path(reply["dir"]) / f"scatch-{reply['stamp']}.{fmt}")

    # Step 2: let the user choose where to put it (--quick: the default name).
    # Rule from here on: the sample is only thrown away if the user said so
    # (Cancel, Ctrl+C). Any failure keeps it under its default name.
    try:
        target = default if args.quick else ask_save_path(default, fmt)
    except PickerError as exc:
        return keep_as_default(tmp, default, str(exc))
    except KeyboardInterrupt:  # Ctrl+C while the dialog is open = cancel
        tmp.unlink(missing_ok=True)
        print("\ncancelled.")
        return 130  # 128 + 2 (SIGINT): the shell convention for Ctrl+C

    if target is None:  # cancelled: throw the snapshot away
        tmp.unlink(missing_ok=True)
        print("cancelled.")
        return 0

    # Step 3: move the temp file into place.
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        move_into_place(tmp, target)
    except OSError as exc:  # e.g. a folder you can't write to, or a full disk
        return keep_as_default(tmp, default, f"could not save to {target}: {exc.strerror or exc}")
    except KeyboardInterrupt:  # Ctrl+C during a slow copy: you already chose to keep it
        print()
        return keep_as_default(tmp, default, f"interrupted while copying to {target}")
    report_saved(target)
    return 0


def move_into_place(tmp: Path, target: Path) -> None:
    """Move the snapshot to `target`, which ends up complete or untouched.

    On the same disk a rename is instant and all-or-nothing. To another
    disk (e.g. a USB stick) the file must be copied, and a copy can fail
    halfway (disk full, stick pulled out). Copying straight onto `target`
    would then leave a truncated file under the name you chose, or destroy
    the file you agreed to replace. So we copy to a hidden name next to
    `target` first, and only rename it once the copy is complete.
    """
    try:
        os.replace(tmp, target)  # same disk: instant, all-or-nothing
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:  # EXDEV = "that's another disk"
            raise
    part = target.with_name(f".scatch-{secrets.token_hex(4)}.partial{target.suffix}")
    try:
        shutil.copyfile(tmp, part)
        os.replace(part, target)  # same disk as `part`: all-or-nothing again
    except BaseException:  # any error, Ctrl+C included: leave nothing behind
        part.unlink(missing_ok=True)
        raise
    try:
        tmp.unlink()
    except OSError:
        pass  # the sample is saved; a leftover temp file is cleaned up later


def tell_daemon_saved(path: Path) -> None:
    try:  # for `scatch monitor`'s save count; not critical
        ipc.request({"cmd": "saved", "path": str(path)}, timeout=2)
    except (OSError, ValueError):
        pass


def short_folder(folder: Path) -> str:
    """The folder as shown in notifications: "~/Samples", not "/home/you/Samples"."""
    home = Path.home()
    if folder == home:
        return "~"
    if folder.is_relative_to(home):
        return f"~/{folder.relative_to(home)}"
    return str(folder)


def report_saved(path: Path) -> None:
    tell_daemon_saved(path)
    # Folder first: a phone may cut off the end of a long notification.
    notify(f"saved in {short_folder(path.parent)}: {path.name}")
    print(f"saved {path}")


def keep_as_default(tmp: Path, default: Path, reason: str) -> int:
    """Something went wrong after the snapshot: keep it rather than lose it.

    The temp file sits in the same folder as `default`, so renaming it is
    instant and needs no extra disk space.
    """
    kept = free_path(default)  # in case a file appeared there meanwhile
    try:
        tmp.rename(kept)
    except OSError as exc:
        message = (f"{reason}. The audio is still in the hidden file {tmp} "
                   f"({exc.strerror or exc}). Copy it somewhere else soon: scatch "
                   "deletes hidden temp files older than 1 hour when it starts.")
    else:
        tell_daemon_saved(kept)
        message = f"{reason}. Kept it as {kept}"
    notify(message)
    print(message)
    return 1


# ---- monitor -------------------------------------------------------------

MONITOR_USAGE = """\
scatch monitor needs one setting:

  --fps N             refreshes per second, 1 to 30
                      10 is smooth enough for a sanity check; 30 is fluid
                      but costs more CPU (shown live at the bottom of the view)

Example:
  scatch monitor --fps 10"""


def cmd_monitor(args: argparse.Namespace) -> int:
    if args.fps is None:
        print("Missing: --fps\n")
        print(MONITOR_USAGE)
        return 2
    # Imported here, not at the top, so other commands don't load rich.
    from .monitor import MAX_FPS, MIN_FPS, run
    if not MIN_FPS <= args.fps <= MAX_FPS:
        print(f"--fps must be between {MIN_FPS} and {MAX_FPS} (got {args.fps}).")
        return 2
    if not ipc.daemon_running():
        print("scatch is not running: start it with `scatch start`.")
        return 1
    return run(args.fps)


# ---- stop ----------------------------------------------------------------

STOP_WAIT_S = 300  # a save in progress is finished first; 1 h of FLAC is slow


def cmd_stop(args: argparse.Namespace) -> int:
    try:
        ipc.request({"cmd": "stop"})
    except OSError:
        if ipc.daemon_alive():
            # It exists but doesn't answer yet: during its first seconds it
            # checks that audio comes in before it opens its socket.
            print("scatch is still starting: try again in a few seconds.")
        else:
            print("scatch is not running.")
        return 1
    # The daemon replies first, then exits, after finishing any save in
    # progress. Wait until it is really gone (its lock is released), so that
    # `scatch stop && scatch start ...` can't find the old one still there.
    for i in range(STOP_WAIT_S * 10):
        if not ipc.daemon_alive():
            print("scatch stopped.")
            return 0
        if i == 20:
            print("Waiting for a save in progress to finish...")
        time.sleep(0.1)
    print(f"scatch is still shutting down, see {ipc.runtime_dir() / 'daemon.log'}")
    return 1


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
                   help="REQUIRED. Folder the save dialog opens in, and where "
                        "`scatch save --quick` saves (created after you confirm, if missing)")
    s.add_argument("--format", choices=["flac", "wav"],
                   help="REQUIRED. flac (lossless, about half the size) or wav")
    s.add_argument("--rate", type=int, default=48000, help="sample rate in Hz, 8000 to 192000 (default 48000)")
    s.add_argument("--source", default=DEFAULT_SOURCE,
                   help="PulseAudio/PipeWire source to record (default: monitor of the default output)")
    s.add_argument("-y", "--yes", action="store_true",
                   help="don't ask for confirmation of the memory use")
    s.add_argument("--foreground", action="store_true",
                   help="run in this terminal instead of the background")
    s.set_defaults(func=cmd_start)

    sv = sub.add_parser("save", help="save the buffer (opens a file picker, unless --quick)")
    sv.add_argument("--quick", action="store_true",
                    help="no dialog: save in the --dir folder under the default name")
    sv.set_defaults(func=cmd_save)
    m = sub.add_parser("monitor", help="live view of the buffer and levels (q or Ctrl+C closes it)")
    m.add_argument("--fps", type=int,
                   help="REQUIRED. Refreshes per second, 1 to 30")
    m.set_defaults(func=cmd_monitor)
    sub.add_parser("stop", help="stop capturing").set_defaults(func=cmd_stop)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:  # Ctrl+C anywhere else: no Python error dump
        print("\ncancelled.")
        return 130  # 128 + 2 (SIGINT): the shell convention for Ctrl+C
    except ipc.UnsafeDirError as exc:  # see ipc.check_private_dir
        if args.command == "save":  # may run without a terminal
            notify(f"save failed: {exc}")
        print(exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
