# sample-catcher (`scatch`)

Keeps the last few minutes of whatever your computer is playing in memory.
When you hear something worth keeping, run `scatch save`: the audio is frozen
instantly and a "Save as" dialog lets you name it.

Works on Debian 13 with PipeWire (the default), under both X11 and Wayland.

## Install (Debian 13)

```sh
# System tools: parec (records audio), zenity (save dialog),
# notify-send (notifications), pipx (installs Python apps cleanly)
sudo apt install pulseaudio-utils zenity libnotify-bin pipx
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
scatch start --buffer 2m --dir ~/Samples --format flac   # all three are required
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
| `--source` | `@DEFAULT_MONITOR@` | What to record. The default is "what's playing on your default output" |
| `-y`, `--yes` | off | Don't ask to confirm the memory use (for scripts) |
| `--foreground` | off | Run in the terminal (Ctrl+C to stop), useful for debugging |

Files are saved as 24-bit, stereo. If you cancel the dialog, the snapshot is
discarded. Logs are in `$XDG_RUNTIME_DIR/scatch/daemon.log`.

Memory use: about 22 MB per minute of buffer (48 kHz, stereo, 32-bit float),
so 1 hour is about 1.3 GB. `scatch start` shows the exact amount and your
available RAM, and asks before starting. Saving briefly needs twice that,
because the buffer is copied so capture can continue.


## How it works

```
scatch start ──spawns──► daemon: parec → ring buffer (last N seconds, in RAM)
scatch save  ──socket──► daemon copies the buffer, writes a temp file
             ◄─reply───  then scatch opens the save dialog and moves the file
scatch stop  ──socket──► daemon exits
```

The code in `src/scatch/` is commented for learning; start with `__init__.py`.

## Not in v1

Tags, a built-in hotkey, autostart at login.

## Run the tests

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e .[dev]
ruff check .   # lint
pytest -v      # unit tests, no sound card needed
```

GitHub Actions runs the same two commands on every pull request
(`.github/workflows/ci.yml`).
