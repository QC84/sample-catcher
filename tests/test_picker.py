from scatch.picker import picker_order


def test_kde_prefers_kdialog(monkeypatch):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    assert picker_order() == ["kdialog", "zenity"]


def test_gnome_prefers_zenity(monkeypatch):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "ubuntu:GNOME")
    assert picker_order() == ["zenity", "kdialog"]
