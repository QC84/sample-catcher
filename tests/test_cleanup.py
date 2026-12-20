"""Security and housekeeping checks (audit items M8, M10 and Low)."""

import argparse
import os
import threading
import time

import pytest

from scatch import cli, ipc
from scatch.daemon import BLOCKS_PER_SECOND, THRESHOLDS, Daemon


@pytest.fixture(autouse=True)
def private_runtime_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))


# ---- M8: a runtime folder someone else could control is refused -------------

def test_private_dir_accepted(tmp_path):
    folder = tmp_path / "mine"
    folder.mkdir(mode=0o700)
    ipc.check_private_dir(folder)              # no error


def test_dir_open_to_others_refused(tmp_path):
    folder = tmp_path / "shared"
    folder.mkdir()
    folder.chmod(0o755)
    with pytest.raises(ipc.UnsafeDirError):
        ipc.check_private_dir(folder)


def test_symlinked_dir_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real)                      # e.g. planted by another user
    with pytest.raises(ipc.UnsafeDirError):
        ipc.check_private_dir(link)


def test_commands_refuse_an_unsafe_runtime_dir(tmp_path, capsys):
    (tmp_path / "scatch").mkdir()
    (tmp_path / "scatch").chmod(0o777)
    assert cli.main(["stop"]) == 1
    assert "is not a private folder of yours" in capsys.readouterr().out


def test_save_refuses_a_reply_path_outside_the_folder(tmp_path, monkeypatch, capsys):
    victim = tmp_path / "important.txt"
    victim.write_text("keep me")
    reply = {"ok": True, "path": str(victim), "dir": str(tmp_path / "Samples"),
             "format": "flac", "stamp": "20261220-220000"}
    monkeypatch.setattr(cli.ipc, "request", lambda msg, **kw: reply)
    monkeypatch.setattr(cli, "ask_save_path", lambda *a: None)   # "Cancel" would delete it
    assert cli.main(["save"]) == 1
    assert victim.read_text() == "keep me"
    assert "unexpected temp file" in capsys.readouterr().out


# ---- M10: the daemon leaves when its socket is gone (e.g. after logout) ------

def test_daemon_exits_when_its_socket_disappears():
    d = Daemon(1.0, 48000, 2, ipc.runtime_dir(), "flac", "unused")
    server = threading.Thread(target=d.serve, daemon=True)
    server.start()
    for _ in range(50):
        if ipc.daemon_running():
            break
        time.sleep(0.05)
    os.unlink(ipc.socket_path())               # what logging out does
    server.join(timeout=5)
    assert not server.is_alive()


# ---- Low items ------------------------------------------------------------------

@pytest.mark.parametrize("text", ["1h1h", "30s1m", "1m1m", "h", "1.s"])
def test_duration_units_once_and_in_order(text):
    with pytest.raises(argparse.ArgumentTypeError):
        cli.parse_duration(text)


@pytest.mark.parametrize("text, seconds", [("1h30m", 5400), ("1m30.5s", 90.5), ("2h5s", 7205)])
def test_duration_combinations(text, seconds):
    assert cli.parse_duration(text) == seconds


def test_envelope_only_covers_the_gain_window():
    d = Daemon(3600.0, 48000, 2, ipc.runtime_dir(), "flac", "unused")
    assert d.envelope.capacity == THRESHOLDS["window_s"] * BLOCKS_PER_SECOND   # not 1 h


def test_status_names_the_sample_format():
    d = Daemon(1.0, 48000, 2, ipc.runtime_dir(), "flac", "unused")
    assert d.status()["sample_format"] == "24-bit"
