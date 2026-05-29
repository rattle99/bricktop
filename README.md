# bricktop

A Textual TUI system monitor for Databricks. Think `btop` or `k9s`, but for your Databricks workspace.

## Features

- Dashboard with longest-running clusters, active runs, and a merged activity feed.
- Clusters tab: every all-purpose cluster with state, uptime, workers, and idle time.
- Jobs tab: your submitted runs with state, duration, and cluster.
- Activity tab: live merged feed of cluster events and run state transitions.
- Interactive refresh control. Press `+` and `-` to tune the polling interval.
- XDG-compliant config in `~/.config/bricktop/config.toml` on macOS and Linux.
- Reads `~/.databrickscfg` transparently if you already use the Databricks CLI.
- Auto fallback to the `databricks` CLI when the Python SDK cannot reach the workspace (useful when your network policy routes by binary identity).

## Install

```sh
uv sync
uv run bricktop
```

## First run

If you do not already have `~/.databrickscfg`, the first launch opens a config dialog asking for your workspace URL and a Personal Access Token. Both are saved to `~/.config/bricktop/config.toml` with permission `600`.

## Keys

| Key | Action |
|---|---|
| `?` | Help overlay |
| `f` | Freeze / unfreeze polling |
| `+` / `-` | Adjust refresh interval (2 to 60s) |
| `r` | Force refresh now |
| `t` | Cycle theme |
| `1` `2` `3` `4` | Jump to Dashboard, Clusters, Jobs, Activity |
| `q` | Quit |

## CLI

```
bricktop                                # launches TUI
bricktop configure                      # opens config modal in a one-shot run
bricktop doctor                         # prints resolved paths and connectivity
bricktop --debug                        # enables debug logging
bricktop --reset-config                 # deletes config.toml and relaunches
bricktop --config /path/to/cfg.toml     # alternate bricktop config
bricktop --databricks-cfg /path/to/cfg  # alternate ~/.databrickscfg path
bricktop --profile staging              # pick a non-DEFAULT profile
bricktop --transport sdk                # force the Python SDK transport
bricktop --transport cli                # force the databricks CLI transport
```

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
