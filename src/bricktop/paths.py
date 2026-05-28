"""XDG-compliant path resolution for bricktop.

Hand-rolled rather than depending on `platformdirs` because platformdirs
defaults to ``~/Library/Application Support`` on macOS unless XDG env vars
are set. We want identical semantics on macOS and Linux: respect the XDG
env vars when set (and absolute), else fall back to the documented Linux
defaults regardless of platform.
"""

from __future__ import annotations

import os
from pathlib import Path

APP = "bricktop"


def _xdg(env: str, default: Path) -> Path:
    value = os.environ.get(env)
    if value and os.path.isabs(value):
        return Path(value)
    return default


_HOME = Path.home()

CONFIG_DIR: Path = _xdg("XDG_CONFIG_HOME", _HOME / ".config") / APP
CACHE_DIR: Path = _xdg("XDG_CACHE_HOME", _HOME / ".cache") / APP
STATE_DIR: Path = _xdg("XDG_STATE_HOME", _HOME / ".local" / "state") / APP

CONFIG_FILE: Path = CONFIG_DIR / "config.toml"
LOG_FILE: Path = STATE_DIR / "bricktop.log"


def ensure_dirs() -> None:
    for d in (CONFIG_DIR, CACHE_DIR, STATE_DIR):
        d.mkdir(parents=True, exist_ok=True)
