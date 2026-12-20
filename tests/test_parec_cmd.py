"""Check the parec command line we build, without running it."""

from scatch.daemon import parec_cmd


def test_parec_cmd():
    cmd = parec_cmd("@DEFAULT_MONITOR@", 48000, 2)
    assert cmd[0] == "parec"
    assert {"--device=@DEFAULT_MONITOR@", "--format=float32le", "--raw",
            "--rate=48000", "--channels=2"} <= set(cmd)
    assert "--property=node.name=scatch" in cmd   # findable in qpwgraph


MONITORS = ("@DEFAULT_MONITOR@", "alsa_output.pci-0000_00_1f.3.analog-stereo.monitor")


def test_monitors_only_ever_target_outputs():
    # If WirePlumber picks a target itself, it chooses among outputs: never a mic.
    for source in MONITORS:
        assert "--property=stream.capture.sink=true" in parec_cmd(source, 48000, 2)


def test_monitors_survive_graph_changes():
    # Regression: with node.dont-fallback, a volume key press made PipeWire
    # kill the stream ("Stream error: Entity killed") and scatch stopped.
    for source in MONITORS:
        cmd = parec_cmd(source, 48000, 2)
        assert "--property=node.dont-fallback=true" not in cmd
        assert "--property=node.dont-reconnect=true" not in cmd


def test_named_input_is_never_replaced():
    # Missing at start: fail. Gone later: stop. Never a substitute.
    cmd = parec_cmd("alsa_input.usb-mic", 48000, 2)
    assert "--property=node.dont-fallback=true" in cmd
    assert "--property=node.dont-reconnect=true" in cmd
    assert "--property=stream.capture.sink=true" not in cmd
