"""Config persistence (TOML, chmod 600) and credential resolution.

Resolution order on read:
    1. DATABRICKS_HOST env var, with DATABRICKS_TOKEN when it is set
    2. bricktop's own config.toml (path from --config or default)
    3. the DEFAULT profile of the databricks cfg file (path from
       --databricks-cfg, else DATABRICKS_CONFIG_FILE, else ~/.databrickscfg)
    4. None: caller should open the first-run modal

The first source that names a host wins. A token is optional and is only ever
taken from that same source; without one the Databricks SDK signs in the way
the profile or the environment is set up.

An explicit --profile replaces that order: credentials come from that profile
of the databricks cfg file and from nowhere else.

UI preferences always come from bricktop's own config.toml, whichever source
supplies the credentials.
"""

from __future__ import annotations

import configparser
import logging
import math
import os
import re
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import date, time
from pathlib import Path
from typing import Any

from bricktop import paths
from bricktop.scope import SCOPES

log = logging.getLogger(__name__)

DEFAULT_REFRESH_SECONDS = 10
MIN_REFRESH_SECONDS = 2
MAX_REFRESH_SECONDS = 60

DEFAULT_RUN_WINDOW_HOURS = 72
MIN_RUN_WINDOW_HOURS = 1
MAX_RUN_WINDOW_HOURS = 168

DEFAULT_THEME = "textual-dark"


@dataclass
class WorkspaceCfg:
    host: str = ""
    token: str = ""


@dataclass
class UiCfg:
    refresh_seconds: int = DEFAULT_REFRESH_SECONDS
    prod_host_patterns: list[str] = field(default_factory=list)
    scope: str = "mine"
    # What the tagged scope goes by: a name prefix, a creator, or both.
    tag_prefix: str = ""
    tag_user: str = ""
    # How far back the Runs tab looks for runs that started.
    run_window_hours: int = DEFAULT_RUN_WINDOW_HOURS
    # A command of the user's own that is handed each notice; empty for none.
    notify_command: str = ""
    # Whether a run far longer than its job usually takes is flagged.
    flag_long_runs: bool = True
    # The theme the app starts in; the app falls back for one it does not have.
    theme: str = DEFAULT_THEME

    @property
    def run_window_ms(self) -> int:
        """run_window_hours in milliseconds."""
        return self.run_window_hours * 60 * 60 * 1000


@dataclass
class Config:
    workspace: WorkspaceCfg = field(default_factory=WorkspaceCfg)
    ui: UiCfg = field(default_factory=UiCfg)

    @property
    def is_complete(self) -> bool:
        return bool(self.workspace.host)


_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\t": "\\t", "\r": "\\r"}


def _toml_str(value: str) -> str:
    out: list[str] = []
    for ch in value:
        if ch in _ESCAPES:
            out.append(_ESCAPES[ch])
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04X}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _toml_key(key: str) -> str:
    return key if _BARE_KEY.fullmatch(key) else _toml_str(key)


def _toml_value(value: Any) -> str:
    if isinstance(value, str):
        return _toml_str(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        # Only reached for a table inside an array, which has to be inline.
        items = (f"{_toml_key(k)} = {_toml_value(v)}" for k, v in value.items())
        return "{" + ", ".join(items) + "}"
    raise TypeError(f"cannot write {type(value).__name__} as TOML")


def _toml_dumps(data: dict) -> str:
    """Serialise a dict to TOML that tomllib loads back equal.

    Plain values of a table are written before its sub-tables, since a key
    after a sub-table header would belong to that sub-table.
    """
    blocks: list[str] = []

    def emit(table: dict, header: tuple[str, ...]) -> None:
        subtables = {k: v for k, v in table.items() if isinstance(v, dict)}
        lines = [
            f"{_toml_key(k)} = {_toml_value(v)}"
            for k, v in table.items()
            if k not in subtables
        ]
        # A table that only holds sub-tables is implied by their headers.
        if header and (lines or not subtables):
            lines.insert(0, "[" + ".".join(_toml_key(k) for k in header) + "]")
        if lines:
            blocks.append("\n".join(lines))
        for k, v in subtables.items():
            emit(v, (*header, k))

    emit(data, ())
    return "\n\n".join(blocks) + "\n" if blocks else ""


def _is_number(value: Any) -> bool:
    """True for a value a numeric setting can be clamped from."""
    # A TOML boolean is an int to Python, and nan is a float. Only a float is
    # tested for nan: isnan() overflows on an int too large for a float.
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    return number and not (isinstance(value, float) and math.isnan(value))


def _run_window_hours(value: Any) -> int:
    """value clamped to the allowed hours; the default when it is not a number."""
    if not _is_number(value):
        return DEFAULT_RUN_WINDOW_HOURS
    return int(max(MIN_RUN_WINDOW_HOURS, min(MAX_RUN_WINDOW_HOURS, value)))


def _host_patterns(value: Any) -> list[str]:
    """A string is one pattern; of a list only the strings count.

    An empty string is left out: as a substring it would match every host.
    """
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [p for p in value if isinstance(p, str) and p]
    return []


def _table(value: Any) -> dict:
    """value when it is a table; an empty one for a plain value in its place."""
    return value if isinstance(value, dict) else {}


def load(path: Path | None = None) -> Config | None:
    """Load bricktop's own config from TOML. Returns None if missing."""
    p = path or paths.CONFIG_FILE
    if not p.exists():
        return None
    with p.open("rb") as f:
        data = tomllib.load(f)
    ws = _table(data.get("workspace"))
    ui = _table(data.get("ui"))
    refresh = ui.get("refresh_seconds")
    if _is_number(refresh):
        refresh = int(max(MIN_REFRESH_SECONDS, min(MAX_REFRESH_SECONDS, refresh)))
    else:
        refresh = DEFAULT_REFRESH_SECONDS
    tag_prefix = str(ui.get("tag_prefix", ""))
    tag_user = str(ui.get("tag_user", ""))
    scope = ui.get("scope", "mine")
    if scope not in SCOPES or (scope == "tagged" and not (tag_prefix or tag_user)):
        scope = "mine"
    notify_command = ui.get("notify_command")
    flag_long_runs = ui.get("flag_long_runs")
    theme = ui.get("theme")
    return Config(
        workspace=WorkspaceCfg(
            host=str(ws.get("host", "")),
            token=str(ws.get("token", "")),
        ),
        ui=UiCfg(
            refresh_seconds=refresh,
            prod_host_patterns=_host_patterns(ui.get("prod_host_patterns")),
            scope=scope,
            tag_prefix=tag_prefix,
            tag_user=tag_user,
            run_window_hours=_run_window_hours(ui.get("run_window_hours")),
            notify_command=notify_command if isinstance(notify_command, str) else "",
            flag_long_runs=flag_long_runs if isinstance(flag_long_runs, bool) else True,
            theme=theme if isinstance(theme, str) else DEFAULT_THEME,
        ),
    )


def _read_raw(p: Path) -> dict | None:
    """Parse the file as a plain dict, unknown sections included. None if missing."""
    if not p.exists():
        return None
    with p.open("rb") as f:
        return tomllib.load(f)


def _write(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    prev_umask = os.umask(0o077)
    try:
        text = _toml_dumps(data)
        p.write_text(text, encoding="utf-8")
        os.chmod(p, 0o600)
    finally:
        os.umask(prev_umask)


def save(cfg: Config, path: Path | None = None) -> Path:
    """Write [workspace] and [ui] with mode 0600. Returns the path written.

    Only for credentials the user entered in the setup dialog. Any other
    section already in the file is kept.
    """
    p = path or paths.CONFIG_FILE
    data = _read_raw(p) or {}
    data["workspace"] = asdict(cfg.workspace)
    data["ui"] = asdict(cfg.ui)
    _write(p, data)
    return p


def save_ui(ui: UiCfg, path: Path | None = None) -> None:
    """Merge UI preferences into the file, leaving everything else as loaded.

    Takes no credentials on purpose: the session's may have been resolved from
    the environment or ~/.databrickscfg and must not be copied here.
    """
    p = path or paths.CONFIG_FILE
    try:
        existing = _read_raw(p)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        log.warning("not saving ui preferences, %s is not valid TOML: %s", p, exc)
        return
    if existing is None and ui == UiCfg():
        return
    data = dict(existing or {})
    stored_ui = data.get("ui")
    stored = stored_ui if isinstance(stored_ui, dict) else {}
    defaults = asdict(UiCfg())
    # A key the file lacks reads as its default, so it is only added once it
    # differs: a file an older version wrote stays as it is.
    values = {k: v for k, v in asdict(ui).items() if k in stored or v != defaults[k]}
    if values or "ui" in data:
        data["ui"] = {**stored, **values}
    if data == existing:
        return
    _write(p, data)


def reset(path: Path | None = None) -> None:
    p = path or paths.CONFIG_FILE
    if p.exists():
        p.unlink()


def env_credentials() -> WorkspaceCfg | None:
    host = os.environ.get("DATABRICKS_HOST")
    if not host:
        return None
    return WorkspaceCfg(host=host, token=os.environ.get("DATABRICKS_TOKEN") or "")


def databricks_cfg_path(cli_arg: Path | None) -> Path | None:
    """The databricks cfg file to read, as the SDK and the CLI would pick it.

    The --databricks-cfg value, else the file DATABRICKS_CONFIG_FILE names.
    None means the default, ~/.databrickscfg.
    """
    if cli_arg is not None:
        return cli_arg
    named = os.environ.get("DATABRICKS_CONFIG_FILE")
    return Path(named).expanduser() if named else None


# A section name no cfg file uses. The SDK reads a profile without the keys of
# [DEFAULT]; configparser would merge them into every profile.
_NO_DEFAULT_SECTION = "bricktop:no-default-section"


def _read_profile(path: Path | None, profile: str) -> tuple[WorkspaceCfg | None, str]:
    """Read the host of one profile, and its token if it has one.

    Returns (None, reason) if unusable.
    """
    p = path or Path.home() / ".databrickscfg"
    if not p.exists():
        return None, "file not found"
    parser = configparser.ConfigParser(default_section=_NO_DEFAULT_SECTION)
    try:
        parser.read(p)
    # A file in another encoding fails to decode before configparser parses it.
    except (configparser.Error, UnicodeDecodeError):
        return None, "file could not be parsed"
    if not parser.has_section(profile):
        return None, "no such profile"
    section = parser[profile]
    host = section.get("host", "").strip()
    if not host:
        return None, "profile has no host"
    return WorkspaceCfg(host=host, token=section.get("token", "").strip()), ""


def databrickscfg_credentials(
    path: Path | None = None, profile: str = "DEFAULT"
) -> WorkspaceCfg | None:
    """Read host/token from ~/.databrickscfg-style INI for an early header hint.

    Note: the SDK itself can also read this file directly; we duplicate it here
    only so the bricktop header can display the resolved host before the SDK
    actually fires a request. If the file exists but lacks a host for the
    requested profile, returns None. The token is "" when the profile has none.
    """
    return _read_profile(path, profile)[0]


@dataclass(frozen=True)
class Resolved:
    """What resolve() found.

    source is a label suitable for the doctor command and startup logs.
    profile is the profile of the databricks cfg file the credentials came
    from; None for the environment and config.toml.
    """

    config: Config | None
    source: str
    profile: str | None = None
    from_env: bool = False


def resolve(
    cli_config: Path | None = None,
    cli_databricks_cfg: Path | None = None,
    profile: str | None = None,
) -> Resolved:
    """Resolve credentials from env, then bricktop's TOML, then the databricks cfg.

    The first source that names a host wins, with the token of that same
    source if it holds one. With a profile, only that profile of the
    databricks cfg file is consulted; if it cannot be used the label says
    which profile, which file and why.

    The ui settings come from bricktop's TOML when it exists, whichever
    source wins.
    """
    cfg = load(cli_config)
    ui = cfg.ui if cfg else UiCfg()
    dbx_path = databricks_cfg_path(cli_databricks_cfg)
    dbx_file = "~/.databrickscfg" if dbx_path is None else str(dbx_path)

    if profile is not None:
        dbx, reason = _read_profile(dbx_path, profile)
        if dbx is None:
            return Resolved(
                None, f"cannot use profile {profile!r} from {dbx_file}: {reason}"
            )
        return Resolved(
            Config(workspace=dbx, ui=ui), f"{dbx_file} [{profile}]", profile=profile
        )

    env = env_credentials()
    if env:
        used = "DATABRICKS_HOST/DATABRICKS_TOKEN" if env.token else "DATABRICKS_HOST"
        return Resolved(Config(workspace=env, ui=ui), f"env ({used})", from_env=True)

    if cfg and cfg.is_complete:
        label = "config.toml" if cli_config is None else f"config.toml ({cli_config})"
        return Resolved(cfg, label)

    dbx = databrickscfg_credentials(dbx_path)
    if dbx:
        return Resolved(
            Config(workspace=dbx, ui=ui), f"{dbx_file} [DEFAULT]", profile="DEFAULT"
        )

    return Resolved(None, "none, first-run setup required")
