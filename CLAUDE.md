# scatch (repo: sample-catcher)

Keeps the last few minutes of what the computer is playing in RAM; `scatch save`
writes them to a file. Python 3.11+, Linux with PipeWire. See README.md for
usage, and the docstrings in `src/scatch/` for how and why each part works.

## Dev setup

```sh
pipx install --force --editable .   # once: the `scatch` command then runs this folder's code
make check                          # ruff + pytest, in .venv; no sound card needed
.venv/bin/pytest -q tests/test_save.py   # one file
```

- After switching branch or pulling: `scatch stop`, then `scatch start`. The
  running daemon still has the old code. Reinstall only if `pyproject.toml` changed.
- CI runs the same lint and tests on Python 3.11 and 3.13 (Debian 13's version).
- Tests fake parec, PipeWire and the dialogs. A green run says nothing about real
  audio: changes to capture, dialogs or notifications need checking by hand.
- `make demo` re-records the README GIFs. It needs a real desktop with music
  playing. Suggest it when the messages shown in the GIFs change.

## Architecture

`cli.py` starts `daemon.py` in the background and talks to it over a Unix socket
(`ipc.py`, one line of JSON each way). The daemon reads audio from `parec` into
`ringbuffer.py`. On save, the daemon writes a hidden temp file, then the CLI opens
the dialog (`picker.py`) and moves the file. `monitor.py` draws the live view.

## Decisions to keep

Each was chosen on purpose or fixes a real bug. Ask before changing one.

- **Capture with `parec`**, not `pw-record`.
- **The command is `scatch`**, not `sc` (taken by another Debian package).
- **`node.name=scatch`**, so the node is easy to find and rewire in qpwgraph.
- **Never record a microphone unless it was named.** See `parec_cmd()`:
  - monitors use `stream.capture.sink=true` only. Adding `node.dont-fallback`
    made the volume keys kill the recording;
  - named inputs use `node.dont-fallback` and `node.dont-reconnect`.
- **If capture stops, the daemon stays alive and keeps the buffer.** It does not
  restart capture by itself.
- **All the buffer's RAM is taken at start**, and is at most half of what is
  available, because saving needs a second copy.
- **One daemon at a time**, enforced with a file lock, not by asking the socket.
- **A sample is only lost if the user cancels.** Any other failure keeps it under
  its default name. Never overwrite silently or leave a half-written file.
- **`kdialog` on KDE, `zenity` elsewhere.** On KDE Wayland, zenity ignores the
  starting folder.
- **`--buffer`, `--dir`, `--format` and `--fps` are required.** No guessed defaults.
- **Don't suggest global keyboard shortcuts** in the docs or messages.

## Messages

Technical detail (parec, PipeWire errors) goes to `daemon.log`, in
`$XDG_RUNTIME_DIR/scatch/`. What users see is in plain words, for example
"the computer's sound system restarted", not "parec exited".

## "Try to break it" ideas

Pick the ones that fit the change:

- Unplug the recorded device (USB, headphones); connect Bluetooth mid-recording.
- Switch the default output; press the volume keys. qpwgraph must never show
  scatch linked to a microphone.
- `systemctl --user restart wireplumber pipewire pipewire-pulse`, then `scatch save`.
  If a music player stays silent afterwards, run the restart again: it isn't scatch.
- Ctrl+C or Ctrl+Z during the start question, a save, the dialog, `scatch monitor`.
- A `--source` that doesn't exist; a buffer bigger than half the free RAM.
- Two `scatch start` or two `scatch save` at once; `scatch stop` during a save.
- Save to a USB stick, a read-only folder, a full disk, or over an existing file.

## Quentin's test machine

Debian 13, KDE Plasma on Wayland, kdialog and zenity installed. Its `gh` is old:
`gh pr view N` fails, with `--json` too, so use `gh pr view N --web`.
