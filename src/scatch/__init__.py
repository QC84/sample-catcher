"""scatch: keep the last few minutes of your computer's audio, save it on demand.

How the pieces fit together:

    scatch start  ──spawns──►  daemon (background process)
                                 │  runs `parec` to read the loopback ("monitor")
                                 │  audio (node "scatch" in qpwgraph), keeps the most recent N seconds
                                 │  in a ring buffer (ringbuffer.py)
                                 │
    scatch save   ──socket──►    │  copies the buffer instantly, writes a temp file
                  ◄──reply────   │  and replies with its path
                  then opens a file picker (picker.py) and moves the file
                                 │
    scatch monitor ─socket──►    │  answers `status` (levels, buffer fill),
                                 │  --fps times a second (monitor.py)
                                 │
    scatch stop   ──socket──►    └  finishes any save, stops capturing, exits

The socket ("IPC", inter-process communication) lives in ipc.py.
"""

__version__ = "0.1.0"
