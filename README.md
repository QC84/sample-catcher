# sample-catcher (`scatch`)

Keeps the last few minutes of whatever your computer is playing in memory.
When you hear something worth keeping, run `scatch save`: the audio is frozen
instantly and a "Save as" dialog lets you name it.

Works on Debian 13 with PipeWire (the default), under both X11 and Wayland.

## Install (Debian 13)

```sh
# System tools: pw-record (records audio, usually already installed),
# zenity (save dialog), notify-send (notifications),
# pipx (installs Python apps cleanly)
sudo apt install pipewire-bin zenity libnotify-bin pipx
# On KDE, scatch uses kdialog instead (usually preinstalled): sudo apt install kdialog

# Install scatch itself from a clone of this repo
git clone https://github.com/QC84/sample-catcher.git
cd sample-catcher
pipx install .
pipx ensurepath   # makes sure ~/.local/bin is on your PATH (reopen your terminal)
```

Why pipx? Debian protects its system Python (`pip install` outside a virtual
environment is refused, see PEP 668). pipx creates a private virtual
environment for `scatch` and puts the command in `~/.local/bin`.

## Use

```sh
scatch start --buffer 2m --dir ~/Samples --format flac   # these three are required
# ...listen to music...
scatch save    # keep what you just heard
scatch stop
```

| Option | Default | Meaning |
|---|---|---|
| `--buffer` | required | How much audio to keep: `45s`, `2m`, `1m30s`, `1h` |
| `--dir` | required | Folder the save dialog opens in |
| `--format` | required | `flac` (lossless, about half the size) or `wav` |
| `--rate` | `48000` | Sample rate in Hz |
| `--connect` | `default` | `default`: record what your default output plays. `none`: start unconnected, to wire in qpwgraph |
| `-y`, `--yes` | off | Don't ask to confirm the memory use (for scripts) |
| `--foreground` | off | Run in the terminal (Ctrl+C to stop), useful for debugging |

Files are saved as 24-bit, stereo. If you cancel the dialog, the snapshot is
discarded. Logs are in `$XDG_RUNTIME_DIR/scatch/daemon.log`.

Memory use: about 22 MB per minute of buffer (48 kHz, stereo, 32-bit float),
so 1 hour is about 1.3 GB. `scatch start` shows the exact amount and your
available RAM, and asks before starting. Saving briefly needs twice that,
because the buffer is copied so capture can continue.


## Choosing what to record (qpwgraph)

scatch appears in the PipeWire graph as a node called **scatch**, with two
input ports (left and right). Open qpwgraph (`sudo apt install qpwgraph`)
to see it.

`scatch start` always prints what it is about to record.

- `--connect default` (what you get if you leave it out) links it to the *monitor* of your default output, so
  it records everything you hear. If you switch outputs (say, speakers to
  headphones), the link follows.
- `--connect none` starts it with no links. Drag connections in qpwgraph
  from any app, output monitor or microphone into scatch's inputs. You can
  mix several sources: they are summed.

**Caveat:** links you draw by hand are lost when scatch restarts, because
the node is recreated. To keep them, save your wiring as a qpwgraph
*patchbay* (Patchbay > Save, then enable Patchbay > Activated): qpwgraph
then reconnects scatch automatically whenever it reappears.

## How it works

```
scatch start ──spawns──► daemon: pw-record → ring buffer (last N seconds, in RAM)
scatch save  ──socket──► daemon copies the buffer, writes a temp file
             ◄─reply───  then scatch opens the save dialog and moves the file
scatch stop  ──socket──► daemon exits
```

The code in `src/scatch/` is commented for learning; start with `__init__.py`.

## Not in v1

Tags, a built-in hotkey, autostart at login.

## Run the tests

```sh
make check     # lint (ruff) + unit tests (pytest), no sound card needed
```

The first run creates a `.venv` folder and installs scatch into it with its
dev tools; later runs reuse it. `make clean` deletes it. Without make:

```sh
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'   # once
.venv/bin/ruff check . && .venv/bin/pytest -q                # each time
```

GitHub Actions runs the same two checks on every pull request
(`.github/workflows/ci.yml`).
