# The animation at the top of the README: `bricktop --demo`, sample data only.
#
# To record it again, from the repository root:
#
#   uv sync
#   vhs assets/demo.tape
#
# The set-up is hidden. It puts the project's .venv/bin first on PATH and
# points the XDG directories at a fresh temporary one, so the recording never
# touches the real bricktop config, log or cache; a hidden step at the end
# removes that directory. Times are shown in UTC.

Output assets/demo.gif

Set Shell "bash"
# 130 columns by 36 rows: the wide layout, still readable when the README
# shows the image about 900 pixels wide.
Set FontSize 16
Set Width 1372
Set Height 740
Set Padding 20
Set Framerate 12
Set TypingSpeed 50ms

Hide
Type 'export PATH="$PWD/.venv/bin:$PATH"'
Enter
Type 'tmp="$(mktemp -d)"'
Enter
Type 'export XDG_CONFIG_HOME="$tmp/config" XDG_STATE_HOME="$tmp/state" XDG_CACHE_HOME="$tmp/cache"'
Enter
Type "export TZ=UTC"
Enter
Type "clear"
Enter
Sleep 500ms
Show

Type "bricktop --demo"
Sleep 300ms
Enter
# The header shows the badge once the app is up; the Now tab fills once the
# clusters and the runs have both come.
Wait+Screen /DEMO/
Wait+Screen /analytics-adhoc/
Sleep 2500ms

# Now: Enter on the run on top of Needs attention, the one that failed.
Enter
Wait+Screen /Last runs of the job/
Sleep 3500ms
Escape
Sleep 500ms

# Clusters: the idle one on top is flagged. Two rows down is feature-eng,
# starting up; its panel reads the events once the cursor rests.
Type "2"
Sleep 1500ms
Down@300ms 2
Wait+Screen /STARTING by/
Sleep 2200ms

# Runs: mine, then tagged, then everyone.
Type "3"
Sleep 1500ms
Type "m"
Sleep 1800ms
Type "m"
Sleep 1800ms
# Four rows down is one of the two runs that never end, whether or not the
# runs that start and fail about now have come in yet; watch it.
Down@250ms 4
Sleep 400ms
Type "w"
Sleep 1500ms

# The script fails a run of the demo user about 21 seconds in; its toast
# comes with the next refresh, however fast the app started.
Wait+Screen@20s /Run failed/
Sleep 2000ms

Type "q"
Sleep 700ms

Hide
Type 'rm -rf "$tmp"'
Enter
Sleep 300ms
