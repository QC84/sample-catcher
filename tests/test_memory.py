import argparse
from pathlib import Path

import pytest

from scatch import cli


@pytest.fixture(autouse=True)
def plenty_of_ram(monkeypatch):
    # Results must not depend on the machine running the tests. Tests about
    # the RAM limit override this with their own value.
    monkeypatch.setattr(cli, "available_ram", lambda: 16 * 1024**3)


def args(**kw) -> argparse.Namespace:
    base = {"buffer": 120.0, "rate": 48000, "yes": False, "dir": Path("/")}
    return argparse.Namespace(**(base | kw))


def test_buffer_bytes():
    # 2 minutes, 48 kHz, stereo, 4 bytes per sample
    assert cli.buffer_bytes(120, 48000) == 120 * 48000 * 2 * 4


def test_human():
    assert cli.human(46 * 1024**2) == "46 MB"
    assert cli.human(1.5 * 1024**3) == "1.5 GB"


def test_yes_skips_question(capsys):
    assert cli.confirm_memory(args(yes=True))
    assert "MB of RAM" in capsys.readouterr().out


def test_no_terminal_refuses_without_yes(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert not cli.confirm_memory(args())


def test_answer_no(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert not cli.confirm_memory(args())


def test_enter_means_yes(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert cli.confirm_memory(args())


def test_refuses_more_than_half_available_ram(monkeypatch, capsys):
    gb = 1024**3
    monkeypatch.setattr(cli, "available_ram", lambda: 2 * gb)
    # 1 hour = about 1.3 GB, more than half of 2 GB: refused even with --yes
    assert not cli.confirm_memory(args(buffer=3600, yes=True))
    assert "Refused: the limit is half your available RAM, 1.0 GB" in capsys.readouterr().out
    # 30 minutes = about 0.64 GB: fine
    assert cli.confirm_memory(args(buffer=1800, yes=True))


def test_no_limit_when_ram_unknown(monkeypatch):
    monkeypatch.setattr(cli, "available_ram", lambda: None)
    assert cli.confirm_memory(args(buffer=36000, yes=True))


def test_minimum_buffer(capsys):
    argv = ["start", "--buffer", "0.5s", "--dir", "/tmp", "--format", "flac"]
    assert cli.main(argv) == 2
    assert "at least 1s" in capsys.readouterr().out


def test_missing_folder_is_announced(tmp_path, capsys):
    folder = tmp_path / "Sampels"                       # a typo
    assert cli.confirm_memory(args(yes=True, dir=folder))
    assert f"Folder {folder} doesn't exist and will be created." in capsys.readouterr().out
    assert not folder.exists()                          # not created by the check


def test_existing_folder_is_silent(tmp_path, capsys):
    assert cli.confirm_memory(args(yes=True, dir=tmp_path))
    assert "will be created" not in capsys.readouterr().out


def test_file_instead_of_folder_is_refused(tmp_path, capsys):
    file = tmp_path / "notes.txt"
    file.write_text("x")
    assert not cli.confirm_memory(args(yes=True, dir=file))
    assert "is not a folder" in capsys.readouterr().out
