#!/bin/sh
# Stand-in for kdialog / zenity while the demo is recorded. VHS films the
# terminal only, so a real "Save as" window would be invisible, and the
# recording would wait for someone to click.
# Like the real ones, it prints the chosen path and exits 0 ("Save" clicked).
sleep 2   # about the time to type a short name
echo "$HOME/Samples/kick.flac"
