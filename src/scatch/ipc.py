"""Tiny request/reply protocol over a Unix domain socket.

A Unix socket is like a network connection, but it is a file on disk and only
processes on this machine can use it. We put it in $XDG_RUNTIME_DIR
(usually /run/user/<your uid>), a private, RAM-backed folder that systemd
creates for each logged-in user and empties on logout.

Messages are one line of JSON each way, e.g.
    client → daemon:  {"cmd": "save"}
    daemon → client:  {"ok": true, "path": "/run/user/1000/scatch/....flac"}
"""

import json
import os
import socket
from pathlib import Path


def runtime_dir() -> Path:
    """Folder for the socket, log and temporary snapshots."""
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/scatch-{os.getuid()}"
    path = Path(base) / "scatch"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def socket_path() -> Path:
    return runtime_dir() / "scatch.sock"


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
