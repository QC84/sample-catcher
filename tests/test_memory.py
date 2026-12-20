import argparse

from scatch import cli


def args(**kw) -> argparse.Namespace:
    base = {"buffer": 120.0, "rate": 48000, "yes": False}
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
