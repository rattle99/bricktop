"""Shared fixtures: keep every test away from the real environment and files."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator

import pytest

# No test is about an animation, and without them the suite takes about 74 s
# instead of 84 s. Textual reads this once, when it is first imported, so it
# is set before bricktop or the helpers are imported.
os.environ.setdefault("TEXTUAL_ANIMATIONS", "none")

from bricktop import paths  # noqa: E402
from tests.helpers import FIXED_MS  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch, tmp_path):
    """Drop DATABRICKS_* variables and point bricktop's paths under tmp_path."""
    for name in list(os.environ):
        if name.startswith("DATABRICKS_"):
            monkeypatch.delenv(name)
    config_dir = tmp_path / "xdg-config" / "bricktop"
    state_dir = tmp_path / "xdg-state" / "bricktop"
    monkeypatch.setattr(paths, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(paths, "CACHE_DIR", tmp_path / "xdg-cache" / "bricktop")
    monkeypatch.setattr(paths, "STATE_DIR", state_dir)
    monkeypatch.setattr(paths, "CONFIG_FILE", config_dir / "config.toml")
    monkeypatch.setattr(paths, "LOG_FILE", state_dir / "bricktop.log")


@pytest.fixture
def clock_stands_still(monkeypatch):
    """Hold time.time() at FIXED_MS, so an age or a duration comes out exact."""
    monkeypatch.setattr(time, "time", lambda: FIXED_MS / 1000)


@pytest.fixture
def set_zone() -> Iterator[Callable[[str], None]]:
    """Return a function that sets the local time zone until the test ends.

    It takes a POSIX zone such as "UTC0" or "AHEAD-10" (ten hours ahead of
    UTC); those need no time zone database.
    """
    with pytest.MonkeyPatch.context() as patch:

        def use(zone: str) -> None:
            patch.setenv("TZ", zone)
            time.tzset()

        yield use
    time.tzset()
