"""Tests for config persistence and credential resolution."""

from __future__ import annotations

import os
import stat

from bricktop import config as cfg


def test_round_trip(tmp_path):
    p = tmp_path / "config.toml"
    original = cfg.Config(
        workspace=cfg.WorkspaceCfg(
            host="https://dbc-x.cloud.databricks.com", token="dapi-secret"
        ),
        ui=cfg.UiCfg(refresh_seconds=7, prod_host_patterns=["prod"]),
    )
    cfg.save(original, p)
    loaded = cfg.load(p)
    assert loaded is not None
    assert loaded.workspace.host == original.workspace.host
    assert loaded.workspace.token == original.workspace.token
    assert loaded.ui.refresh_seconds == 7
    assert loaded.ui.prod_host_patterns == ["prod"]


def test_save_writes_mode_0600(tmp_path):
    p = tmp_path / "config.toml"
    cfg.save(cfg.Config(workspace=cfg.WorkspaceCfg(host="h", token="t")), p)
    mode = stat.S_IMODE(p.stat().st_mode)
    assert mode == 0o600, f"expected 0600, got {oct(mode)}"


def test_load_returns_none_when_missing(tmp_path):
    assert cfg.load(tmp_path / "nope.toml") is None


def test_reset_removes_file(tmp_path):
    p = tmp_path / "config.toml"
    cfg.save(cfg.Config(workspace=cfg.WorkspaceCfg(host="h", token="t")), p)
    assert p.exists()
    cfg.reset(p)
    assert not p.exists()


def test_refresh_seconds_clamped_on_load(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(
        '[workspace]\nhost = "h"\ntoken = "t"\n\n[ui]\nrefresh_seconds = 9999\n'
        "prod_host_patterns = []\n"
    )
    loaded = cfg.load(p)
    assert loaded is not None
    assert loaded.ui.refresh_seconds == cfg.MAX_REFRESH_SECONDS


def test_env_credentials(monkeypatch):
    monkeypatch.setenv("DATABRICKS_HOST", "https://h.example")
    monkeypatch.setenv("DATABRICKS_TOKEN", "dapi-xyz")
    ws = cfg.env_credentials()
    assert ws is not None
    assert ws.host == "https://h.example"
    assert ws.token == "dapi-xyz"


def test_env_credentials_partial(monkeypatch):
    monkeypatch.setenv("DATABRICKS_HOST", "https://h.example")
    monkeypatch.delenv("DATABRICKS_TOKEN", raising=False)
    assert cfg.env_credentials() is None


def test_databrickscfg_parsing(tmp_path):
    p = tmp_path / ".databrickscfg"
    p.write_text(
        "[DEFAULT]\n"
        "host = https://dbc-x.cloud.databricks.com\n"
        "token = dapi-abc\n"
        "\n"
        "[staging]\n"
        "host = https://stg.example\n"
        "token = dapi-stg\n"
    )
    default = cfg.databrickscfg_credentials(p, profile="DEFAULT")
    assert default is not None
    assert default.host == "https://dbc-x.cloud.databricks.com"
    assert default.token == "dapi-abc"

    staging = cfg.databrickscfg_credentials(p, profile="staging")
    assert staging is not None
    assert staging.host == "https://stg.example"
    assert staging.token == "dapi-stg"

    missing = cfg.databrickscfg_credentials(p, profile="prod")
    assert missing is None


def test_resolve_precedence_env_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABRICKS_HOST", "https://env.host")
    monkeypatch.setenv("DATABRICKS_TOKEN", "env-token")
    p = tmp_path / "config.toml"
    cfg.save(
        cfg.Config(workspace=cfg.WorkspaceCfg(host="toml.host", token="toml-token")), p
    )
    resolved, source = cfg.resolve(cli_config=p)
    assert resolved is not None
    assert resolved.workspace.host == "https://env.host"
    assert "env" in source


def test_resolve_falls_back_to_databrickscfg(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABRICKS_HOST", raising=False)
    monkeypatch.delenv("DATABRICKS_TOKEN", raising=False)
    dbx = tmp_path / ".databrickscfg"
    dbx.write_text("[DEFAULT]\nhost = https://dbx.host\ntoken = dapi-dbx\n")
    resolved, source = cfg.resolve(
        cli_config=tmp_path / "nope.toml", cli_databricks_cfg=dbx
    )
    assert resolved is not None
    assert resolved.workspace.host == "https://dbx.host"
    assert ".databrickscfg" in source or str(dbx) in source


def test_resolve_returns_none_when_nothing_available(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABRICKS_HOST", raising=False)
    monkeypatch.delenv("DATABRICKS_TOKEN", raising=False)
    resolved, _ = cfg.resolve(
        cli_config=tmp_path / "nope.toml",
        cli_databricks_cfg=tmp_path / "nope.cfg",
    )
    assert resolved is None


def test_umask_restored(tmp_path):
    p = tmp_path / "config.toml"
    prev = os.umask(0o022)
    try:
        cfg.save(cfg.Config(workspace=cfg.WorkspaceCfg(host="h", token="t")), p)
    finally:
        restored = os.umask(prev)
    assert restored == 0o022
