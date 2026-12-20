"""Draw the monitor view from a fake status, without a daemon or a TTY."""

import io

from rich.console import Console

from scatch import monitor
from scatch.daemon import THRESHOLDS

STATUS = {
    "filled_s": 75, "capacity_s": 120, "ram_bytes": 46 * 1024**2,
    "source": "@DEFAULT_MONITOR@", "format": "flac", "rate": 48000, "dir": "/home/q/Samples",
    "peak": [0.5, 1.0], "clip": True, "silent_s": 0.0, "peak_window": 0.5,
    "thresholds": THRESHOLDS,
    "saves": 2, "last_file": "/home/q/Samples/kick.flac",
}


def draw(**changes) -> str:
    out = io.StringIO()
    Console(file=out, width=100).print(monitor.render(STATUS | changes, 96))
    return out.getvalue()


def test_to_db():
    assert monitor.to_db(1.0) == 0
    assert round(monitor.to_db(0.5)) == -6
    assert monitor.to_db(0) == monitor.FLOOR_DB


def test_fill():
    assert monitor.fill(45, 3600) == "45/3600s (1%)"
    assert monitor.fill(3600, 3600) == "3600/3600s (100%)"


def test_render_shows_everything():
    text = draw()
    for expected in ("● RECORDING", "Level OK", "75/120s (62%)", "46 MB", "CLIP",
                     "-6.0 dBFS", "default output", "Saves   2", "kick.flac",
                     "Silent: < -60 dBFS for 5 s", "Too quiet: peak < -30 dBFS over 10 s"):
        assert expected in text, expected


def test_silent_warning():
    assert "⚠ SILENT for 12s" in draw(silent_s=12.0)
    assert "● RECORDING" in draw(silent_s=4.0)   # under the 5 s threshold


def test_gain_verdicts():
    assert "Too quiet" in draw(peak_window=0.01)    # -40 dBFS
    assert "CLIPPING" in draw(peak_window=1.2)


def test_fps_out_of_range(capsys):
    from scatch import cli
    assert cli.main(["monitor", "--fps", "0"]) == 2
    assert cli.main(["monitor", "--fps", "31"]) == 2
    assert "--fps must be between 1 and 30" in capsys.readouterr().out


def test_wait_for_q():
    import os
    read_end, write_end = os.pipe()        # a fake keyboard
    assert monitor.wait_for_q(read_end, 0.01) is False   # nothing typed
    os.write(write_end, b"x")
    assert monitor.wait_for_q(read_end, 0.01) is False   # other keys ignored
    os.write(write_end, b"q")
    assert monitor.wait_for_q(read_end, 0.01) is True
    os.close(read_end)
    os.close(write_end)
