"""Check the pw-record command line we build, without running it."""

import json

from scatch.daemon import pw_record_cmd


def props(cmd: list[str]) -> dict:
    flag = next(a for a in cmd if a.startswith("--properties="))
    return json.loads(flag.removeprefix("--properties="))


def test_default_links_to_speaker_monitor():
    cmd = pw_record_cmd(48000, 2, "default")
    assert cmd[0] == "pw-record"
    assert not any(a.startswith("--target") for a in cmd)  # WirePlumber picks
    assert props(cmd)["stream.capture.sink"] is True  # monitor, not mic
    assert props(cmd)["node.name"] == "scatch"


def test_none_leaves_node_unlinked():
    cmd = pw_record_cmd(48000, 2, "none")
    assert "--target=0" in cmd                        # 0 = don't link
    assert props(cmd)["stream.capture.sink"] is False
    assert props(cmd)["node.name"] == "scatch"


def test_raw_float_to_stdout():
    cmd = pw_record_cmd(44100, 2, "default")
    assert {"--raw", "--format=f32", "--rate=44100", "--channels=2"} <= set(cmd)
    assert cmd[-1] == "-"
