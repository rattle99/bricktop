"""Shared fixtures: keep every test away from the real environment and files."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator

import pytest

from bricktop import paths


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
