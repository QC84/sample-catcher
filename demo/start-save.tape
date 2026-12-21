# Script played by VHS (https://github.com/charmbracelet/vhs) to make
# start-save.gif. Don't run it directly: `make demo` prepares a temporary home
# folder and the stand-in save dialog first (see record.sh).
#
# "Wait+Screen /text/" pauses until that text is on screen, so the recording
# follows scatch's real speed. If it never shows up, VHS stops with an error.

Output demo/start-save.gif
Set Columns 90
Set Rows 16
Set FontSize 20
Set Padding 20
Set Framerate 20
Set TypingSpeed 60ms

Sleep 1s
Type "scatch start --buffer 2m --dir ~/Samples --format flac"
Sleep 500ms
Enter
Wait+Screen /Continue\?/
Sleep 4s
Enter
Wait+Screen /Run `scatch save`/
Sleep 3s

Type "# ...you hear something worth keeping..."
Enter
Sleep 2s
Type "scatch save"
Sleep 500ms
Enter
Wait+Screen /saved .*kick/
Sleep 4s
