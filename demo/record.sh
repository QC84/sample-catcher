#!/usr/bin/env bash
# Records the README's GIFs. Run it with `make demo`.
#
# It uses your real sound (play some music), but a temporary home folder:
# your own samples aren't touched, and your username isn't in the GIFs.
set -euo pipefail           # stop at the first error
cd "$(dirname "$0")/.."     # the repo folder, wherever this was run from

for tool in vhs ffmpeg; do
    if ! command -v "$tool" >/dev/null; then
        echo "$tool not found: see \"Regenerate the GIFs\" in README.md"
        exit 1
    fi
done

# A running scatch holds this lock (see ipc.py). The demo ends with
# `scatch stop`, which would throw away the audio you have in memory.
lock="${XDG_RUNTIME_DIR:?run this from your desktop session}/scatch/scatch.lock"
if [ -e "$lock" ] && ! flock --nonblock "$lock" true; then
    echo "scatch is already running. Save what you need, run \`scatch stop\`, then try again."
    exit 1
fi

demo_home=/tmp/scatch-demo  # a short path, because it is visible in the GIFs
if ! mkdir -m 700 "$demo_home"; then
    echo "If it is left over from an earlier recording, delete it: rm -r $demo_home"
    exit 1
fi

cleanup() {
    .venv/bin/scatch stop >/dev/null 2>&1 || true   # may not be running
    rm -rf "$demo_home"
}
trap cleanup EXIT           # runs however the script ends, Ctrl+C included

# Programs in this folder are found before the system's own.
mkdir "$demo_home/bin"
ln -s "$PWD/demo/fake-save-dialog.sh" "$demo_home/bin/kdialog"
ln -s "$PWD/demo/fake-save-dialog.sh" "$demo_home/bin/zenity"
ln -s "$(type -P true)" "$demo_home/bin/notify-send"   # no desktop pop-ups

read -rp "Play some music, then press Enter (takes about a minute). "

# .venv/bin: record this repo's scatch, not the one installed with pipx.
export HOME="$demo_home" PATH="$demo_home/bin:$PWD/.venv/bin:$PATH"
unset PS1 PROMPT_COMMAND    # use VHS's plain "> " prompt, not yours

vhs demo/start-save.tape    # leaves scatch running for the next one
vhs demo/monitor.tape

ls -lh demo/*.gif
