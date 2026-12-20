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


def ask_save_path(default_path: Path, extension: str) -> Path | None:
    """Return the path the user picked, or None if they cancelled."""
    tool = next((t for t in picker_order() if shutil.which(t)), None)
    if tool is None:
        raise RuntimeError("no file picker found: install zenity or kdialog")
    cmd = build_command(tool, default_path, extension)

    result = subprocess.run(cmd, check=False, capture_output=True, text=True)
    chosen = result.stdout.strip()
    if result.returncode != 0 or not chosen:
        return None

    path = Path(chosen)
    # If the user typed "kick" we still want "kick.flac".
    if path.suffix.lower() != f".{extension}":
        path = path.with_name(path.name + f".{extension}")
    return path


def notify(message: str) -> None:
    """Show a desktop notification if notify-send exists (silent otherwise).

    `scatch save` may be run without a visible terminal (from a launcher, a
    script...), so notifications make sure the result is always seen.
    """
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "scatch", message], check=False)
