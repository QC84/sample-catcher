"""`scatch monitor`: a live view of the running daemon, in the terminal.

It asks the daemon for its `status` 10 times a second (`--fps` to change)
over the same socket as `scatch save`, and redraws. It only reads, so
closing it (Ctrl+C) leaves capture running.

Drawing uses `rich`: `Live` repaints a block of the terminal in place,
`Text` is a string where each piece can have its own colour.
"""

import math
import time
from pathlib import Path

from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.text import Text

from . import ipc

DEFAULT_FPS = 10
MIN_FPS, MAX_FPS = 1, 30   # above 30, terminals flicker and CPU use climbs
FLOOR_DB = -60.0             # quieter than this is drawn as silence
BARS = " ▁▂▃▄▅▆▇█"           # 9 heights, index 0 = silence


def to_db(peak: float) -> float:
    """Linear peak (1.0 = full scale) to dBFS, clamped at FLOOR_DB."""
    return max(FLOOR_DB, 20 * math.log10(peak)) if peak > 0 else FLOOR_DB


def sparkline(columns: list[float]) -> Text:
    """One block character per column, height on a dB scale.

    A dB scale (not linear) so quiet passages are still visible: -30 dBFS
    is half height instead of a barely visible 3%.
    """
    chars = []
    for peak in columns:
        frac = 1 - to_db(peak) / FLOOR_DB          # 0.0 (floor) .. 1.0 (0 dB)
        chars.append(BARS[round(frac * (len(BARS) - 1))])
    return Text("".join(chars), style="cyan")


def meter(label: str, peak: float, width: int) -> Text:
    db = to_db(peak)
    filled = round((1 - db / FLOOR_DB) * width)
    # Colour by loudness: green is comfortable, red is near clipping.
    colour = "green" if db < -12 else "yellow" if db < -3 else "red"
    text = Text(f"{label} ")
    text.append("█" * filled, style=colour)
    text.append("·" * (width - filled), style="grey37")
    text.append(f" {db:6.1f} dBFS" if db > FLOOR_DB else "   -inf dBFS")
    return text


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
                f"Clipping: ≥ 0 dBFS", style="grey50")


def render(st: dict, width: int) -> Panel:
    # What scatch was started with; rewiring in qpwgraph isn't reflected.
    source = ("default output" if st["source"] == "@DEFAULT_MONITOR@"
              else st["source"]) + ', node "scatch"'
    clip = Text(" CLIP ", style="bold white on red") if st["clip"] else Text("")
    fill_text = fill(st["filled_s"], st["capacity_s"])
    label = f"Last {st['thresholds']['activity_s']} s "
    lines = [
        status_line(st),
        verdict(st),
        Text(""),
        Text.assemble(meter("L", st["peak"][0], width - 20), "  ", clip),
        meter("R", st["peak"][-1], width - 20),
        Text(""),
        Text.assemble("Buffer    ", fill_bar(st["filled_s"], st["capacity_s"],
                                            width - 12 - len(fill_text)), "  ", fill_text),
        Text.assemble(label, sparkline(st["activity"])),
        Text(""),
        Text(f"Source  {source}"),
        Text(f"Format  {st['format']}, {st['rate']} Hz, 24-bit   "
             f"RAM {st['ram_bytes'] / 1024**2:.0f} MB"),
        Text(f"Folder  {st['dir']}"),
        Text(f"Saves   {st['saves']}"
             + (f"   last: {Path(st['last_file']).name}" if st["last_file"] else "")),
        Text(""),
        thresholds_line(st["thresholds"]),
    ]
    return Panel(Group(*lines), title="scatch monitor",
                 subtitle="Ctrl+C closes this view, capture keeps running")


def run(fps: int = DEFAULT_FPS) -> int:
    console = Console()
    try:
        with Live(console=console, auto_refresh=False) as live:
            next_frame = time.monotonic()
            while True:
                # Panel border + padding take 4 columns.
                width = max(30, console.width - 4)
                try:
                    # The activity line starts after its 10-character label.
                    st = ipc.request({"cmd": "status", "width": width - 10}, timeout=5)
                except (OSError, ConnectionError, ValueError):
                    live.stop()
                    console.print("scatch is not running.")
                    return 1
                live.update(render(st, width), refresh=True)
                # Sleep until the next frame is due, minus the time spent
                # asking and drawing, so the rate stays at `fps`.
                # After a stall (e.g. while a save is encoding), don't rush
                # to catch up: restart the schedule from now.
                next_frame = max(next_frame + 1 / fps, time.monotonic())
                time.sleep(max(0.0, next_frame - time.monotonic()))
    except KeyboardInterrupt:
        return 0
