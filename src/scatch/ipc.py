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
from pathlib import Path


def runtime_dir() -> Path:
    """Folder for the socket, the lock file and the log."""
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/scatch-{os.getuid()}"
    path = Path(base) / "scatch"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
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


def recv_line(conn: socket.socket) -> dict:
    """Read bytes until a newline, then decode the JSON."""
    data = b""
    while not data.endswith(b"\n"):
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
