# sample-catcher (`scatch`)

Keeps the last few minutes of whatever your computer is playing in memory.
When you hear something worth keeping, run `scatch save`: the audio is frozen
instantly and a "Save as" dialog lets you name it.

Its companion, [scarve](https://github.com/QC84/sample-carver), then cuts your
recordings into samples, and saves them with a name and tags.

Made for Debian 13 with PipeWire (the default). Tested on KDE Plasma with
Wayland; X11 and other desktops should work but are untested.

Written by an AI (Claude), directed and tested by a human: see
[How AI was used](#how-ai-was-used).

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

![Terminal recording: scatch start shows how much memory it needs and asks to continue; later, scatch save writes kick.flac](demo/start-save.gif)

After `scatch save`, a "Save as" window opens so you can choose the name and
folder. It isn't visible here, because only the terminal was recorded.

```sh
scatch start --buffer 2m --dir ~/Samples --format flac   # these three are required
# ...listen to music...
scatch save    # keep what you just heard
scatch save --quick   # same, without the dialog, see "Save from your phone"
scatch monitor --fps 10   # live view (optional), see below
scatch stop
```

| Option | Default | Meaning |
|---|---|---|
| `--buffer` | required | How much audio to keep: `45s`, `2m`, `1m30s`, `1h` |
| `--dir` | required | Folder the save dialog opens in, and where `scatch save --quick` saves. If it doesn't exist, `scatch start` says so before asking to continue, then creates it |
| `--format` | required | `flac` (lossless, about half the size) or `wav` |
| `--rate` | `48000` | Sample rate in Hz, 8000 to 192000 |
| `--source` | `@DEFAULT_MONITOR@` | What to record. The default is "what you hear on your default output". Another name must exist (`pactl list short sources`): scatch refuses unknown names |
| `-y`, `--yes` | off | Don't ask to confirm the memory use (for scripts) |
| `--foreground` | off | Run in the terminal (Ctrl+C to stop), useful for debugging |

Files are saved as 24-bit, stereo.

Logs are in `$XDG_RUNTIME_DIR/scatch/daemon.log` (usually
`/run/user/<your user id>/scatch/daemon.log`). With `--foreground` they are
printed in the terminal instead.

scatch finds its running copy through that folder, which belongs to your
desktop session. From a place without it (an ssh login, cron, `sudo`),
scatch uses `/tmp/scatch-<your user id>` instead, so it can't see the
scatch started on your desktop: `scatch save` there says it isn't running.
Run scatch commands from your desktop session.

What happens to a snapshot:
- **Cancel** in the dialog, or Ctrl+C before or while the dialog is open:
  it is discarded. (Ctrl+C while the file is being copied to another disk
  keeps it under its default name, since you had already chosen to save.)
- **A name without extension** (`kick`): saved as `kick.flac`. If that file
  already exists, it becomes `kick-2.flac` rather than replacing it.
- **Another disk** (e.g. a USB stick): the sample is copied there under a
  hidden name first and renamed once complete, so a failed copy never
  leaves a half-written file under the name you chose.
- **Anything goes wrong** (no dialog could open, the chosen folder isn't
  writable, disk full...): it is kept in the `--dir` folder under its
  default name, `scatch-<date>-<time>.flac`, and a notification says so.
  A sample is only ever lost if you asked for it.
- **Encoding fails** (e.g. the `--dir` disk is full): there is no file
  yet, so nothing can be kept, and `scatch save` says why. The audio is
  still in memory, though: free some space and run `scatch save` again.

While a save is in progress, the snapshot is a hidden file
`.scatch-*.partial.flac` in the `--dir` folder, so that folder needs free
space for it. Leftovers (after a crash, or a `scatch save` that was killed)
are deleted when scatch starts, if they are more than 1 hour old; younger
ones may belong to a save whose dialog is still open.

If capture stops on its own (PipeWire restarted or crashed, a source you
named was unplugged...), scatch keeps running with the audio it had: you
get a notification, `scatch monitor` shows **■ NOT RECORDING**, and
`scatch save` still saves everything up to that moment (it prints a note
saying so). Nothing new is recorded until you run `scatch stop`, then
`scatch start` again; scatch doesn't restart capture by itself.

Memory use: about 22 MB per minute of buffer (48 kHz, stereo, 32-bit float),
so 1 hour is about 1.3 GB. `scatch start` shows the exact amount and your
available RAM, and asks before starting. The whole amount is taken as soon
as scatch starts, not gradually as the buffer fills. Saving briefly needs twice that,
because the buffer is copied so capture can continue.

Limits: the buffer must be at least 1 s, and at most half your available
RAM (so the copy made while saving still fits). Above that, `scatch start`
refuses, even with `--yes`.


## Live view: `scatch monitor`

![Terminal recording: scatch monitor shows left and right level meters moving with the music while the buffer fills up](demo/monitor.gif)

Opens a view of the running scatch in your terminal, refreshed `--fps`
times a second (required, 1 to 30: 10 is plenty, 30 is fluid). The bottom
line shows the monitor's own measured CPU use, e.g. `Monitor: 30 fps · 2.1% CPU`.
It doesn't include what your terminal app spends drawing, which is often
the larger part: compare in your system monitor if in doubt.

It is a sanity check, so you don't miss a sample because nothing was
actually coming in, or the level was far too low:

- **● RECORDING**, or a red **⚠ SILENT for 12s** once nothing above −60 dBFS
  has come in for more than 5 s; or a red **■ NOT RECORDING**, with when
  and why, if recording stopped on its own (see above)
- a gain verdict on the loudest peak of the last 10 s: **Level OK**,
  **Too quiet** (below −30 dBFS) or **CLIPPING** (0 dBFS reached)
- left/right level meters on a dBFS scale, moving like the peak meters of a
  DAW: up at once, then down at 20 dB per second. The white marker shows the
  latest peak: it waits 0.75 s, then falls too. A red **CLIP** flag stays for
  2 s after a clip
- buffer fill as a bar and `45/3600s (1%)`
- source, format, RAM, folder, number of saves and the last saved file
- the thresholds above, so you always know what the warnings mean

It takes over the terminal like `htop` does, and your previous output comes
back when you close it. `q` or Ctrl+C closes the view only; capture keeps running. You can open and close
it as often as you like. It keeps updating while a save is being encoded.

With a fractional display scale (such as 125%), Konsole can leave a fine line
above the meters. scatch works around it by redrawing the empty row above them
at every frame. If you still see such a line, it comes from the terminal and
doesn't affect the recording.

## Save from your phone (KDE Connect)

`scatch save --quick` opens no dialog: it saves straight into the `--dir`
folder as `scatch-<date>-<time>.flac` (or `.wav`), and a notification says how
it went and where the file is. An existing file is never replaced: the new one
gets `-2` added to its name.

That makes it usable from your phone with
[KDE Connect](https://kdeconnect.kde.org/), once phone and computer are paired:

1. On the computer, open KDE Connect's settings and select your phone.
2. Enable **Run commands**, open its settings and add a command. Name: what you
   like, e.g. `Save sample`. Command:
   ```sh
   ~/.local/bin/scatch save --quick
   ```
   The full path matters: KDE Connect may not look in `~/.local/bin`.
3. To see the result on your phone, enable **Send notifications** too (it is
   off by default). It forwards every app's notifications; once scatch has
   shown one, you can untick the others in its settings. On the phone, KDE
   Connect must be allowed to receive notifications.
4. On the phone, open KDE Connect, then **Run command**, and tap `Save sample`.

Start scatch on the computer first. If it isn't running, the notification
says so.

## Choosing what to record (qpwgraph)

By default scatch records what you hear: the *monitor* of your default
output. `scatch start` prints which output that is before starting.

In the PipeWire graph, scatch is a node called **scatch** with two input
ports (left and right). Open qpwgraph (`sudo apt install qpwgraph`) to take
full control: remove its link to your output, or drag in links from any app,
output monitor or microphone. Several sources are mixed together.

Things that can be confusing:
- The default output is picked once, when scatch starts. If you change it
  later (say, speakers to Bluetooth headphones), scatch keeps recording the
  old one: restart scatch, or rewire it in qpwgraph.
- **A link you draw by hand lasts only as long as both nodes exist.** Some
  apps remove their node when they go quiet and create a new one when they
  play again. Firefox does this a few seconds after you pause: its node
  disappears from qpwgraph, taking your link to scatch with it, and when
  you press play the new node goes to your default output only. scatch is
  still running and recording; it just isn't getting that app any more.
  The same happens to all your hand-drawn links when scatch restarts,
  because its own node is recreated too.

**To make your wiring stick**, save it as a qpwgraph *patchbay*:
1. Draw the links you want in qpwgraph (e.g. Firefox → scatch).
2. Patchbay > Save, pick a file.
3. Enable Patchbay > Activated, and keep qpwgraph running (it can sit in
   the system tray).

qpwgraph then redraws those links every time a node with the same name
appears: Firefox after a pause, scatch after a restart. It matches apps by
name, so "Firefox" means all of Firefox's audio, not one particular tab.

scatch never records your microphone unless you name it. Left alone,
PipeWire would record your default *input* (usually the microphone) when
the requested source can't be found; scatch tells it not to:
- recording an output (the default, or a `--source` ending in `.monitor`):
  if PipeWire has to pick a target itself, it may only pick an output. So
  if the output you named disappears (headphones unplugged), scatch may
  move to another output's sound rather than stop, but never to a mic;
- any other `--source` you name: if it is missing, or disappears later
  (a USB device unplugged), scatch stops capturing rather than record
  something else. The audio recorded until then stays in the buffer.

## How it works

```
scatch start ──spawns──► daemon: parec → ring buffer (last N seconds, in RAM)
scatch save  ──socket──► daemon copies the buffer, writes a temp file
             ◄─reply───  then scatch opens the save dialog and moves the file
scatch monitor ─socket─► daemon replies with levels + fill, --fps times/second
scatch stop  ──socket──► daemon finishes any save in progress, then exits
```

Only one daemon can run at a time: it holds a lock on
`$XDG_RUNTIME_DIR/scatch/scatch.lock` for as long as it lives, and the
system releases that lock automatically when it exits, even after a crash.

The code in `src/scatch/` is commented for learning; start with `__init__.py`.

## How AI was used

Claude, Anthropic's AI model, wrote almost all of scatch: the code, the tests
and the docs. Quentin directed the work and is responsible for what gets merged.

**Quentin** had the idea, decided how scatch should behave, accepted or rejected
Claude's proposals, tested on his own computer, recorded the demo GIFs and
merged every pull request. He looked at the diff most of the time. Where he
didn't know the language, that was only a very brief overview.

**Claude** proposed designs, wrote the changes and audited the code twice.

### Two audits, each in a fresh context window

Claude read the code again **without the conversation in which it was written**,
so it had to judge the code itself, not its memory of why it was written that
way. Each audit ranked its findings by severity.

1. The first covered the whole repo. It found, among others, a crash during slow saves. Its findings were
   handled in pull requests 4 to 8.
2. The second focused on the code changed since then, starting from the first
   report and the project notes. It found that the whole buffer was lost if the
   sound system restarted. Its findings were handled in pull requests 9 to 11.

### Rules and limits

**The rules Claude works under**
- Describe each pull request first, and open it only after Quentin says "go".
- Never merge.
- Never run anything on Quentin's computer without his consent. Lint and tests
  may run in a separate cloud sandbox.
- Show the commands it runs, and say so when an idea is bad.
- List what to check by hand in each pull request. Unticked boxes stay visible.

Lint and tests also run on GitHub for every pull request.

**The limits**
- These rules are instructions, not technical locks.
- Claude also wrote the tests. A fresh context window is not a different
  reviewer: the audits were done by the same AI, and nobody other than Quentin
  has reviewed the code.
- Claude's fixes have caused new bugs. One made the volume keys stop the
  recording; testing by hand caught it.
- The automated tests use simulated audio. Real audio was only tested by hand,
  on one computer (Debian 13, KDE Plasma, Wayland).
- Not everything was tested by hand, see below.

The [merged pull requests](https://github.com/QC84/sample-catcher/pulls?q=is%3Apr+is%3Amerged)
show the details. They appear under Quentin's name, but the commits credit Claude.

## What was tested

The first three pull requests have no checklist. Pull requests 4 to 17 list
their manual checks: 80 of 101 were ticked. Eight of the 21 others are in
[PR 9](https://github.com/QC84/sample-catcher/pull/9): Quentin tested an earlier
version by hand, then the messages were reworded and the checks were not repeated.

As of December 2026:

| Tested by hand | Automated tests only | No recorded test |
|---|---|---|
| Start, save, monitor, stop | Disk full during a save | X11 |
| Save dialog on KDE: cancel, existing name, folder you can't write to | `scatch save` killed in the middle | GNOME and other desktops |
| Saving to another disk | Stopping scatch while it starts | Unplugging a recorded USB device |
| Volume keys and output changes: never linked to the microphone | Saving as WAV | Quick save with the screen locked |
| Sound system restart | | qpwgraph patchbay steps |
| Quick save from a phone | | |

Found a bug? Check here first: the last two columns are the likeliest places.

## Not in v1

Autostart at login.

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

## Regenerate the GIFs

```sh
make demo      # records demo/start-save.gif and demo/monitor.gif
```

Do this when scatch's messages change. Stop scatch first and play some music:
the GIFs have no sound, but the meters need something to show. They do show
the name of your audio output and your available RAM.

It needs [VHS](https://github.com/charmbracelet/vhs) version 2 or later, which
plays the `.tape` scripts in `demo/`, and ffmpeg. This installs both, after
adding the package source run by VHS's makers:

```sh
sudo mkdir -p /etc/apt/keyrings
curl -fsSL https://repo.charm.sh/apt/gpg.key | sudo gpg --dearmor -o /etc/apt/keyrings/charm.gpg
echo "deb [signed-by=/etc/apt/keyrings/charm.gpg] https://repo.charm.sh/apt/ * *" | sudo tee /etc/apt/sources.list.d/charm.list
sudo apt update && sudo apt install vhs ffmpeg
vhs --version   # should say 2.something
```
