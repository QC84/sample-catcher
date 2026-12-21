"""Draw the monitor view from a fake status, without a daemon or a TTY."""

import io

from rich.console import Console

from scatch import monitor
from scatch.daemon import THRESHOLDS

STATUS = {
    "ok": True, "filled_s": 75, "capacity_s": 120, "ram_bytes": 46 * 1024**2,
    "sample_format": "24-bit",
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


def test_capture_stopped_warning():
    text = draw(capturing=False, stopped_s=125.0,
                stopped_reason="the computer's sound system restarted")
    assert "NOT RECORDING" in text and "stopped recording 2 minutes ago" in text
    assert "Why: the computer's sound system restarted." in text and "recorded before that is kept" in text
    assert "● RECORDING" not in text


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


def test_fps_is_required(capsys):
    from scatch import cli
    assert cli.main(["monitor"]) == 2
    out = capsys.readouterr().out
    assert "Missing: --fps\n" in out and "Example:" in out


def test_cpu_meter(monkeypatch):
    clock = {"wall": 100.0, "cpu": 5.0}
    monkeypatch.setattr(monitor.time, "monotonic", lambda: clock["wall"])
    monkeypatch.setattr(monitor.time, "process_time", lambda: clock["cpu"])
    meter = monitor.CpuMeter()
    for i in range(1, 31):              # 30 frames in 1 s, using 0.021 s of CPU
        clock["wall"] = 100.0 + i / 30  # computed, not summed: no float drift
        clock["cpu"] = 5.0 + 0.021 * i / 30
        meter.frame()
    assert meter.text == "Monitor: 30 fps · 2.1% CPU"


def test_perf_line_is_drawn():
    assert "Monitor: 10 fps · 0.5% CPU" in draw_perf("Monitor: 10 fps · 0.5% CPU")


def draw_perf(perf: str) -> str:
    out = io.StringIO()
    Console(file=out, width=100).print(monitor.render(STATUS, 96, perf))
    return out.getvalue()


def test_meter_colour_thresholds_are_shown():
    assert "Meters: yellow from -12 dBFS, red from -3 dBFS" in draw()
