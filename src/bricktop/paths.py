"""XDG-compliant path resolution for bricktop.

Hand-rolled rather than depending on `platformdirs` because platformdirs
defaults to ``~/Library/Application Support`` on macOS unless XDG env vars
are set. We want identical semantics on macOS and Linux: respect the XDG
env vars when set (and absolute), else fall back to the documented Linux
defaults regardless of platform.
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

log = logging.getLogger(__name__)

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


def make_private(path: Path) -> None:
    """Remove the group and other permission bits of `path`, if it exists.

    A path that cannot be changed is only logged: bricktop works without it.
    """
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            os.chmod(path, mode & ~0o077)
    except FileNotFoundError:
        pass
    except OSError as exc:
        log.warning("cannot make %s private: %s", path, exc)


def ensure_dir(path: Path) -> None:
    """Create `path`, private to its owner, if it is not there yet.

    One that is there keeps its mode, which is for make_private to change: the
    log needs its directory before it can say that such a change failed.
    """
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def ensure_dirs() -> None:
    """Create bricktop's own directories, private to their owner."""
    for d in (CONFIG_DIR, CACHE_DIR, STATE_DIR):
        ensure_dir(d)
        make_private(d)
