import subprocess

import pytest

from scatch import picker
from scatch.picker import picker_order


def test_kde_prefers_kdialog(monkeypatch):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    assert picker_order() == ["kdialog", "zenity"]


def test_gnome_prefers_zenity(monkeypatch):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "ubuntu:GNOME")
    assert picker_order() == ["zenity", "kdialog"]


# ---- ask_save_path, with a fake dialog -------------------------------------


@pytest.fixture
def dialog(monkeypatch):
    """Pretend zenity is installed; set `answer` to what the dialog returns."""
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    monkeypatch.setattr(picker.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    answer = {"code": 0, "out": "", "err": ""}
    monkeypatch.setattr(picker.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, answer["code"], answer["out"], answer["err"]))
    return answer


def test_cancel_returns_none(dialog, tmp_path):
    dialog["code"] = 1
    assert picker.ask_save_path(tmp_path / "x.flac", "flac") is None


def test_extension_is_added(dialog, tmp_path):
    dialog["out"] = f"{tmp_path}/kick\n"
    assert picker.ask_save_path(tmp_path / "x.flac", "flac") == tmp_path / "kick.flac"


def test_added_extension_never_overwrites(dialog, tmp_path):
    (tmp_path / "kick.flac").write_text("an older sample")
    dialog["out"] = f"{tmp_path}/kick"
    assert picker.ask_save_path(tmp_path / "x.flac", "flac") == tmp_path / "kick-2.flac"


def test_typed_existing_name_is_the_users_choice(dialog, tmp_path):
    # Typed with its extension, so the dialog itself asked "overwrite?".
    (tmp_path / "kick.flac").write_text("an older sample")
    dialog["out"] = f"{tmp_path}/kick.flac"
    assert picker.ask_save_path(tmp_path / "x.flac", "flac") == tmp_path / "kick.flac"


def test_dialog_failure_is_not_a_cancel(dialog, tmp_path):
    dialog["code"], dialog["err"] = 255, "Gtk-WARNING: cannot open display\n"
    with pytest.raises(picker.PickerError, match="exit code 255"):
        picker.ask_save_path(tmp_path / "x.flac", "flac")


def test_no_graphical_session(dialog, tmp_path, monkeypatch):
    monkeypatch.delenv("WAYLAND_DISPLAY")
    monkeypatch.delenv("DISPLAY", raising=False)
    with pytest.raises(picker.PickerError, match="no graphical session"):
        picker.ask_save_path(tmp_path / "x.flac", "flac")


def test_no_dialog_installed(dialog, tmp_path, monkeypatch):
    monkeypatch.setattr(picker.shutil, "which", lambda tool: None)
    with pytest.raises(picker.PickerError, match="no file picker"):
        picker.ask_save_path(tmp_path / "x.flac", "flac")


def test_free_path(tmp_path):
    assert picker.free_path(tmp_path / "a.wav") == tmp_path / "a.wav"
    (tmp_path / "a.wav").touch()
    (tmp_path / "a-2.wav").touch()
    assert picker.free_path(tmp_path / "a.wav") == tmp_path / "a-3.wav"


def test_other_format_extension_is_replaced(dialog, tmp_path):
    dialog["out"] = f"{tmp_path}/kick.wav"      # while recording flac
    assert picker.ask_save_path(tmp_path / "x.flac", "flac") == tmp_path / "kick.flac"


def test_unrelated_extension_is_kept(dialog, tmp_path):
    dialog["out"] = f"{tmp_path}/take.v2"
    assert picker.ask_save_path(tmp_path / "x.flac", "flac") == tmp_path / "take.v2.flac"
