"""Only one daemon at a time, enforced by a lock file (ipc.acquire_lock)."""

import os

import pytest

from scatch import cli, daemon, ipc


@pytest.fixture(autouse=True)
def private_runtime_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))


def test_lock_is_exclusive_and_released_on_close():
    fd = ipc.acquire_lock()
    assert fd is not None
    assert ipc.acquire_lock() is None          # taken
    assert ipc.daemon_alive()
    os.close(fd)                               # like the daemon exiting
    assert not ipc.daemon_alive()
    fd = ipc.acquire_lock()                    # free again
    assert fd is not None
    os.close(fd)


def test_second_daemon_exits_before_touching_anything(monkeypatch):
    # If it got past the lock it would start parec: make that fail loudly.
    monkeypatch.setattr(daemon.Daemon, "start_capture",
                        lambda self: pytest.fail("second daemon started capturing"))
    fd = ipc.acquire_lock()                    # "the first daemon"
    with pytest.raises(SystemExit) as exit_info:
        daemon.main(["--seconds", "1", "--dir", "/tmp"])
    assert exit_info.value.code == 1
    os.close(fd)


def test_start_refused_while_daemon_alive(tmp_path, capsys):
    fd = ipc.acquire_lock()
    argv = ["start", "--buffer", "2m", "--dir", str(tmp_path), "--format", "flac", "-y"]
    assert cli.main(argv) == 1
    assert "already running" in capsys.readouterr().out
    os.close(fd)


def test_start_explains_a_daemon_whose_capture_stopped(tmp_path, monkeypatch, capsys):
    fd = ipc.acquire_lock()
    status = {"ok": True, "capturing": False, "stopped_s": 30.0,
              "stopped_reason": "the computer's sound system restarted"}
    monkeypatch.setattr(cli.ipc, "request", lambda msg, **kw: status)
    argv = ["start", "--buffer", "2m", "--dir", str(tmp_path), "--format", "flac", "-y"]
    assert cli.main(argv) == 1
    out = capsys.readouterr().out
    assert "scatch stopped recording 30 seconds ago.\nWhy: the computer's sound system restarted." in out
    assert "scatch save" in out and "scatch stop" in out
    os.close(fd)
