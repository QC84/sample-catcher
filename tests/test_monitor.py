"""Draw the monitor view from a fake status, without a daemon or a TTY."""

import io

from rich.console import Console

from scatch import monitor

STATUS = {
    "filled_s": 75, "capacity_s": 120, "ram_bytes": 46 * 1024**2,
    "source": "@DEFAULT_MONITOR@", "format": "flac", "rate": 48000, "dir": "/home/q/Samples",
    "peak": [0.5, 1.0], "clip": True, "waveform": [0.0, 0.001, 0.03, 1.0],
    "saves": 2, "last_file": "/home/q/Samples/kick.flac",
}


def test_to_db():
    assert monitor.to_db(1.0) == 0
    assert round(monitor.to_db(0.5)) == -6
    assert monitor.to_db(0) == monitor.FLOOR_DB


def test_fill():
    assert monitor.fill(45, 3600) == "45/3600s (1%)"
    assert monitor.fill(3600, 3600) == "3600/3600s (100%)"


def test_waveform_heights():
    # silence -> blank, -60 dB -> blank, ~-30 dB -> middle, 0 dB -> full
    assert monitor.waveform([0.0, 0.001, 0.0316, 1.0]).plain == "  ▄█"


def test_render_shows_everything():
    out = io.StringIO()
    Console(file=out, width=80).print(monitor.render(STATUS, 76))
    text = out.getvalue()
    for expected in ("75/120s (62%)", "46 MB", "CLIP", "-6.0 dBFS",
                     "default output", "Saves   2", "kick.flac"):
        assert expected in text


def test_fps_out_of_range(capsys):
    from scatch import cli
    assert cli.main(["monitor", "--fps", "0"]) == 2
    assert cli.main(["monitor", "--fps", "31"]) == 2
    assert "--fps must be between 1 and 30" in capsys.readouterr().out
