"""Tests for the XDG path resolver: identical behaviour on macOS and Linux."""

from __future__ import annotations

import importlib
from pathlib import Path


def _reload(monkeypatch, **env):
    for k in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    import bricktop.paths as paths

    return importlib.reload(paths)


def test_xdg_env_overrides_take_precedence_and_ensure_dirs_creates_them(
    monkeypatch, tmp_path
):
    cfg = tmp_path / "cfg"
    cache = tmp_path / "cache"
    state = tmp_path / "state"
    paths = _reload(
        monkeypatch,
        XDG_CONFIG_HOME=str(cfg),
        XDG_CACHE_HOME=str(cache),
        XDG_STATE_HOME=str(state),
    )
    assert paths.CONFIG_DIR == cfg / "bricktop"
    assert paths.CACHE_DIR == cache / "bricktop"
    assert paths.STATE_DIR == state / "bricktop"
    assert paths.CONFIG_FILE == cfg / "bricktop" / "config.toml"
    paths.ensure_dirs()
    assert paths.CONFIG_DIR.is_dir()
    assert paths.CACHE_DIR.is_dir()
    assert paths.STATE_DIR.is_dir()


def test_defaults_when_xdg_is_unset_or_not_absolute(monkeypatch):
    paths = _reload(monkeypatch, XDG_CONFIG_HOME="relative/path")
    home = Path.home()
    # Same defaults on macOS and Linux. That's the whole point of hand-rolling this.
    assert paths.CONFIG_DIR == home / ".config" / "bricktop"
    assert paths.CACHE_DIR == home / ".cache" / "bricktop"
    assert paths.STATE_DIR == home / ".local" / "state" / "bricktop"
