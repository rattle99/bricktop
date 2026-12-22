# The animation at the top of the README: `bricktop --demo`, sample data only.
#
# To record it again, from the repository root:
#
#   uv sync
#   vhs assets/demo.tape
#
# The set-up is hidden. It puts the project's .venv/bin first on PATH and
# points the XDG directories at a fresh temporary one, so the recording never
# touches the real bricktop config, log or cache. Times are shown in UTC.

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
# The header shows the badge once the app is up; start the clock there.
Wait+Screen /DEMO/
Sleep 2500ms

# Clusters: the idle one on top is flagged; one row down, and the detail
# panel follows.
Type "2"
Sleep 2200ms
Down
Sleep 1500ms

# Runs: down to the run that failed; the panel shows why.
Type "3"
Sleep 800ms
Down@200ms 3
Sleep 2700ms

# Scope: mine, then tagged, then everyone.
Type "m"
Sleep 1800ms
Type "m"
Sleep 2000ms

# Filter the runs, keep it for a moment, then clear it.
Type "/"
Sleep 300ms
Type@120ms "ci-"
Sleep 300ms
Enter
Sleep 1600ms
Escape
Sleep 800ms

# Activity: wait for the line the script brings at about 22 seconds in, so
# that a few new lines come in however fast the app started.
Type "4"
Wait+Screen /RUNNING -> (SUCCESS|FAILED)/
Sleep 1500ms

Type "q"
Sleep 700ms
