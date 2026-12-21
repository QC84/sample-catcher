"""Start-up and capture robustness, with a fake parec (no sound card needed)."""

import io
import types

import numpy as np
import pytest
import soundfile as sf

from scatch import cli, daemon, ipc
from scatch.daemon import Daemon
from scatch.ringbuffer import RingBuffer

RATE = 48000


@pytest.fixture(autouse=True)
def private_runtime_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))


@pytest.fixture(autouse=True)
def notifications(monkeypatch):
    """Record desktop notifications instead of showing them on your screen."""
    sent: list[str] = []
    monkeypatch.setattr(daemon, "notify", sent.append)
    return sent


def fake_parec(chunks: list[bytes], exit_code: int | None = None):
    """Something that looks like a Popen: .stdout.read1() and .poll()."""
    stream = io.BytesIO(b"".join(chunks))
    sizes = iter(len(c) for c in chunks)
    # read1 returns one chunk per call, like a pipe delivering pieces.
    stream.read1 = lambda n: stream.read(next(sizes, 0))
    return types.SimpleNamespace(stdout=stream, poll=lambda: exit_code,
                                 terminate=lambda: None)


def make_daemon() -> Daemon:
    return Daemon(1.0, RATE, 2, ipc.runtime_dir(), "flac", "unused")


def frames_bytes(values: list[float]) -> bytes:
    """Stereo frames whose L and R both hold the given values."""
    return np.repeat(np.array(values, np.float32), 2).tobytes()


# ---- M5: capture thread ------------------------------------------------------

def test_capture_reassembles_frames_split_across_reads():
    d = make_daemon()
    data = frames_bytes([0.1, 0.2, 0.3])          # 3 frames = 24 bytes
    d.parec = fake_parec([data[:5], data[5:13], data[13:]])  # cut mid-sample
    d._capture_loop()                              # runs until the fake EOF
    assert d.buffer.snapshot()[:, 0].tolist() == pytest.approx([0.1, 0.2, 0.3])


def test_parec_exit_keeps_the_daemon_and_its_buffer(capsys, notifications):
    # E.g. PipeWire restarted: the audio before that moment must survive.
    d = make_daemon()
    d.parec = fake_parec([frames_bytes([0.1, 0.2])])
    d._capture_loop()
    assert d.running is True                       # still answering clients
    assert d.capturing is False
    assert d.buffer.snapshot()[:, 0].tolist() == pytest.approx([0.1, 0.2])
    assert "parec stopped unexpectedly" in capsys.readouterr().out
    assert len(notifications) == 1 and "recorded before that is kept" in notifications[0]


def test_status_and_save_after_capture_stopped():
    d = make_daemon()
    d.parec = fake_parec([frames_bytes([0.1] * 100)])
    d._capture_loop()
    st = d.status()
    assert st["capturing"] is False
    assert "sound system restarted" in st["stopped_reason"]
    assert "parec" not in st["stopped_reason"]     # shown to users: plain words
    assert st["stopped_s"] >= 0
    reply = d.snapshot_to_temp()                   # saving still works
    assert reply["ok"] and reply["capturing"] is False
    assert len(sf.read(reply["path"])[0]) == 100


def test_status_while_capturing():
    st = make_daemon().status()
    assert st["capturing"] is True and "stopped_reason" not in st


def test_failure_at_start_up_is_not_notified(notifications):
    # Before the first audio there is no buffer to keep: `scatch start`
    # reports the failure itself, no notification needed.
    d = make_daemon()
    d.parec = fake_parec([], exit_code=1)
    d._capture_loop()
    assert d.capturing is False
    assert d.wait_until_capturing(0.2) == "failed"
    assert notifications == []


def test_normal_stop_is_not_logged_as_a_failure(capsys):
    d = make_daemon()
    d.parec = fake_parec([])
    d.running = False                               # as after `scatch stop`
    d._capture_loop()
    assert "unexpectedly" not in capsys.readouterr().out
    assert d.capturing is True                      # a requested stop isn't a failure


def test_unexpected_error_stops_capture_but_not_the_daemon(monkeypatch, capsys):
    d = make_daemon()
    terminated = []
    d.parec = fake_parec([frames_bytes([0.1])] * 3)
    d.parec.terminate = lambda: terminated.append(True)

    def broken(frames):
        raise RuntimeError("boom")
    monkeypatch.setattr(d, "feed_envelope", broken)
    d._capture_loop()                               # must not raise
    assert d.running is True and d.capturing is False
    assert terminated                               # parec doesn't keep running for nothing
    assert "capture failed: RuntimeError('boom')" in capsys.readouterr().out  # log: details
    assert "unexpected error" in d.stopped_reason                              # user: plain


# ---- M4: don't announce a daemon whose parec just failed ----------------------

def test_wait_until_capturing_audio():
    d = make_daemon()
    d.parec = fake_parec([], exit_code=None)
    d.first_audio.set()
    assert d.wait_until_capturing(1) == "audio"


def test_wait_until_capturing_parec_failed():
    d = make_daemon()
    d.parec = fake_parec([], exit_code=1)           # e.g. wrong --source
    assert d.wait_until_capturing(1) == "failed"


def test_wait_until_capturing_timeout():
    d = make_daemon()
    d.parec = fake_parec([], exit_code=None)        # alive but silent
    assert d.wait_until_capturing(0.2) == "timeout"


def test_daemon_exits_when_parec_fails(monkeypatch, tmp_path):
    def start(self):
        self.parec = fake_parec([], exit_code=1)
    monkeypatch.setattr(Daemon, "start_capture", start)
    monkeypatch.setattr(Daemon, "serve", lambda self: pytest.fail("socket opened"))
    with pytest.raises(SystemExit) as exit_info:
        daemon.main(["--seconds", "1", "--dir", str(tmp_path)])
    assert exit_info.value.code == 1


def test_parec_gets_its_own_process_group(monkeypatch):
    seen = {}

    def fake_popen(cmd, **kwargs):
        seen.update(kwargs)
        return fake_parec([])
    monkeypatch.setattr(daemon.subprocess, "Popen", fake_popen)
    make_daemon().start_capture()
    assert seen["process_group"] == 0


# ---- M6: --rate --------------------------------------------------------------

@pytest.mark.parametrize("rate", ["0", "39", "-48000", "1000000"])
def test_bad_rate_is_refused(rate, tmp_path, capsys):
    argv = ["start", "--buffer", "2m", "--dir", str(tmp_path), "--format", "flac",
            "--rate", rate, "-y"]
    assert cli.main(argv) == 2
    assert "--rate must be between 8000 and 192000 Hz" in capsys.readouterr().out


def test_ring_buffer_refuses_zero_capacity():
    with pytest.raises(ValueError):
        RingBuffer(0, 2)


# ---- M7: foreground runs the daemon in this process ---------------------------

def test_foreground_runs_daemon_in_process(monkeypatch, tmp_path):
    seen = {}

    def fake_main(argv):
        seen["argv"] = argv
        raise SystemExit(0)
    monkeypatch.setattr(daemon, "main", fake_main)
    monkeypatch.setattr(cli.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    monkeypatch.setattr(cli, "default_output_name", lambda: None)
    monkeypatch.setattr(cli.subprocess, "Popen",
                        lambda *a, **k: pytest.fail("spawned a child process"))
    argv = ["start", "--buffer", "2m", "--dir", str(tmp_path), "--format", "wav",
            "-y", "--foreground"]
    assert cli.main(argv) == 0
    assert seen["argv"][:2] == ["--seconds", "120.0"]


# ---- unknown --source must never end up recording the microphone -------------

PACTL_OUTPUT = (
    "55\talsa_output.pci-0000_00_1f.3.analog-stereo.monitor\tPipeWire\tfloat32le 2ch 48000Hz\tSUSPENDED\n"
    "56\talsa_input.pci-0000_00_1f.3.analog-stereo\tPipeWire\ts32le 2ch 48000Hz\tSUSPENDED\n"
)


def test_list_sources_parses_pactl(monkeypatch):
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(stdout=PACTL_OUTPUT))
    assert cli.list_sources() == ["alsa_output.pci-0000_00_1f.3.analog-stereo.monitor",
                                  "alsa_input.pci-0000_00_1f.3.analog-stereo"]


def test_unknown_source_is_refused(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "list_sources", lambda: ["alsa_output.x.monitor"])
    monkeypatch.setattr(cli.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    monkeypatch.setattr(cli.subprocess, "Popen",
                        lambda *a, **k: pytest.fail("daemon started"))
    argv = ["start", "--buffer", "2m", "--dir", str(tmp_path), "--format", "flac",
            "-y", "--source", "does-not-exist"]
    assert cli.main(argv) == 1
    out = capsys.readouterr().out
    assert "Unknown source 'does-not-exist'" in out
    assert "alsa_output.x.monitor" in out          # lists what you can use


def test_known_and_default_sources_pass(monkeypatch):
    monkeypatch.setattr(cli, "list_sources", lambda: ["alsa_output.x.monitor"])
    assert cli.check_source("alsa_output.x.monitor")
    assert cli.check_source(cli.DEFAULT_SOURCE)


def test_source_check_skipped_when_pactl_is_missing(monkeypatch):
    # The daemon's no-fallback property is then the only guard.
    monkeypatch.setattr(cli, "list_sources", lambda: None)
    assert cli.check_source("anything")
