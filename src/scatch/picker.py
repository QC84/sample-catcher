"""Open a native "Save as..." dialog using zenity (GTK) or kdialog (KDE).

Why external programs instead of a Python GUI toolkit? They are tiny, already
packaged in Debian, follow your desktop theme, and work on both X11 and
Wayland without us writing any GUI code.

Exit codes: both tools exit 0 and print the chosen path when you click Save,
and exit 1 when you cancel.
"""

import shutil
import subprocess
from pathlib import Path


def ask_save_path(default_path: Path, extension: str) -> Path | None:
    """Return the path the user picked, or None if they cancelled."""
    if shutil.which("zenity"):
        cmd = [
            "zenity", "--file-selection", "--save",
            "--title=scatch: save sample",
            f"--filename={default_path}",
            f"--file-filter=*.{extension}",
        ]
    elif shutil.which("kdialog"):
        cmd = [
            "kdialog", "--title", "scatch: save sample",
            "--getsavefilename", str(default_path), f"*.{extension}",
        ]
    else:
        raise RuntimeError("no file picker found: install zenity or kdialog")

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
