"""Open a native "Save as..." dialog: kdialog on KDE, zenity (GTK) elsewhere.

Why external programs instead of a Python GUI toolkit? They are tiny, already
packaged in Debian, follow your desktop theme, and work on both X11 and
Wayland without us writing any GUI code.

Exit codes: both tools exit 0 and print the chosen path when you click Save,
and exit 1 when you cancel.
"""

import os
import shutil
import subprocess
from pathlib import Path


def picker_order() -> list[str]:
    """Which dialog tools to try, best first, for the current desktop.

    On KDE we prefer kdialog: it's KDE's native dialog. zenity (GTK4) on KDE
    Wayland goes through the desktop portal, which ignores the starting
    folder we ask for and opens the last-used folder instead.
    """
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
    if "KDE" in desktop:
        return ["kdialog", "zenity"]
    return ["zenity", "kdialog"]


def build_command(tool: str, default_path: Path, extension: str) -> list[str]:
    if tool == "zenity":
        return [
            "zenity", "--file-selection", "--save",
            "--title=scatch: save sample",
            f"--filename={default_path}",
            f"--file-filter=*.{extension}",
        ]
    return [
        "kdialog", "--title", "scatch: save sample",
        "--getsavefilename", str(default_path), f"*.{extension}",
    ]


AUDIO_EXTENSIONS = {".flac", ".wav"}  # the formats scatch can save


class PickerError(RuntimeError):
    """No dialog could be shown. Different from the user pressing Cancel:
    the caller must keep the sample rather than throw it away."""


def free_path(path: Path) -> Path:
    """`path` if nothing is there yet, else the first free "name-2.ext", "name-3.ext"..."""
    candidate, n = path, 1
    while candidate.exists():
        n += 1
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
    return candidate


def ask_save_path(default_path: Path, extension: str) -> Path | None:
    """Return the path the user picked, or None if they pressed Cancel.

    Raises PickerError if no dialog could be shown at all.
    """
    # Without a graphical session (ssh, cron...) a dialog can't appear, and
    # zenity may then exit with the same code as Cancel: check first.
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        raise PickerError("no graphical session to show the save dialog in")
    tool = next((t for t in picker_order() if shutil.which(t)), None)
    if tool is None:
        raise PickerError("no file picker found: install zenity or kdialog")
    cmd = build_command(tool, default_path, extension)

    result = subprocess.run(cmd, check=False, capture_output=True, text=True)
    chosen = result.stdout.strip()
    if result.returncode == 1 or (result.returncode == 0 and not chosen):
        return None  # Cancel (or the window was closed)
    if result.returncode != 0:
        # Any other code means the tool itself failed (crash, portal error...).
        detail = result.stderr.strip().splitlines()[-1:] or ["no details"]
        raise PickerError(f"{tool} failed (exit code {result.returncode}): {detail[0]}")

    path = Path(chosen)
    # If the user typed "kick" we still want "kick.flac". If they typed the
    # other format's extension ("kick.wav" while recording flac), fix it
    # rather than make "kick.wav.flac": the file *is* flac.
    if path.suffix.lower() != f".{extension}":
        if path.suffix.lower() in AUDIO_EXTENSIONS:
            path = path.with_suffix(f".{extension}")
        else:
            path = path.with_name(path.name + f".{extension}")
        # The dialog's "overwrite?" check only saw what was typed, not the final name:
        # never replace an existing file the user wasn't warned about.
        path = free_path(path)
    return path


def notify(message: str) -> None:
    """Show a desktop notification if notify-send exists (silent otherwise).

    `scatch save` may be run without a visible terminal (from a launcher, a
    script, your phone...), so notifications make sure the result is always
    seen. --app-name: who the notification is from. KDE Connect lists senders
    by that name, so you can forward only scatch's to your phone.
    """
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "--app-name=scatch", "scatch", message], check=False)
