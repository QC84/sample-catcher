"""`scatch save` end to end, with a fake daemon and a fake dialog.

The rule under test: a sample is only lost when the user asked for it.
"""

from pathlib import Path

import pytest

from scatch import cli, picker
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
    monkeypatch.setattr(cli, "move_into_place", refuse)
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


# ---- M2: saving to another disk never leaves a half-written file ------------

def other_disk(monkeypatch, tmp):
    """Make renaming the snapshot fail the way it does across disks."""
    import errno
    import os
    real_replace = os.replace

    def replace(src, dst):
        if Path(src) == tmp:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_replace(src, dst)
    monkeypatch.setattr(cli.os, "replace", replace)


def test_save_to_another_disk(save, tmp_path, monkeypatch):
    other_disk(monkeypatch, save)
    usb = tmp_path / "usb"
    dialog_answers(monkeypatch, usb / "kick.flac")
    assert cli.main(["save"]) == 0
    assert (usb / "kick.flac").read_bytes() == b"audio"
    assert not save.exists()                                   # moved, not copied
    assert [p.name for p in usb.iterdir()] == ["kick.flac"]    # no hidden leftovers


def test_failed_copy_leaves_no_broken_file(save, tmp_path, monkeypatch, capsys):
    other_disk(monkeypatch, save)
    usb = tmp_path / "usb"
    usb.mkdir()
    (usb / "kick.flac").write_bytes(b"older sample")           # you agreed to replace it

    def copy_then_disk_full(src, dst):
        Path(dst).write_bytes(b"aud")                          # half the file...
        raise OSError(28, "No space left on device")           # ...then the disk is full
    monkeypatch.setattr(cli.shutil, "copyfile", copy_then_disk_full)
    dialog_answers(monkeypatch, usb / "kick.flac")
    assert cli.main(["save"]) == 1
    assert (usb / "kick.flac").read_bytes() == b"older sample"  # untouched
    assert [p.name for p in usb.iterdir()] == ["kick.flac"]     # partial copy removed
    assert (tmp_path / "scatch-20261220-210000.flac").read_bytes() == b"audio"  # kept
    assert "No space left on device" in capsys.readouterr().out


def test_ctrl_c_during_a_slow_copy_keeps_the_sample(save, tmp_path, monkeypatch, capsys):
    dialog_answers(monkeypatch, tmp_path / "usb" / "kick.flac")

    def ctrl_c(src, dst):
        raise KeyboardInterrupt
    monkeypatch.setattr(cli, "move_into_place", ctrl_c)
    assert cli.main(["save"]) == 1
    assert (tmp_path / "scatch-20261220-210000.flac").read_bytes() == b"audio"
    assert "interrupted while copying" in capsys.readouterr().out


# ---- save --quick ----------------------------------------------------------

@pytest.fixture
def notes(save, monkeypatch):
    """Notifications sent; with --quick they are the only thing the user sees."""
    sent = []
    monkeypatch.setattr(cli, "notify", sent.append)
    dialog_answers(monkeypatch, AssertionError("--quick must not open a dialog"))
    return sent


def test_quick_saves_under_the_default_name(save, notes, tmp_path):
    assert cli.main(["save", "--quick"]) == 0
    assert (tmp_path / "scatch-20261220-210000.flac").read_bytes() == b"audio"
    assert not save.exists()
    assert notes == [f"Saved: {tmp_path}/scatch-20261220-210000.flac"]


def test_quick_does_not_overwrite(save, notes, tmp_path):
    existing = tmp_path / "scatch-20261220-210000.flac"
    existing.write_bytes(b"older")
    assert cli.main(["save", "--quick"]) == 0
    assert existing.read_bytes() == b"older"
    assert (tmp_path / "scatch-20261220-210000-2.flac").read_bytes() == b"audio"
    assert notes == [f"Saved: {tmp_path}/scatch-20261220-210000-2.flac"]


def test_quick_notifies_that_recording_had_stopped(save, notes, tmp_path, monkeypatch):
    reply = {"ok": True, "path": str(save), "dir": str(tmp_path), "format": "flac",
             "stamp": "20261220-210000", "capturing": False,
             "stopped_reason": "the computer's sound system restarted", "stopped_s": 1200}
    monkeypatch.setattr(cli.ipc, "request", lambda msg, **kw: reply)
    assert cli.main(["save", "--quick"]) == 0
    assert "stopped recording 20 minutes ago" in notes[0]
    assert notes[1] == f"Saved: {tmp_path}/scatch-20261220-210000.flac"


def test_quick_notifies_when_not_running(notes, monkeypatch):
    def refuse(msg, **kw):
        raise ConnectionRefusedError
    monkeypatch.setattr(cli.ipc, "request", refuse)
    assert cli.main(["save", "--quick"]) == 1
    assert "not running" in notes[0]


def test_quick_notifies_unexpected_temp_file(save, notes, tmp_path, monkeypatch):
    reply = {"ok": True, "path": str(tmp_path / "mine.flac"), "dir": str(tmp_path),
             "format": "flac", "stamp": "20261220-210000"}
    monkeypatch.setattr(cli.ipc, "request", lambda msg, **kw: reply)
    assert cli.main(["save", "--quick"]) == 1
    assert "unexpected temp file" in notes[0]


def test_quick_notifies_unsafe_runtime_folder(notes, monkeypatch):
    def refuse(msg, **kw):
        raise cli.ipc.UnsafeDirError("not a private folder")
    monkeypatch.setattr(cli.ipc, "request", refuse)
    assert cli.main(["save", "--quick"]) == 1
    assert notes == ["save failed: not a private folder"]


def test_notifications_are_signed_scatch(monkeypatch):
    """KDE Connect lists senders by app name."""
    calls = []
    monkeypatch.setattr(picker.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    monkeypatch.setattr(picker.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    picker.notify("saved kick.flac")
    assert calls == [["notify-send", "--app-name=scatch", "scatch", "saved kick.flac"]]


@pytest.mark.parametrize("path, shown", [
    ("/home/me/Samples/kick.flac", "~/Samples/kick.flac"),
    ("/home/me/kick.flac", "~/kick.flac"),
    ("/home/melanie/kick.flac", "/home/melanie/kick.flac"),  # not inside /home/me
    ("/media/me/USB/kick.flac", "/media/me/USB/kick.flac"),
])
def test_short_path(path, shown, monkeypatch):
    monkeypatch.setenv("HOME", "/home/me")
    assert cli.short_path(Path(path)) == shown


def test_notification_shows_the_folder_chosen_in_the_dialog(save, tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(cli, "notify", sent.append)
    monkeypatch.setenv("HOME", str(tmp_path))
    dialog_answers(monkeypatch, tmp_path / "drums" / "kick.flac")
    assert cli.main(["save"]) == 0
    assert sent == ["Saved: ~/drums/kick.flac"]
