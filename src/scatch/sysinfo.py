"""Facts about this computer, shared by the command and the daemon."""

from pathlib import Path


def available_ram() -> int | None:
    """Memory the kernel says is available for new programs, in bytes.

    /proc/meminfo is a text file the Linux kernel generates on the fly;
    "MemAvailable" accounts for caches that can be freed if needed.
    """
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024  # value is in kB
    except OSError:
        pass
    return None
