# bricktop

[![PyPI](https://img.shields.io/pypi/v/bricktop?style=for-the-badge&logo=pypi&logoColor=white&color=FF3621)](https://pypi.org/project/bricktop/)
[![Python](https://img.shields.io/pypi/pyversions/bricktop?style=for-the-badge&logo=python&logoColor=white&color=FF3621)](https://pypi.org/project/bricktop/)
[![License](https://img.shields.io/badge/license-GPL--3.0-FF3621?style=for-the-badge)](LICENSE)

A Textual TUI system monitor for Databricks. Think `btop` or `k9s`, but for your Databricks workspace.

![bricktop over sample data: the Now tab with a failed run, a run that is running long and an idle cluster, the tasks and stack trace of the failed run, the Compute tab with a SQL warehouse and a cluster with its tags and recent events, the runs as the scope widens to everyone, a watched run and the toast when a run fails](https://raw.githubusercontent.com/rattle99/bricktop/master/assets/demo.gif)

Recorded from `bricktop --demo`, which runs on sample data.

## Features

- Now tab: what needs attention (runs that failed in the last 24 hours, runs running far longer than their job usually takes, and idle clusters with auto-stop off), what is running (runs, clusters and SQL warehouses), and the recent activity.
- Compute tab: your all-purpose clusters with state, uptime, workers, and idle time, and your SQL warehouses with state, size, running clusters, and auto-stop; the detail panel adds the tags of the selected cluster or warehouse and the five most recent events of a cluster.
- Runs tab: your runs started in the last 3 days by default, plus anything still active, with state, start time, and duration, in yellow for a run far longer than its job usually takes. See [Long runs](#long-runs).
- Run detail: press `Enter` on a run for its tasks and their states, the error and stack trace of a failed task, its parameters and the last runs of the same job.
- Activity tab: live merged feed of cluster events, warehouse state changes, and run state transitions.
- The default view is your own clusters, warehouses and runs. Press `m` to widen it to tagged work or to everyone's.
- Work launched by a script, CI or a coding agent can be watched as its own scope. See [Using with coding agents](#using-with-coding-agents).
- `bricktop status` prints one line for a tmux or shell status bar, with the running, failed and idle work and the compute that is up, or JSON for scripts. See [Status line](#status-line).
- Notifications: a toast and the terminal bell when a run of yours fails or a cluster of yours sits idle, and a command of your own if you set one. See [Notifications](#notifications).
- Interactive refresh control. Press `+` and `-` to tune the polling interval.
- Reads `~/.databrickscfg` transparently if you already use the Databricks CLI.

## Install

```sh
pipx install bricktop          # recommended
uv tool install bricktop       # alternative
```

Or run without installing:

```sh
uvx bricktop
```

Requires Python 3.11 or newer and a Databricks workspace you can sign in to,
with the Databricks CLI or a Personal Access Token. Linux and macOS only.

## Quick start

To look around first, `bricktop --demo` shows sample data without a workspace.

Sign in with the Databricks CLI, then start bricktop with the profile the
login was saved under (the CLI asks for its name):

```sh
databricks auth login --host <workspace url>
bricktop --profile NAME
```

A login saved as `DEFAULT` needs no `--profile`.

Or run `bricktop` alone: when it finds no workspace, a dialog asks for the
workspace URL (e.g. `https://dbc-xxxxxxxx.cloud.databricks.com`). Leave the
token empty there to use the login you made for that workspace. A Personal
Access Token is the alternative; to create one, open the Databricks UI and
go to **User Settings > Developer > Access tokens > Generate new token**.
What you enter is saved to `~/.config/bricktop/config.toml` with permission
`600`.

When a sign-in without a token fails, the banner names the command to
run. See [Credentials](#credentials) for where bricktop looks for a
workspace.

## Credentials

bricktop takes the workspace from the first of these that names a host:

1. The profile named with `--profile`. When given, nothing else is consulted.
2. `DATABRICKS_HOST`, with `DATABRICKS_TOKEN` when it is set.
3. The workspace saved in `config.toml`.
4. The `DEFAULT` profile of `~/.databrickscfg`.

Profiles are read from `~/.databrickscfg`, or from the file that
`--databricks-cfg` or `DATABRICKS_CONFIG_FILE` names.

A token is optional. Without one the Databricks SDK signs in the way the
profile or the environment is set up, for example with a login made by
`databricks auth login`, which needs the Databricks CLI installed. A profile
with `auth_type = external-browser` is not supported.

When the credentials do not come from the environment, the `DATABRICKS_*`
variables are ignored (all but `DATABRICKS_CONFIG_FILE` and
`DATABRICKS_CLI_PATH`), so a token exported in the shell is never mixed into
a profile.

## Keys

| Key | Action |
|---|---|
| `?` | Help overlay |
| `f` | Freeze / unfreeze polling |
| `+` / `-` | Adjust refresh interval (2 to 60s); `=` works as `+` |
| `r` | Force refresh now / retry a failed setup |
| `Enter` | Show the detail of the selected run (`Esc` or `q` closes it); on a cluster or warehouse of the Now tab, go to it on the Compute tab |
| `o` | Open the selected cluster, warehouse or run in the browser |
| `y` | Copy link to the page of the selected cluster, warehouse or run |
| `w` | Watch the selected run, or stop watching it: you are told once when it ends |
| `/` | Filter the Compute or Runs table by text or id; Enter keeps the filter, Esc clears it |
| `m` | Cycle the scope: mine, tagged, everyone |
| `t` | Cycle theme; the last one is remembered (see [Theme](#theme)) |
| `1` `2` `3` `4` | Jump to Now, Compute, Runs, Activity |
| `q` | Quit |

## Scope

The scope decides whose clusters, warehouses and runs are shown, on every tab
and in the stat cards. Press `m` to cycle through the scopes; the header shows
the current one.

| Scope | Shows |
|---|---|
| `mine` | What you created. This is the default. |
| `tagged` | Work that something else launched on your behalf, such as a script, CI or a scheduler. |
| `everyone` | Everything in the workspace. |

Earlier versions listed everyone's clusters on what was then the Clusters tab;
the Compute tab follows the scope like the rest, so press `m` to see the other
clusters again.

Three keys in the `[ui]` section of `config.toml` control the scope:

| Key | Meaning |
|---|---|
| `scope` | The scope bricktop starts in: `mine`, `tagged` or `everyone`. Saved on quit. |
| `tag_prefix` | A run, cluster or warehouse is tagged when its name starts with this text. |
| `tag_user` | A run, cluster or warehouse is tagged when this user or service principal created it. |

```toml
[ui]
scope = "tagged"
tag_prefix = "ci-"
tag_user = "ci-bot@example.com"
```

Setting one of the two tag keys is enough. While both are empty, `m` skips
`tagged`.

## Using with coding agents

A coding agent can submit runs and start clusters for you while you do
something else. bricktop can keep that work in view.

When the agent signs in with your login, its runs are created as you, so
`mine` mixes them with everything else you launched. A run submitted once,
rather than from a defined job, cannot carry tags, so the name is what tells
them apart. Tell the agent to start every run name, and the name of any
cluster it creates, with a fixed prefix. For example, in its instructions:

```
Start the name of every Databricks run and cluster you create with "agent-".
```

Then set the same prefix in `config.toml` and restart bricktop (see
[Scope](#scope)):

```toml
[ui]
tag_prefix = "agent-"
```

When the agent runs as its own service principal, set `tag_user` to that
principal instead, and no naming rule is needed.

Keep bricktop in a pane beside the agent and press `m` until the header shows
`scope: tagged`. Below 100 columns the detail panel moves under the table and
the stat cards shrink; below 24 rows both are hidden. A failed run shows its
reason and the full message in the detail panel at any width, and the Now tab
lists each failure with its reason at any width. Press `Enter` on the run to
see the error and stack trace of the task that failed. On a wide terminal, from
about 175 columns, the reason is next to the state as well. A queued or
waiting run shows why it waits in the same places. A cluster's idle time
shows against its auto-stop, in red when the cluster has auto-stop off and has
reported no activity for 30 minutes. The idle time is the one the workspace
reports, and shows as `-` when it reports none since the cluster last started.
Press `y` to copy the link of the selected run and give it to the agent.
When one of the agent's runs fails, bricktop tells you with a toast and the
terminal bell (see [Notifications](#notifications)).

A script or an agent can read a summary without the interface, with
`bricktop status --json --scope tagged`. Each failed run comes with its id,
name, reason and link, so it can be followed up without a search.

To try the `tagged` scope on sample data, run `bricktop --demo` and press `m`.

## Status line

`bricktop status` prints one line, such as `2 running, 1 failed, 1 idle, 3 up`,
and exits:

- running: runs in scope that are active now.
- failed: runs in scope that failed in the last 24 hours.
- idle: running clusters that have auto-stop off and have reported no
  activity for 30 minutes.
- up: running clusters and SQL warehouses.

It counts the scope saved in `config.toml` unless `--scope` names another, and
it looks at runs started in the last 24 hours, or in the
[run window](#run-window) when that is shorter. In tmux:

```
set -g status-interval 30
set -g status-right "#(bricktop status)"
```

When it cannot answer within 10 seconds, or at all, it prints `bricktop ?`, or
with `--json` a JSON object with one key, `error`, and exits with a non-zero
code. `bricktop status --json` prints the counts, with `clusters_up` and
`warehouses_up` apart, and the failed runs, idle clusters and active runs for
scripts. To see it on sample data, run `bricktop --demo status`.

## Notifications

While it runs, bricktop tells you when something of yours needs you:

- a run that fails,
- a cluster that has auto-stop off and has reported no activity for 30
  minutes.

This goes for your own work and for tagged work (see [Scope](#scope)). What
had already failed or was already idle when bricktop started is not
announced.

To follow one run, press `w` on it on the Now or Runs tab or in its detail;
any run that has not ended can be watched, whoever started it. When it
ends you are told once, with its result. Press `w` again to stop watching.
Watches last until bricktop quits, and at most 20 runs are watched at once.
A watched run that bricktop cannot read three times in a row is dropped,
with a notification.

A notification is a toast in bricktop and the terminal bell, which a
terminal or tmux can turn into a visual flag or mute.

To pass it on to the desktop as well, set the `notify_command` key in the
`[ui]` section of `config.toml` to a command of your own. On Linux:

```toml
[ui]
notify_command = "notify-send bricktop"
```

On macOS, if `terminal-notifier` is installed:

```toml
[ui]
notify_command = "terminal-notifier -title bricktop -message"
```

bricktop runs the command once for each notification and passes the
message, such as `Run failed: nightly-etl: RUN_EXECUTION_ERROR`, as one last
argument. No shell is involved: the setting is split into arguments once,
and nothing in the name of a run or cluster is ever executed. bricktop reads
the key at start. The command is given 10 seconds and runs without the
`DATABRICKS_*` variables, and a command that fails is reported once.

## Run window

By default the Runs tab lists the runs started in the last 72 hours, plus
anything still active. The `run_window_hours` key in the `[ui]` section of
`config.toml` changes how far back it looks, from 1 to 168 hours (one week).
bricktop reads it at start.

```toml
[ui]
run_window_hours = 168
```

## Long runs

A run that is still going after far longer than its job usually takes is
listed under Needs attention on the Now tab, and its duration shows in yellow
on the Runs tab. What a job usually takes is the median duration of its last
10 successful runs; a run is long once it has run more than twice that, and
at least 10 minutes more. The detail panel and the run's detail say how long
its job usually takes.

The `flag_long_runs` key in the `[ui]` section of `config.toml` turns this on
or off. It is `true` by default; with `false`, bricktop reads no job history
and flags no run. bricktop reads it at start.

```toml
[ui]
flag_long_runs = false
```

## Theme

Press `t` to cycle through the themes. The one in use is saved on quit, as the
`theme` key in the `[ui]` section of `config.toml`, and bricktop starts in it
the next time. It is `textual-dark` by default; the others are `nord`,
`gruvbox`, `tokyo-night`, `dracula`, `monokai`, `ansi-dark` and `ansi-light`.

```toml
[ui]
theme = "nord"
```

## Files

| Path | Purpose |
|---|---|
| `~/.config/bricktop/config.toml` | UI preferences, plus the workspace URL and token only if they were entered in the setup dialog. chmod 600. |
| `~/.local/state/bricktop/bricktop.log` | Rotating log file (2 MB, 3 backups). |
| `~/.databrickscfg` | Read transparently if present; never written. |

The first two paths honour `XDG_CONFIG_HOME` and `XDG_STATE_HOME` if set.
bricktop creates its own directories readable only by you (mode 700) and
keeps the log and its backups at mode 600.

## Troubleshooting

When something looks wrong, run:

```sh
bricktop doctor
```

It prints the resolved paths, the credential source, and runs a
`current-user me` call to verify connectivity. It takes the same
`--profile`, `--config`, `--databricks-cfg` and `--transport` options as
the app, so it checks the same credentials. Errors and their tracebacks
are logged to `~/.local/state/bricktop/bricktop.log`.

bricktop falls back to the `databricks` CLI automatically when the
Python SDK gets no response from your workspace (connection, TLS or
timeout errors), or when the workspace refuses even to identify you, for
example because an IP access list rejects the SDK's requests. A
permission error on a single resource does not switch transports. A
one-time toast notifies you of the switch. To force a specific transport,
pass `--transport sdk` or `--transport cli`. The fallback is developed
against Databricks CLI 1.32; older versions may lack flags it uses.
Without a token, a sign-in that fails at start-up is reported and does
not switch to the CLI.

The fallback requires the official Databricks CLI on `PATH`:

```sh
brew tap databricks/tap && brew install databricks            # macOS
curl -fsSL https://raw.githubusercontent.com/databricks/setup-cli/main/install.sh | sh   # Linux
```

See the [Databricks CLI install guide](https://docs.databricks.com/aws/en/dev-tools/cli/install)
for other methods.

## CLI reference

```
bricktop                                # launches TUI (auto-fallback by default)
bricktop configure                      # opens the config modal in a one-shot run
bricktop doctor                         # prints resolved paths and connectivity
bricktop doctor --profile staging       # options also work after the subcommand
bricktop status                         # one line for a status bar, then exits
bricktop status --json                  # the same summary as JSON for scripts
bricktop status --scope tagged          # counts this scope, not the saved one
bricktop --debug                        # enables debug logging
bricktop --reset-config                 # deletes config.toml before launching
bricktop --demo                         # sample data, no workspace or credentials
bricktop --config /path/to/cfg.toml     # alternate bricktop config file
bricktop --databricks-cfg /path/to/cfg  # alternate ~/.databrickscfg path
bricktop --profile staging              # use this profile of the databricks cfg
bricktop --transport sdk                # force the Python SDK transport
bricktop --transport cli                # force the databricks CLI transport
bricktop --version                      # prints the version and exits
bricktop --help                         # lists the options; also after a subcommand
```

An explicit `--profile` wins over `DATABRICKS_HOST` and `DATABRICKS_TOKEN`, and
over credentials saved in `config.toml`. The profile needs a host; a token is
optional (see [Credentials](#credentials)).

## Development

```sh
git clone https://github.com/rattle99/bricktop.git
cd bricktop
uv sync --dev
uv run pytest
uv run bricktop
```

Re-record the animation at the top with `vhs assets/demo.tape` (needs vhs).

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
