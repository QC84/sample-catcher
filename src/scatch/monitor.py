"""`scatch monitor`: a live view of the running daemon, in the terminal.

It asks the daemon for its `status` 10 times a second (`--fps` to change) over the same socket
as `scatch save`, and redraws. It only reads, so closing it (Ctrl+C) leaves
capture running.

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


def waveform(columns: list[float]) -> Text:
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


def render(st: dict, width: int) -> Panel:
    # What scatch was started with; rewiring in qpwgraph isn't reflected.
    source = ("default output" if st["source"] == "@DEFAULT_MONITOR@"
              else st["source"]) + ', node "scatch"'
    clip = Text(" CLIP ", style="bold white on red") if st["clip"] else Text("")
    lines = [
        waveform(st["waveform"]),
        Text(f"{'oldest':<{width - 6}}newest", style="grey50"),
        Text(""),
        Text.assemble(meter("L", st["peak"][0], width - 20), "  ", clip),
        meter("R", st["peak"][-1], width - 20),
        Text(""),
        Text(f"Buffer  {fill(st['filled_s'], st['capacity_s'])}"
             f"   RAM {st['ram_bytes'] / 1024**2:.0f} MB"),
        Text(f"Source  {source}"),
        Text(f"Format  {st['format']}, {st['rate']} Hz, 24-bit   Folder {st['dir']}"),
        Text(f"Saves   {st['saves']}"
             + (f"   last: {Path(st['last_file']).name}" if st["last_file"] else "")),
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
                    st = ipc.request({"cmd": "status", "width": width}, timeout=5)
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
