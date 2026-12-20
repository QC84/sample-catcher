"""Check the parec command line we build, without running it."""

from scatch.daemon import parec_cmd


def test_parec_cmd():
    cmd = parec_cmd("@DEFAULT_MONITOR@", 48000, 2)
    assert cmd[0] == "parec"
    assert {"--device=@DEFAULT_MONITOR@", "--format=float32le", "--raw",
            "--rate=48000", "--channels=2"} <= set(cmd)
    assert "--property=node.name=scatch" in cmd   # findable in qpwgraph
