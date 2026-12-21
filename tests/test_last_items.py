"""Second audit, Low items: Ctrl+C/Ctrl+D, start/stop messages, small races."""

import os
import socket
import sys
import threading
import time
import types

import pytest

from scatch import cli, daemon, ipc
from scatch.daemon import Daemon


@pytest.fixture(autouse=True)
def private_runtime_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))


class Sentinel(Exception):
    """Raised by a fake to stop daemon.main() right after the step under test."""


# ---- L6: Ctrl+C / Ctrl+D never end in a Python error dump ---------------------

def test_ctrl_d_at_the_prompt_means_no(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "available_ram", lambda: 16 * 1024**3)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)

    def ctrl_d(_prompt):
        raise EOFError
    monkeypatch.setattr("builtins.input", ctrl_d)
    args = types.SimpleNamespace(buffer=60.0, rate=48000, yes=False, dir=tmp_path)
    assert cli.confirm_memory(args) is False


def test_ctrl_c_anywhere_says_cancelled(monkeypatch, capsys):
    def ctrl_c(_args):
        raise KeyboardInterrupt
    monkeypatch.setattr(cli, "cmd_stop", ctrl_c)
    assert cli.main(["stop"]) == 130
    assert "cancelled." in capsys.readouterr().out


def test_ctrl_c_while_encoding_says_cancelled(monkeypatch, capsys):
    def ctrl_c(message, **kw):
        raise KeyboardInterrupt
    monkeypatch.setattr(cli.ipc, "request", ctrl_c)
    assert cli.main(["save"]) == 130
    assert "cancelled." in capsys.readouterr().out


# ---- L5: the rare "still in a hidden file" message warns about the cleanup -----

def test_hidden_leftover_message_warns_about_cleanup(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "notify", lambda message: None)
    missing = tmp_path / ".scatch-x.partial.flac"     # rename will fail
    assert cli.keep_as_default(missing, tmp_path / "scatch-1.flac", "could not save") == 1
    out = capsys.readouterr().out
    assert "Copy it somewhere else soon" in out and "older than 1 hour" in out


# ---- L3: `scatch stop` while scatch is still starting ------------------------

def test_stop_while_starting_says_so(monkeypatch, capsys):
    fd = ipc.acquire_lock()                           # a daemon exists...
    assert cli.main(["stop"]) == 1                    # ...but has no socket yet
    assert "still starting" in capsys.readouterr().out
    os.close(fd)


def test_stop_when_nothing_runs(capsys):
    assert cli.main(["stop"]) == 1
    assert "scatch is not running." in capsys.readouterr().out


# ---- L4: Ctrl+C during start-up is reported as such --------------------------

def test_wait_until_capturing_interrupted():
    d = Daemon(1.0, 48000, 2, ipc.runtime_dir(), "flac", "unused")
    d.parec = types.SimpleNamespace(poll=lambda: None)
    d.running = False                                 # what Ctrl+C / kill does
    assert d.wait_until_capturing(1) == "interrupted"


# ---- L1: a new daemon waits a moment for the lock ----------------------------

def test_daemon_waits_briefly_for_the_lock(monkeypatch):
    answers = iter([None, None, 99])                  # busy, busy, then free
    monkeypatch.setattr(ipc, "acquire_lock", lambda: next(answers))

    def got_past_the_lock(*a, **kw):
        raise Sentinel
    monkeypatch.setattr(daemon, "Daemon", got_past_the_lock)
    with pytest.raises(Sentinel):
        daemon.main(["--seconds", "1", "--dir", "/tmp"])


# ---- L2: the log is emptied only once the lock is ours ------------------------

def test_reset_log_empties_the_log_after_taking_the_lock(monkeypatch, tmp_path):
    log = tmp_path / "daemon.log"
    log.write_text("lines of the previous run\n")
    with open(log, "a") as out:                       # as `scatch start` opens it
        monkeypatch.setattr(sys, "stdout", out)

        def got_past_the_lock(*a, **kw):
            raise Sentinel
        monkeypatch.setattr(daemon, "Daemon", got_past_the_lock)
        with pytest.raises(Sentinel):
            daemon.main(["--seconds", "1", "--dir", "/tmp", "--reset-log"])
    assert log.read_text() == ""


def test_start_explains_when_another_scatch_won_the_race(monkeypatch, tmp_path, capsys):
    alive = iter([False, True])          # free at first; then the other one holds it
    monkeypatch.setattr(cli.ipc, "daemon_alive", lambda: next(alive))
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(cli, "default_output_name", lambda: None)
    monkeypatch.setattr(cli, "available_ram", lambda: 16 * 1024**3)
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    monkeypatch.setattr(cli.subprocess, "Popen",
                        lambda *a, **kw: types.SimpleNamespace(poll=lambda: 1))
    argv = ["start", "--buffer", "1m", "--dir", str(tmp_path), "--format", "flac", "-y"]
    assert cli.main(argv) == 1
    out = capsys.readouterr().out
    assert "already running" in out and "failed to start" not in out


# ---- L9: a slow client can't keep a server thread forever --------------------

def test_slow_client_is_cut_off():
    server_end, client_end = socket.socketpair()

    def drip():                                       # one byte every 0.1 s, no newline
        try:
            for _ in range(30):
                client_end.send(b"x")
                time.sleep(0.1)
        except OSError:
            pass
    threading.Thread(target=drip, daemon=True).start()
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        ipc.recv_line(server_end, total_timeout=0.3)
    assert time.monotonic() - started < 1.5          # not the 3 s the drip lasts
    server_end.close()
    client_end.close()
