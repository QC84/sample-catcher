"""Tiny request/reply protocol over a Unix domain socket.

A Unix socket is like a network connection, but it is a file on disk and only
processes on this machine can use it. We put it in $XDG_RUNTIME_DIR
(usually /run/user/<your uid>), a private, RAM-backed folder that systemd
creates for each logged-in user and empties on logout.

Messages are one line of JSON each way, e.g.
    client → daemon:  {"cmd": "save"}
    daemon → client:  {"ok": true, "path": "/home/you/Samples/.scatch-....flac"}

Only one daemon may run at a time. That is enforced with a lock file
(see acquire_lock), not with the socket: "does the socket answer?" is a
bad test, because a busy or half-started daemon may not answer in time.
"""

import fcntl
import json
import os
import socket
import stat
import time
from pathlib import Path

DEFAULT_SOURCE = "@DEFAULT_MONITOR@"  # monitor of the default output


class UnsafeDirError(RuntimeError):
    """The runtime folder could be controlled by someone else."""


def check_private_dir(path: Path) -> None:
    """Refuse a folder that isn't a real folder, owned by you, closed to others.

    Why: /tmp is shared by all users. Another user could create
    /tmp/scatch-<your uid> before you, and mkdir(exist_ok=True) would
    happily reuse it (its mode argument only applies to *new* folders).
    They could then plant a fake socket, or a symlink named daemon.log
    pointing at one of your files, which `scatch start` would overwrite.
    """
    st = os.lstat(path)  # lstat: look at a symlink itself, don't follow it
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise UnsafeDirError(
            f"{path} is not a private folder of yours (it must be owned by you, "
            f"with permissions 700). Refusing to use it; delete it or set XDG_RUNTIME_DIR.")


def runtime_dir() -> Path:
    """Folder for the socket, the lock file and the log."""
    base = os.environ.get("XDG_RUNTIME_DIR")
    if not base:  # e.g. over ssh or in cron: no login session folder
        base = f"/tmp/scatch-{os.getuid()}"
        os.makedirs(base, mode=0o700, exist_ok=True)
        check_private_dir(Path(base))
    path = Path(base) / "scatch"
    path.mkdir(mode=0o700, exist_ok=True)
    check_private_dir(path)
    return path


def socket_path() -> Path:
    return runtime_dir() / "scatch.sock"


def acquire_lock() -> int | None:
    """Take the single-instance lock. Return its file descriptor, or None if taken.

    `flock` asks the kernel for an exclusive lock on a file. Only one open
    file can hold it at a time, and the kernel releases it by itself when
    the holder closes the file or dies, even after a crash or `kill -9`.
    So, unlike a "pid file", it can never be left stale.

    The daemon keeps the descriptor open for its whole life. Python opens
    files as non-inheritable, so parec (a child process) doesn't get a copy.
    """
    fd = os.open(runtime_dir() / "scatch.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        # LOCK_NB = "non-blocking": fail at once instead of waiting.
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def daemon_alive() -> bool:
    """True while a daemon process exists, even if it is too busy to answer."""
    fd = acquire_lock()
    if fd is None:
        return True
    os.close(fd)  # closing releases the lock straight away
    return False


def send_line(conn: socket.socket, message: dict) -> None:
    conn.sendall((json.dumps(message) + "\n").encode())


def recv_line(conn: socket.socket, total_timeout: float | None = None) -> dict:
    """Read bytes until a newline, then decode the JSON.

    A socket timeout applies to each `recv` separately, so a client sending
    one byte every few seconds could keep us here forever. `total_timeout`
    caps the whole message instead.
    """
    end = None if total_timeout is None else time.monotonic() + total_timeout
    data = b""
    while not data.endswith(b"\n"):
        if end is not None:
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("request took too long")
            conn.settimeout(remaining)
        chunk = conn.recv(4096)
        if not chunk:  # other side closed the connection
            break
        data += chunk
    if not data:
        raise ConnectionError("empty reply from scatch daemon")
    return json.loads(data)


def request(message: dict, timeout: float = 30.0) -> dict:
    """Send one command to the daemon and wait for its reply."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(str(socket_path()))  # raises if no daemon is listening
        send_line(conn, message)
        return recv_line(conn)


def daemon_running() -> bool:
    try:
        return request({"cmd": "ping"}, timeout=2).get("ok", False)
    except (OSError, ConnectionError, ValueError):
        return False
