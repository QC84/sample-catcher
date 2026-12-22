"""Draw the monitor view from a fake status, without a daemon or a TTY."""

import io

from rich.console import Console

from scatch import monitor
from scatch.daemon import THRESHOLDS

STATUS = {
    "ok": True, "filled_s": 75, "capacity_s": 120, "ram_bytes": 46 * 1024**2,
    "sample_format": "24-bit",
    "source": "@DEFAULT_MONITOR@", "format": "flac", "rate": 48000, "dir": "/home/q/Samples",
    "level_db": [-6.0, 0.0], "marker_db": [-3.0, 0.0], "clip": True, "silent_s": 0.0, "peak_window": 0.5,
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


def test_meter_moves_in_eighths_of_a_character():
    # 60 characters for 60 dB: 1 dB per character.
    assert monitor.meter("L", -50.0, -60.0, 60).plain == "L " + "█" * 10 + "·" * 50
    assert monitor.meter("L", -49.5, -60.0, 60).plain == "L " + "█" * 10 + "▌" + "·" * 49
    assert monitor.meter("L", -120.0, -120.0, 60).plain == "L " + "·" * 60   # silence


def test_meter_marker():
    assert monitor.meter("L", -50.0, -40.0, 60).plain == (
        "L " + "█" * 10 + "·" * 10 + "│" + "·" * 39)
    assert "│" not in monitor.meter("L", -50.0, -50.5, 60).plain   # covered by the bar


def test_meter_never_outgrows_its_width():
    # Float audio can go above 0 dBFS.
    for level in (-60, -59.9, -12, -0.05, 0, 6):
        for marker in (level, level + 3):
            assert len(monitor.meter("L", level, marker, 46).plain) == 2 + 46


def test_meter_colour_depends_on_the_place():
    text = monitor.meter("L", 0.0, 0.0, 60)
    colours = {str(span.style): text.plain[span.start:span.end] for span in text.spans}
    assert colours == {"green": "█" * 48, "yellow": "█" * 9, "red": "█" * 3}


def test_scale():
    ticks, values = monitor.scale(60).plain.split("\n")
    assert values.split() == ["-60", "-48", "-36", "-24", "-12", "0", "dBFS"]
    assert [i - 2 for i, c in enumerate(ticks) if c == "╵"] == [0, 12, 24, 36, 48, 59]
    # Narrow terminal: fewer values, still apart from each other.
    assert monitor.scale(20).plain.split("\n")[1].split() == ["-60", "-30", "0", "dBFS"]


def test_row_above_the_meters_changes_at_every_frame():
    # Otherwise Konsole leaves a fine line there (see refreshed_blank_row).
    def rows(frame: int, columns: int) -> list[str]:
        out = io.StringIO()
        view = monitor.render(STATUS, max(30, columns - 4), frame=frame)
        Console(file=out, width=columns).print(view)
        return out.getvalue().splitlines()

    for columns in (100, 34, 25):          # 25: narrower than the view is made for
        first, second, third = (rows(frame, columns) for frame in range(3))
        above = next(i for i, row in enumerate(first) if row.startswith("│ L ")) - 1
        assert first[above] != second[above] and first == third
        # It still looks empty, and nothing else moves.
        assert second[above].replace("\u00a0", " ") == first[above]
        assert first[above].strip("│ ") == ""
        assert first[:above] + first[above + 1:] == second[:above] + second[above + 1:]


def test_view_fits_narrow_terminals():
    for width in (30, 40, 56, 96):          # `width` as computed by run()
        for line in (monitor.meter("L", 0, 0, width - 10).plain + "  CLIP ",
                     *monitor.scale(width - 10).plain.split("\n")):
            assert len(line) <= width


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
