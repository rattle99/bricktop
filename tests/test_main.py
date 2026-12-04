"""Tests for the command-line entry point, without starting the app."""

from __future__ import annotations

import bricktop.__main__ as main_mod


def test_main_passes_config_path_to_run(monkeypatch, tmp_path):
    calls: list[dict] = []
    monkeypatch.setattr(main_mod, "run", lambda config, **kwargs: calls.append(kwargs))
    # The real one swaps the root logger's handlers, which would outlive the test.
    monkeypatch.setattr(main_mod.logging_setup, "configure", lambda debug=False: None)
    monkeypatch.setenv("DATABRICKS_HOST", "https://dbc.example")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token-from-env")
    path = tmp_path / "alt" / "config.toml"

    assert main_mod.main(["--config", str(path)]) == 0

    assert len(calls) == 1
    assert calls[0]["config_path"] == path
