# bricktop

A Textual TUI system monitor for Databricks. Think `btop` or `k9s`, but for your Databricks workspace.

## Features

- **Dashboard** — longest-running clusters, active runs, and a merged activity stream at a glance.
- **Clusters** — every all-purpose cluster with state, uptime, workers, creator, and idle time.
- **Jobs** — your submitted runs with state, duration, and cluster.
- **Activity** — a live, merged feed of cluster events and run state transitions.
- Interactive refresh control — `+` / `-` to tune the polling interval on the fly.
- XDG-compliant config (same on macOS and Linux — `~/.config/bricktop/config.toml`).
- Reads `~/.databrickscfg` transparently if you already use the Databricks CLI.

## Install

```sh
uv sync
uv run bricktop
```

## First run

If you don't already have `~/.databrickscfg`, the first launch opens a config dialog asking for your workspace URL and a Personal Access Token. Both are saved to `~/.config/bricktop/config.toml` with permission `600`.

## Keys

| Key | Action |
|---|---|
| `?` | Help |
| `/` | Filter |
| `:` | Command palette |
| `Enter` | Drill into selected row |
| `Esc` / `-` | Back |
| `[` `]` | Cycle drill-down tabs |
| `Tab` | Next tab |
| `s` | Cycle sort |
| `a` | Toggle terminated/succeeded |
| `f` | Freeze refresh |
| `+` / `-` | Adjust refresh interval (2–60s) |
| `r` | Force refresh |
| `t` | Cycle theme |
| `q` | Quit |

## CLI

```
bricktop                                # launches TUI
bricktop configure                      # opens config modal in a one-shot run
bricktop doctor                         # prints resolved paths and connectivity
bricktop --debug                        # enables debug logging + Textual dev console
bricktop --reset-config                 # deletes config.toml and relaunches
bricktop --config /path/to/cfg.toml     # alternate bricktop config
bricktop --databricks-cfg /path/to/cfg  # alternate ~/.databrickscfg path
bricktop --profile staging              # pick a non-DEFAULT profile
```

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
