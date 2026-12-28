"""Tests for the XDG path resolver: identical behaviour on macOS and Linux."""

from __future__ import annotations

import importlib
import stat
from pathlib import Path

from bricktop import paths


def _reload(monkeypatch, **env):
    for k in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return importlib.reload(paths)


def test_xdg_env_overrides_take_precedence_and_ensure_dirs_makes_them_private(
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
    paths.STATE_DIR.mkdir(parents=True)
    for existing in (state, paths.STATE_DIR):
        existing.chmod(0o755)
    paths.ensure_dirs()
    for own in (paths.CONFIG_DIR, paths.CACHE_DIR, paths.STATE_DIR):
        assert stat.S_IMODE(own.stat().st_mode) == 0o700
    # The base directory is not bricktop's to change.
    assert stat.S_IMODE(state.stat().st_mode) == 0o755


def test_a_path_that_cannot_be_made_private_is_one_warning(
    monkeypatch, tmp_path, caplog
):
    def refuse(path, mode):
        raise PermissionError("not the owner")

    tmp_path.chmod(0o755)
    monkeypatch.setattr(paths.os, "chmod", refuse)
    paths.make_private(tmp_path)
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert str(tmp_path) in caplog.text and "not the owner" in caplog.text


def test_defaults_when_xdg_is_unset_or_not_absolute(monkeypatch):
    paths = _reload(monkeypatch, XDG_CONFIG_HOME="relative/path")
    home = Path.home()
    # Same defaults on macOS and Linux. That's the whole point of hand-rolling this.
    assert paths.CONFIG_DIR == home / ".config" / "bricktop"
    assert paths.CACHE_DIR == home / ".cache" / "bricktop"
    assert paths.STATE_DIR == home / ".local" / "state" / "bricktop"
