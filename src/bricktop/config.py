"""Config persistence — TOML file with chmod 600, plus credential resolution.

Resolution order on read:
    1. DATABRICKS_HOST / DATABRICKS_TOKEN env vars
    2. bricktop's own config.toml (path from --config or default)
    3. ~/.databrickscfg (path from --databricks-cfg or default), DEFAULT profile
       unless overridden by --profile (delegated to the Databricks SDK)
    4. None — caller should open the first-run modal
"""

from __future__ import annotations

import configparser
import os
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from bricktop import paths

DEFAULT_REFRESH_SECONDS = 10
MIN_REFRESH_SECONDS = 2
MAX_REFRESH_SECONDS = 60


@dataclass
class WorkspaceCfg:
    host: str = ""
    token: str = ""


@dataclass
class UiCfg:
    refresh_seconds: int = DEFAULT_REFRESH_SECONDS
    prod_host_patterns: list[str] = field(default_factory=list)


@dataclass
class Config:
    workspace: WorkspaceCfg = field(default_factory=WorkspaceCfg)
    ui: UiCfg = field(default_factory=UiCfg)

    @property
    def is_complete(self) -> bool:
        return bool(self.workspace.host and self.workspace.token)


def _toml_dumps(cfg: Config) -> str:
    d = asdict(cfg)
    out: list[str] = []
    for section, body in d.items():
        out.append(f"[{section}]")
        for k, v in body.items():
            if isinstance(v, str):
                out.append(f'{k} = "{v}"')
            elif isinstance(v, bool):
                out.append(f"{k} = {'true' if v else 'false'}")
            elif isinstance(v, int):
                out.append(f"{k} = {v}")
            elif isinstance(v, list):
                inner = ", ".join(f'"{x}"' for x in v)
                out.append(f"{k} = [{inner}]")
            else:
                out.append(f'{k} = "{v}"')
        out.append("")
    return "\n".join(out)


def load(path: Path | None = None) -> Config | None:
    """Load bricktop's own config from TOML. Returns None if missing."""
    p = path or paths.CONFIG_FILE
    if not p.exists():
        return None
    with p.open("rb") as f:
        data = tomllib.load(f)
    ws = data.get("workspace", {}) or {}
    ui = data.get("ui", {}) or {}
    refresh = int(ui.get("refresh_seconds", DEFAULT_REFRESH_SECONDS))
    refresh = max(MIN_REFRESH_SECONDS, min(MAX_REFRESH_SECONDS, refresh))
    return Config(
        workspace=WorkspaceCfg(
            host=str(ws.get("host", "")),
            token=str(ws.get("token", "")),
        ),
        ui=UiCfg(
            refresh_seconds=refresh,
            prod_host_patterns=list(ui.get("prod_host_patterns", []) or []),
        ),
    )


def save(cfg: Config, path: Path | None = None) -> Path:
    """Write config TOML with mode 0600. Returns the path written."""
    p = path or paths.CONFIG_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    prev_umask = os.umask(0o077)
    try:
        text = _toml_dumps(cfg)
        p.write_text(text, encoding="utf-8")
        os.chmod(p, 0o600)
    finally:
        os.umask(prev_umask)
    return p


def reset(path: Path | None = None) -> None:
    p = path or paths.CONFIG_FILE
    if p.exists():
        p.unlink()


def env_credentials() -> WorkspaceCfg | None:
    host = os.environ.get("DATABRICKS_HOST")
    token = os.environ.get("DATABRICKS_TOKEN")
    if host and token:
        return WorkspaceCfg(host=host, token=token)
    return None


def databrickscfg_credentials(
    path: Path | None = None, profile: str = "DEFAULT"
) -> WorkspaceCfg | None:
    """Read host/token from ~/.databrickscfg-style INI for an early header hint.

    Note: the SDK itself can also read this file directly; we duplicate it here
    only so the bricktop header can display the resolved host before the SDK
    actually fires a request. If the file exists but lacks host/token for the
    requested profile, returns None.
    """
    p = path or Path.home() / ".databrickscfg"
    if not p.exists():
        return None
    parser = configparser.ConfigParser()
    try:
        parser.read(p)
    except configparser.Error:
        return None
    if profile not in parser:
        return None
    section = parser[profile]
    host = section.get("host", "").strip()
    token = section.get("token", "").strip()
    if host and token:
        return WorkspaceCfg(host=host, token=token)
    return None


def resolve(
    cli_config: Path | None = None,
    cli_databricks_cfg: Path | None = None,
    profile: str = "DEFAULT",
) -> tuple[Config | None, str]:
    """Resolve credentials from env → bricktop TOML → ~/.databrickscfg.

    Returns (config_or_none, source_label). The source label is suitable for
    showing in the doctor command and in startup logs.
    """
    env = env_credentials()
    if env:
        return (
            Config(
                workspace=env,
                ui=UiCfg(),
            ),
            "env (DATABRICKS_HOST/DATABRICKS_TOKEN)",
        )

    cfg = load(cli_config)
    if cfg and cfg.is_complete:
        label = "config.toml" if cli_config is None else f"config.toml ({cli_config})"
        return cfg, label

    dbx = databrickscfg_credentials(cli_databricks_cfg, profile=profile)
    if dbx:
        label = f"~/.databrickscfg [{profile}]"
        if cli_databricks_cfg is not None:
            label = f"{cli_databricks_cfg} [{profile}]"
        return (
            Config(workspace=dbx, ui=cfg.ui if cfg else UiCfg()),
            label,
        )

    return None, "none — first-run setup required"
