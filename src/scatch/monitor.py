"""`scatch monitor`: a live view of the running daemon, in the terminal.

It asks the daemon for its `status` `--fps` times a second
over the same socket as `scatch save`, and redraws. It only reads, so
closing it (q or Ctrl+C) leaves capture running.

Drawing uses `rich`: `Live` repaints a block of the terminal in place,
`Text` is a string where each piece can have its own colour.
"""

import itertools
import math
import os
import select
import signal
import sys
import termios
import time
import tty
from contextlib import contextmanager
from pathlib import Path

from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.text import Text

from . import ipc
from .cli import stopped_explanation

MIN_FPS, MAX_FPS = 1, 30   # above 30, terminals flicker and CPU use climbs
FLOOR_DB = -60.0             # quieter than this is drawn as silence
YELLOW_DB, RED_DB = -12.0, -3.0   # meter colours: green below, yellow, then red
PARTIAL_BLOCKS = "▏▎▍▌▋▊▉"   # 1/8 to 7/8 of a character, filled from the left


def to_db(peak: float) -> float:
    """Linear peak (1.0 = full scale) to dBFS, clamped at FLOOR_DB."""
    return max(FLOOR_DB, 20 * math.log10(peak)) if peak > 0 else FLOOR_DB


def position(db: float) -> float:
    """Where a level sits on the meter: 0.0 = left end (FLOOR_DB), 1.0 = 0 dBFS."""
    return min(1.0, max(0.0, 1 - db / FLOOR_DB))


def meter(label: str, level: float, marker: float, width: int) -> Text:
    """One level bar, `width` characters long, with its peak marker.

    Whole characters alone would move in steps of about 1 dB, which looks
    jerky. The last one is therefore a partial block, one of PARTIAL_BLOCKS,
    which makes the steps 8 times smaller.
    """
    full, eighths = divmod(round(position(level) * width * 8), 8)
    bar = "█" * full + (PARTIAL_BLOCKS[eighths - 1] if eighths else "")
    # The colour depends on the place along the bar, not on the current level:
    # green is comfortable, red is near clipping.
    yellow, red = (round(position(db) * width) for db in (YELLOW_DB, RED_DB))
    text = Text(f"{label} ")
    text.append(bar[:yellow], style="green")
    text.append(bar[yellow:red], style="yellow")
    text.append(bar[red:], style="red")
    rest = "·" * (width - len(bar))
    at = min(width - 1, int(position(marker) * width)) - len(bar)
    if marker > FLOOR_DB and at >= 0:  # otherwise the bar covers it
        text.append(rest[:at], style="grey37")
        text.append("│", style="bold bright_white")
        rest = rest[at + 1:]
    text.append(rest, style="grey37")
    return text


def refreshed_blank_row(frame: int, width: int) -> Text:
    """The empty row above the bars. Workaround for a Konsole display bug.

    With a fractional display scale (such as 125%), Konsole draws the bar
    characters slightly too tall, into the row above. It only redraws rows
    whose content changed, so an empty row would keep that fine line on
    screen. Alternating normal and non-breaking spaces looks the same, but
    changes the row at every frame, so Konsole redraws it and the line goes.

    Only the row above L needs this: the one above R is the L bar itself.
    Drawing the bar as coloured background instead was tried: the partial
    block at its end still left the line.
    """
    # no_wrap + crop: always one row, even in a terminal narrower than `width`.
    return Text(" \u00a0"[frame % 2] * width, no_wrap=True, overflow="crop")


def scale(width: int) -> Text:
    """The graduation under the bars: a line of ticks, then their dBFS values."""
    step = 12 if width >= 30 else 30  # fewer values when they would touch
    ticks, values = [" "] * width, [" "] * width
    for db in range(int(FLOOR_DB), 1, step):
        at = min(width - 1, round(position(db) * width))
        ticks[at] = "╵"
        start = max(0, at - len(str(db)) // 2)  # centred under its tick
        values[start:start + len(str(db))] = str(db)
    # Two spaces: the bars start after "L " and "R ".
    return Text(f"  {''.join(ticks)}\n  {''.join(values)} dBFS", style="grey62")


def fill(filled: float, capacity: float) -> str:
    """Buffer fill, e.g. "45/3600s (1%)"."""
    return f"{filled:.0f}/{capacity:.0f}s ({100 * filled / capacity:.0f}%)"


def fill_bar(filled: float, capacity: float, width: int) -> Text:
    done = round(width * filled / capacity)
    bar = Text("━" * done, style="cyan")
    bar.append("─" * (width - done), style="grey37")
    return bar


def status_line(st: dict) -> Text:
    """The lens-cap check: is anything coming in at all?"""
    if not st.get("capturing", True):
        # parec ended on its own: nothing new arrives, the buffer is kept.
        return Text.assemble(
            Text("■ NOT RECORDING", style="bold white on red"),
            Text("\n" + stopped_explanation(st) + "\n"
                 "What it recorded before that is kept: save it with `scatch save`.\n"
                 "To record again: "
                 "`scatch stop`, then `scatch start`.", style="red"))
    th = st["thresholds"]
    if st["silent_s"] > th["silence_after_s"]:
        return Text(f"⚠ SILENT for {st['silent_s']:.0f}s", style="bold white on red")
    return Text("● RECORDING", style="bold green")


def verdict(st: dict) -> Text:
    """Gain check over the last few seconds."""
    th = st["thresholds"]
    db = to_db(st["peak_window"])
    detail = Text(f"  (peak {db:.1f} dBFS over the last {th['window_s']} s)", style="grey50")
    if st["peak_window"] >= 1.0:
        label = Text("CLIPPING", style="bold white on red")
    elif db < th["quiet_dbfs"]:
        label = Text("Too quiet", style="bold yellow")
    else:
        label = Text("Level OK", style="bold green")
    return Text.assemble(label, detail)


def thresholds_line(th: dict) -> Text:
    return Text(f"Silent: < {th['silence_dbfs']:g} dBFS for {th['silence_after_s']} s · "
                f"Too quiet: peak < {th['quiet_dbfs']:g} dBFS over {th['window_s']} s · "
                f"Clipping: ≥ 0 dBFS\n"
                f"Meters: yellow from {YELLOW_DB:g} dBFS, red from {RED_DB:g} dBFS", style="grey50")


class CpuMeter:
    """Measures this process's own CPU use and real frame rate.

    `time.process_time()` counts CPU seconds this process has used;
    `time.monotonic()` counts real seconds. CPU seconds / real seconds over
    the last second = share of one CPU core, e.g. 0.021 -> 2.1%.
    It can't see the CPU your terminal app spends drawing the text.
    """

    def __init__(self) -> None:
        self.text = "Monitor: measuring..."
        self._frames = 0
        self._wall = time.monotonic()
        self._cpu = time.process_time()

    def frame(self) -> None:
        self._frames += 1
        wall, cpu = time.monotonic(), time.process_time()
        elapsed = wall - self._wall
        if elapsed >= 1.0:  # refresh the figures once a second
            self.text = (f"Monitor: {self._frames / elapsed:.0f} fps · "
                         f"{100 * (cpu - self._cpu) / elapsed:.1f}% CPU")
            self._frames, self._wall, self._cpu = 0, wall, cpu


def render(st: dict, width: int, perf: str = "", frame: int = 0) -> Panel:
    # What scatch was started with; rewiring in qpwgraph isn't reflected.
    source = ("default output" if st["source"] == ipc.DEFAULT_SOURCE
              else st["source"]) + ', node "scatch"'
    clip = Text(" CLIP ", style="bold white on red") if st["clip"] else Text("")
    fill_text = fill(st["filled_s"], st["capacity_s"])
    lines = [
        status_line(st),
        verdict(st),
        refreshed_blank_row(frame, width),
        # 10 columns are kept for "L " before the bar and " CLIP " after it.
        Text.assemble(meter("L", st["level_db"][0], st["marker_db"][0], width - 10), " ", clip),
        meter("R", st["level_db"][-1], st["marker_db"][-1], width - 10),
        scale(width - 10),
        Text(""),
        Text.assemble("Buffer    ", fill_bar(st["filled_s"], st["capacity_s"],
                                            width - 12 - len(fill_text)), "  ", fill_text),
        Text(""),
        Text(f"Source  {source}"),
        Text(f"Format  {st['format']}, {st['rate']} Hz, {st['sample_format']}   "
             f"RAM {st['ram_bytes'] / 1024**2:.0f} MB"),
        Text(f"Folder  {st['dir']}"),
        Text(f"Saves   {st['saves']}"
             + (f"   last: {Path(st['last_file']).name}" if st["last_file"] else "")),
        Text(""),
        thresholds_line(st["thresholds"]),
        Text(perf, style="grey50"),
    ]
    return Panel(Group(*lines), title="scatch monitor",
                 subtitle="q or Ctrl+C closes this view, capture keeps running")


def raise_interrupt(signum, frame):
    raise KeyboardInterrupt


@contextmanager
def keyboard_cbreak():
    """Stop typed keys from being printed over the view; restore on exit.

    A terminal normally *echoes* what you type and buffers it until Enter
    ("canonical mode"). Both make keys appear on top of the live view.
    `tty.setcbreak` turns echo and line buffering off, but keeps Ctrl+C
    working. `termios` saves and restores the exact previous settings.
    """
    if not sys.stdin.isatty():  # e.g. piped input: nothing to protect
        yield None
        return
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        yield fd
    finally:
        # TCSAFLUSH also throws away keys typed meanwhile, so they don't
        # spill into your shell prompt after quitting.
        termios.tcsetattr(fd, termios.TCSAFLUSH, saved)


def wait_for_q(fd: int | None, seconds: float) -> bool:
    """Wait up to `seconds`; return True if "q" was pressed meanwhile.

    `select` sleeps until stdin has a key to read or the time is up, so
    this is also the pause between frames.
    """
    if fd is None:
        time.sleep(seconds)
        return False
    ready, _, _ = select.select([fd], [], [], seconds)
    return bool(ready) and os.read(fd, 32).lower().startswith(b"q")


def run(fps: int) -> int:
    console = Console()
    # `kill` (SIGTERM) normally ends Python without cleanup; turning it into
    # KeyboardInterrupt makes it exit through the same tidy path as Ctrl+C.
    signal.signal(signal.SIGTERM, raise_interrupt)
    try:
        # screen=True draws in the terminal's "alternate screen" (like less
        # or htop) with the cursor hidden; on exit your previous terminal
        # content comes back untouched.
        with keyboard_cbreak() as fd, \
                Live(console=console, screen=True, auto_refresh=False) as live:
            next_frame = time.monotonic()
            meter = CpuMeter()
            for frame in itertools.count():  # 0, 1, 2... until you quit
                # Panel border + padding take 4 columns.
                width = max(30, console.width - 4)
                try:
                    st = ipc.request({"cmd": "status"}, timeout=5)
                except (OSError, ConnectionError, ValueError):
                    live.stop()
                    console.print("scatch is not running.")
                    return 1
                if not st.get("ok"):  # the daemon reported an error
                    live.stop()
                    console.print(f"scatch error: {st.get('error')}")
                    return 1
                live.update(render(st, width, meter.text, frame), refresh=True)
                meter.frame()
                # Wait until the next frame is due, minus the time spent
                # asking and drawing, so the rate stays at `fps`.
                # After a stall (e.g. while a save is encoding), don't rush
                # to catch up: restart the schedule from now.
                next_frame = max(next_frame + 1 / fps, time.monotonic())
                if wait_for_q(fd, max(0.0, next_frame - time.monotonic())):
                    return 0
    except KeyboardInterrupt:
        return 0
