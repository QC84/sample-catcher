# Script played by VHS to make monitor.gif. `make demo` plays it right after
# start-save.tape, which leaves scatch running: there is nothing to monitor
# otherwise.

Output demo/monitor.gif
Set Columns 96
Set Rows 24
Set FontSize 18
Set Padding 20
Set Framerate 10
Set TypingSpeed 60ms

Sleep 1s
Type "scatch monitor --fps 10"
Sleep 500ms
Enter
Wait+Screen /RECORDING|SILENT/
Sleep 12s
Type "q"
Sleep 2s
