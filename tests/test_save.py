"""`scatch save` end to end, with a fake daemon and a fake dialog.

The rule under test: a sample is only lost when the user asked for it.
"""

import pytest

from scatch import cli
from scatch.picker import PickerError


@pytest.fixture
def save(tmp_path, monkeypatch):
    """A snapshot in tmp_path, as the daemon would leave it, and fakes around it."""
    tmp = tmp_path / ".scatch-20261220-210000-abcd.partial.flac"
    tmp.write_bytes(b"audio")
    reply = {"ok": True, "path": str(tmp), "dir": str(tmp_path),
             "format": "flac", "stamp": "20261220-210000"}
    monkeypatch.setattr(cli.ipc, "request", lambda msg, **kw: reply if msg["cmd"] == "save" else {"ok": True})
    monkeypatch.setattr(cli, "notify", lambda message: None)
    return tmp


def dialog_answers(monkeypatch, answer):
    def fake(default, ext):
        if isinstance(answer, BaseException):
            raise answer
        return answer
    monkeypatch.setattr(cli, "ask_save_path", fake)


def test_saved_where_the_user_chose(save, tmp_path, monkeypatch):
    dialog_answers(monkeypatch, tmp_path / "kick.flac")
    assert cli.main(["save"]) == 0
    assert (tmp_path / "kick.flac").read_bytes() == b"audio"
    assert not save.exists()


def test_cancel_discards(save, monkeypatch):
    dialog_answers(monkeypatch, None)
    assert cli.main(["save"]) == 0
    assert not save.exists()


def test_ctrl_c_in_dialog_discards(save, monkeypatch):
    dialog_answers(monkeypatch, KeyboardInterrupt())
    assert cli.main(["save"]) == 130
    assert not save.exists()


def test_dialog_failure_keeps_the_sample(save, tmp_path, monkeypatch, capsys):
    dialog_answers(monkeypatch, PickerError("no graphical session"))
    assert cli.main(["save"]) == 1
    kept = tmp_path / "scatch-20261220-210000.flac"
    assert kept.read_bytes() == b"audio"
    assert f"Kept it as {kept}" in capsys.readouterr().out


def test_failed_move_keeps_the_sample(save, tmp_path, monkeypatch, capsys):
    dialog_answers(monkeypatch, tmp_path / "kick.flac")

    def refuse(src, dst):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(cli.shutil, "move", refuse)
    assert cli.main(["save"]) == 1
    assert (tmp_path / "scatch-20261220-210000.flac").read_bytes() == b"audio"
    assert "Permission denied" in capsys.readouterr().out


def test_kept_sample_does_not_overwrite(save, tmp_path, monkeypatch):
    (tmp_path / "scatch-20261220-210000.flac").write_bytes(b"older")
    dialog_answers(monkeypatch, PickerError("boom"))
    assert cli.main(["save"]) == 1
    assert (tmp_path / "scatch-20261220-210000.flac").read_bytes() == b"older"
    assert (tmp_path / "scatch-20261220-210000-2.flac").read_bytes() == b"audio"


def test_save_after_capture_stopped_says_so(save, tmp_path, monkeypatch, capsys):
    reply = {"ok": True, "path": str(save), "dir": str(tmp_path), "format": "flac",
             "stamp": "20261220-210000", "capturing": False, "stopped_s": 95.0,
             "stopped_reason": "the computer's sound system restarted"}
    monkeypatch.setattr(cli.ipc, "request",
                        lambda msg, **kw: reply if msg["cmd"] == "save" else {"ok": True})
    dialog_answers(monkeypatch, tmp_path / "kick.flac")
    assert cli.main(["save"]) == 0
    out = capsys.readouterr().out
    assert "scatch stopped recording 1 minute ago." in out
    assert "Why: the computer's sound system restarted." in out
    assert "This sample ends at that moment." in out
    assert (tmp_path / "kick.flac").read_bytes() == b"audio"   # saved as usual


@pytest.mark.parametrize("seconds, text", [
    (0, "0 seconds ago"), (1, "1 second ago"), (59.9, "59 seconds ago"), (60, "1 minute ago"),
    (3599, "59 minutes ago"), (3600, "1 hour ago"), (7300, "2 hours ago")])
def test_ago(seconds, text):
    assert cli.ago(seconds) == text
