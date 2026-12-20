"""Check the parec command line we build, without running it."""

from scatch.daemon import parec_cmd


def test_parec_cmd():
    cmd = parec_cmd("@DEFAULT_MONITOR@", 48000, 2)
    assert cmd[0] == "parec"
    assert {"--device=@DEFAULT_MONITOR@", "--format=float32le", "--raw",
            "--rate=48000", "--channels=2"} <= set(cmd)
    assert "--property=node.name=scatch" in cmd   # findable in qpwgraph


def test_never_falls_back_to_another_source():
    # Missing target: fail instead of recording the default input (the mic).
    for source in ("@DEFAULT_MONITOR@", "alsa_input.usb-mic"):
        assert "--property=node.dont-fallback=true" in parec_cmd(source, 48000, 2)


def test_default_source_only_ever_targets_an_output_monitor():
    cmd = parec_cmd("@DEFAULT_MONITOR@", 48000, 2)
    assert "--property=stream.capture.sink=true" in cmd
    assert "--property=node.dont-reconnect=true" not in cmd


def test_named_source_is_never_replaced():
    cmd = parec_cmd("alsa_input.usb-mic", 48000, 2)
    assert "--property=node.dont-reconnect=true" in cmd
    assert "--property=stream.capture.sink=true" not in cmd
