# bricktop

[![PyPI](https://img.shields.io/pypi/v/bricktop?style=for-the-badge&logo=pypi&logoColor=white&color=FF3621)](https://pypi.org/project/bricktop/)
[![Python](https://img.shields.io/pypi/pyversions/bricktop?style=for-the-badge&logo=python&logoColor=white&color=FF3621)](https://pypi.org/project/bricktop/)
[![License](https://img.shields.io/badge/license-GPL--3.0-FF3621?style=for-the-badge)](LICENSE)

A Textual TUI system monitor for Databricks. Think `btop` or `k9s`, but for your Databricks workspace.

![bricktop over sample data: the Now tab with a failed run, a run that is running long and an idle cluster, the tasks and stack trace of the failed run, the Compute tab with a SQL warehouse and a cluster with its tags and recent events, the runs as the scope widens to everyone, a watched run and the toast when a run fails](https://raw.githubusercontent.com/rattle99/bricktop/master/assets/demo.gif)

Recorded from `bricktop --demo`, which runs on sample data.

## Features

- See what needs attention: failed runs, [long runs](#long-runs) and idle clusters.
- See which runs, all-purpose clusters and SQL warehouses are active now.
- Open a run to see its tasks, its errors and the last runs of its job.
- Choose whose work you see: your own, tagged work or everyone's. See [Scope](#scope).
- Get a [notification](#notifications) when a run fails, a cluster is idle or a run that you watch ends.
- Print one [status line](#status-line) for tmux or a shell, or JSON for a script.
- See the work of a [coding agent](#use-with-coding-agents) in its own scope.
- Use the profiles that you already have in `~/.databrickscfg`.

## Install

bricktop runs on Linux and macOS. It needs Python 3.11 or newer.

```sh
pipx install bricktop          # recommended
uv tool install bricktop       # alternative
uvx bricktop                   # runs bricktop without an installation
```

### Databricks CLI

To sign in with `databricks auth login`, install the official Databricks CLI:

```sh
brew tap databricks/tap && brew install databricks            # macOS
curl -fsSL https://raw.githubusercontent.com/databricks/setup-cli/main/install.sh | sh   # Linux
```

For other methods, see the [Databricks CLI install guide](https://docs.databricks.com/aws/en/dev-tools/cli/install).

## Quick start

### Try it on sample data

Run `bricktop --demo`. The demo needs no workspace and no login. To see the
keys, press `?`. To quit, press `q`.

### Connect to your workspace

Use the Databricks CLI:

1. If you do not have the Databricks CLI, [install it](#databricks-cli).
2. Sign in. Replace `<workspace url>` and `NAME` with your own values. The
   command saves the login as the profile `NAME`.

   ```sh
   databricks auth login --host <workspace url> --profile NAME
   ```

3. Start bricktop with that profile. If the profile is `DEFAULT`, you do not
   need `--profile`.

   ```sh
   bricktop --profile NAME
   ```

Or use the setup dialog:

1. Run `bricktop`. If it finds no workspace, it opens the setup dialog.
2. Enter the workspace URL, for example `https://dbc-xxxxxxxx.cloud.databricks.com`.
3. If you have a Databricks CLI login for that workspace, leave the token empty.
   If not, enter a Personal Access Token. To create one, open the Databricks UI.
   Then go to **User Settings > Developer > Access tokens > Generate new token**.
4. Select **Save**. bricktop saves your input in `~/.config/bricktop/config.toml`.

To open the setup dialog again, run `bricktop configure`.

If a sign-in without a token fails, a banner at the top shows a command. Run
that command in another terminal to sign in. Then press `r` in bricktop. For
other problems, see [Troubleshooting](#troubleshooting).

## Tabs

| Tab | Shows |
|---|---|
| Now | What needs attention, what is running, and the recent activity. |
| Compute | All-purpose clusters with state, workers, uptime and idle time. SQL warehouses with state, size, running clusters and auto-stop. |
| Runs | The runs that started in the last 3 days, and all active runs, with state, start time and duration. The [setting](#settings) `run_window_hours` changes the 3 days. |
| Activity | Cluster events, and the state changes of clusters, SQL warehouses and runs. |

The Now tab shows these items under **Needs attention**:

- A run that failed in the last 24 hours.
- A [long run](#long-runs): a run that is still running after far longer than its job usually takes.
- An idle cluster: a running cluster that has auto-stop off and has reported no activity for 30 minutes.

The cards above the tabs show counts. [Status line](#status-line) explains them.

Press `Enter` on a run to open the run detail. It shows the tasks with their
states, the parameters and the last runs of the same job. For a failed task, it
shows the error and the stack trace.

The Compute and Runs tabs have a detail panel for the selected row. It includes
the tags of a cluster or a SQL warehouse, and the five most recent events of a
cluster. The detail panel and the Now tab show why a run failed or waits.

The Compute tab shows the idle time and the auto-stop of a cluster, for example
`42m / off`. The text is red for an idle cluster. The idle time is `-` if the
workspace has reported no activity since the cluster started.

The layout changes with the size of the terminal:

- About 175 columns or more: the Compute and Runs tabs also show the reason next to the state.
- Fewer than 100 columns: the detail panel moves below the table, and the cards become smaller.
- Fewer than 24 rows: bricktop hides the detail panel, the cards and the recent activity.

## Keys

| Key | Action |
|---|---|
| `?` | Show the help, or close it |
| `1` `2` `3` `4` | Go to the Now, Compute, Runs or Activity tab |
| `Enter` | Open the run detail (`Esc` or `q` closes it). For a cluster or a SQL warehouse on the Now tab, go to it on the Compute tab |
| `/` | Filter the Compute or Runs tab by text or id. `Enter` keeps the filter, and `Esc` clears it |
| `m` | Change the [scope](#scope): `mine`, `tagged`, `everyone` |
| `w` | [Watch](#watch-a-run) the selected run, or stop the watch |
| `o` | Open the page of the selected cluster, SQL warehouse or run in the browser |
| `y` | Copy the link to that page |
| `r` | Refresh now, or try a failed setup again |
| `f` | Freeze the refresh, or start it again |
| `+` / `-` | Make the refresh interval longer or shorter, from 2 to 60 seconds. `=` works as `+` |
| `t` | Change the theme. bricktop saves the theme on quit |
| `q` | Quit |

## Scope

The scope sets whose work (clusters, SQL warehouses and runs) you see on all tabs
and in the cards. Press `m` to change it. The header shows the current scope.

| Scope | Shows |
|---|---|
| `mine` | The work that you created. This is the default. |
| `tagged` | The work that a script, CI or a scheduler started for you. |
| `everyone` | All work in the workspace. |

To use `tagged`, set `tag_prefix`, `tag_user` or both in the
[settings](#settings). If both are empty, `m` skips `tagged`. To see `tagged` on
sample data, run `bricktop --demo`. Then press `m`.

## Settings

The settings are in the `[ui]` section of `~/.config/bricktop/config.toml`.
bricktop reads this file at start and writes to it on quit. To change a setting:

1. Quit bricktop first, or it can write the old value back.
2. Open the file. If it does not exist, create it.
3. Change the setting in the `[ui]` section.
4. Start bricktop.

| Setting | What it does | Default |
|---|---|---|
| `refresh_seconds` | Sets the refresh interval, from 2 to 60 seconds. Saved on quit. | `10` |
| `scope` | Sets the scope at start: `mine`, `tagged` or `everyone`. Saved on quit. | `"mine"` |
| `theme` | Sets the theme at start: `textual-dark`, `nord`, `gruvbox`, `tokyo-night`, `dracula`, `monokai`, `ansi-dark` or `ansi-light`. Saved on quit. | `"textual-dark"` |
| `tag_prefix` | `tagged` includes the work whose name starts with this text. | `""` |
| `tag_user` | `tagged` includes the work that this user or service principal created. | `""` |
| `run_window_hours` | Sets how far back the Runs tab looks, from 1 to 168 hours (one week). | `72` |
| `flag_long_runs` | If `true`, bricktop shows which runs are [long runs](#long-runs). | `true` |
| `notify_command` | Sets your own [command](#notification-command) for each notification. | `""` |
| `prod_host_patterns` | Sets a list of texts. If the workspace URL contains one of them, in upper or lower case, the header shows `PROD` in red. If not, it shows `non-prod`. | `[]` |

This is an example:

```toml
[ui]
refresh_seconds = 5
theme = "nord"
tag_prefix = "ci-"
tag_user = "ci-bot@example.com"
run_window_hours = 168
prod_host_patterns = ["prod"]
```

### Long runs

A run that is still running becomes a long run when its duration is more than
two times the usual duration of its job. The difference must also be at least 10
minutes. The usual duration is the median duration of the last 10 successful
runs of the job. The detail panel and the run detail show it.

The Now tab shows a long run under **Needs attention**. The Runs tab shows its
duration in yellow. If `flag_long_runs` is `false`, bricktop does not look for
long runs and does not show the usual duration.

## Status line

`bricktop status` prints one line, such as `2 running, 1 failed, 1 idle, 3 up`,
and exits:

- `running`: the runs that are active now.
- `failed`: the runs that failed in the last 24 hours.
- `idle`: the [idle clusters](#tabs).
- `up`: the running clusters and SQL warehouses.

The command counts the work in the saved scope. To count a different scope, add
`--scope`. The command reads the runs that started in the last 24 hours, or in
`run_window_hours` if that is shorter.

To show the line in tmux, add these lines to your tmux configuration:

```
set -g status-interval 30
set -g status-right "#(bricktop status)"
```

`bricktop status --json` prints a JSON object for scripts. It includes these fields:

- `running`, `failed`, `idle`, `clusters_up` and `warehouses_up`: the counts.
- `attention`: the failed runs and the idle clusters. Each entry includes `id`, `name`, `reason` and `url`.
- `runs`: the active runs.

If the command fails or gets no answer in 10 seconds, it prints `bricktop ?`.
With `--json`, it prints a JSON object with one field, `error`. In these cases
the exit code is not zero. To see the line on sample data, run
`bricktop --demo status`.

## Notifications

A notification is a short message on the screen, together with the terminal
bell. Your terminal or tmux can show the bell as a visual signal, or mute it.
bricktop sends a notification in these cases:

- A run fails.
- A cluster becomes an [idle cluster](#tabs).
- A run that you watch ends.

The first two cases apply to your own work and to tagged work (see
[Scope](#scope)). They do not include what failed or was idle before bricktop
started.

### Watch a run

Select a run on the Now or Runs tab, or open the run detail. Then press `w`.
When the run ends, bricktop tells you its result once. To stop the watch, press
`w` again.

You can watch any run that has not ended, whoever started it. You can watch 20
runs at the same time. The watches end when you quit bricktop. If bricktop cannot
read a run three times in a row, it stops the watch and tells you.

### Notification command

To send each notification to a command of your own, for example to the desktop,
set `notify_command`:

```toml
[ui]
notify_command = "notify-send bricktop"                            # Linux
# notify_command = "terminal-notifier -title bricktop -message"    # macOS, with terminal-notifier
```

- bricktop runs the command once for each notification. The last argument is the message, for example `Run failed: nightly-etl: RUN_EXECUTION_ERROR`.
- bricktop uses no shell. It never executes text from the name of a run or a cluster.
- The command must end in 10 seconds. It does not get the `DATABRICKS_*` variables.
- If the command fails, bricktop tells you once.

## Use with coding agents

A coding agent can submit runs and start clusters for you. bricktop can show
that work in the scope `tagged`.

If the agent signs in with your login, you are the creator of its runs. Thus,
`mine` shows them together with your other runs. A run that is submitted once,
without a job, cannot have tags. Use the name to identify the work of the agent:

1. Add this line to the instructions of the agent:
   `Start the name of every Databricks run and cluster you create with "agent-".`
2. Quit bricktop.
3. Set `tag_prefix = "agent-"` in the [settings](#settings).
4. Start bricktop in a terminal pane next to the agent.
5. Press `m` until the header shows `scope: tagged`.

If the agent signs in as its own service principal, set `tag_user` to that
principal. Then the names do not need a prefix.

Then follow the work of the agent:

- When a run fails, bricktop sends you a [notification](#notifications).
- To see the error and the stack trace, press `Enter` on the run.
- To copy the link to the run for the agent, press `y`.
- To get a [summary](#status-line) for the agent or a script, run `bricktop status --json --scope tagged`.

## Credentials

bricktop uses the first of these sources that has a workspace URL:

1. The profile in `--profile`. With this option, bricktop does not look at the other sources.
2. `DATABRICKS_HOST`, with `DATABRICKS_TOKEN` if it is set.
3. The workspace in `config.toml`, which the setup dialog saves.
4. The profile `DEFAULT`.

The profiles are in `~/.databrickscfg`. To use a different file, set
`--databricks-cfg` or `DATABRICKS_CONFIG_FILE`. The profile must have a `host`.

The token is optional. Without a token, the Databricks SDK uses the sign-in
method of the profile or the environment. One method is a login from
`databricks auth login`, which needs the [Databricks CLI](#databricks-cli). If a
profile has `auth_type = external-browser`, use `databricks auth login` instead.

If the credentials do not come from the environment, bricktop ignores all
`DATABRICKS_*` variables except `DATABRICKS_CONFIG_FILE` and
`DATABRICKS_CLI_PATH`. Thus, it never uses a token from your shell with a profile.

## Files

| Path | Purpose |
|---|---|
| `~/.config/bricktop/config.toml` | The [settings](#settings). It also has the workspace URL and the token if you entered them in the setup dialog. bricktop saves it with mode 600. |
| `~/.local/state/bricktop/bricktop.log` | The log. bricktop starts a new file at 2 MB and keeps 3 old files, all with mode 600. |
| `~/.databrickscfg` | The profiles of the Databricks CLI. bricktop reads this file and never writes to it. |

If `XDG_CONFIG_HOME` or `XDG_STATE_HOME` is set, bricktop uses it for the first
two paths. Only you can read the directories of bricktop (mode 700).

## Troubleshooting

1. If you start bricktop with `--profile`, `--config`, `--databricks-cfg` or `--transport`, run `bricktop doctor` with the same options. If not, run `bricktop doctor` alone.
2. Read the output. It shows the paths, the source of the credentials and the result of a connection test.
3. Read the errors and their tracebacks in `~/.local/state/bricktop/bricktop.log`.

bricktop uses the Databricks SDK for Python. It switches to the `databricks` CLI
in these two cases:

- The SDK gets no response from the workspace (a connection, TLS or timeout error).
- The workspace refuses to identify you, for example because an IP access list rejects the SDK.

A short message on the screen tells you about the switch. A permission error on
one resource does not cause a switch. A sign-in without a token that fails at
start does not cause a switch.

To use only one of the two, add `--transport sdk` or `--transport cli`. For the
switch and for `--transport cli`, the [Databricks CLI](#databricks-cli) must be
on `PATH`. Use version 1.33 or newer.

## CLI reference

```
# Commands
bricktop                                # starts bricktop
bricktop configure                      # opens the setup dialog, saves and exits
bricktop doctor                         # prints the paths and tests the connection
bricktop doctor --profile staging       # such options also work after the command
bricktop status                         # prints one line for a status bar and exits
bricktop status --json                  # prints the same summary as JSON
bricktop status --scope tagged          # counts this scope, not the saved scope

# Options
bricktop --demo                         # sample data, no workspace or credentials
bricktop --profile staging              # uses this profile of the databricks cfg
bricktop --config /path/to/cfg.toml     # different config.toml
bricktop --databricks-cfg /path/to/cfg  # different ~/.databrickscfg
bricktop --transport sdk                # uses only the Databricks SDK for Python
bricktop --transport cli                # uses only the databricks CLI
bricktop --reset-config                 # deletes config.toml before the start
bricktop --debug                        # writes more to the log
bricktop --version                      # prints the version and exits
bricktop --help                         # lists the options; also after a command
```

## Development

```sh
git clone https://github.com/rattle99/bricktop.git
cd bricktop
uv sync --dev
uv run pytest
uv run bricktop
```

To record the animation at the top again, run `vhs assets/demo.tape` (needs vhs).

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
