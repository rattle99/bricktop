"""Tests for config persistence and credential resolution."""

from __future__ import annotations

import datetime
import os
import stat
import tomllib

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


def test_toml_writer_round_trips_through_tomllib():
    data = {
        "ratio": 0.25,
        "strings": {
            "quote": 'a "quoted" word',
            "backslash": "back\\slash \\n stays literal",
            "newline": "line one\nline two",
            "tab": "left\tright",
        },
        "outer": {
            "count": 3,
            "inner": {"enabled": True, "names": ["a", "b c", 'd"e']},
        },
    }
    assert tomllib.loads(cfg._toml_dumps(data)) == data


def test_toml_writer_keys_dates_and_control_characters():
    data = {
        "bare-key_1": 1,
        "needs quoting": 2,
        "control": "bell\x07 return\r delete\x7f",
        "when": datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc),
        "local": datetime.datetime(2026, 1, 2, 3, 4, 5, 250000),
        "day": datetime.date(2026, 1, 2),
        "clock": datetime.time(3, 4, 5),
        "mixed": [1, 2.5, False, "x"],
        "rows": [{"name": "a"}, {"name": "b", "tags": ["x"]}],
        "table": {"dotted.name": {"x": 1}, "after": "scalar", "empty": {}},
    }
    text = cfg._toml_dumps(data)
    assert tomllib.loads(text) == data
    assert "bare-key_1 = 1" in text
    assert '"needs quoting" = 2' in text
    assert "\\u0007" in text and "\\r" in text and "\\u007F" in text
    # TOML reads a key after a sub-table header as part of that sub-table.
    assert text.index('after = "scalar"') < text.index('[table."dotted.name"]')


def test_save_keeps_unknown_sections(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(
        '[workspace]\nhost = "https://dbc-a.example"\ntoken = "token-a"\n\n'
        '[plugins]\nenabled = true\n\n[plugins.colors]\naccent = "red"\n',
        encoding="utf-8",
    )
    cfg.save(
        cfg.Config(
            workspace=cfg.WorkspaceCfg(host="https://dbc-b.example", token="token-b"),
            ui=cfg.UiCfg(refresh_seconds=7),
        ),
        p,
    )
    assert tomllib.loads(p.read_text(encoding="utf-8")) == {
        "workspace": {"host": "https://dbc-b.example", "token": "token-b"},
        "ui": {"refresh_seconds": 7, "prod_host_patterns": []},
        "plugins": {"enabled": True, "colors": {"accent": "red"}},
    }


def test_save_ui_creates_ui_only_file_with_mode_0600(tmp_path):
    p = tmp_path / "nested" / "config.toml"
    cfg.save_ui(cfg.UiCfg(refresh_seconds=5), p)
    assert tomllib.loads(p.read_text(encoding="utf-8")) == {
        "ui": {"refresh_seconds": 5, "prod_host_patterns": []}
    }
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_resolve_env_credentials_keep_ui_from_config(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABRICKS_HOST", "https://dbc.example")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token-from-env")
    p = tmp_path / "config.toml"
    p.write_text(
        '[ui]\nrefresh_seconds = 7\nprod_host_patterns = ["prod"]\n', encoding="utf-8"
    )
    resolved, source = cfg.resolve(cli_config=p)
    assert resolved is not None
    assert "env" in source
    assert resolved.workspace.host == "https://dbc.example"
    assert resolved.ui == cfg.UiCfg(refresh_seconds=7, prod_host_patterns=["prod"])

    without_file, _ = cfg.resolve(cli_config=tmp_path / "nope.toml")
    assert without_file is not None
    assert without_file.ui == cfg.UiCfg()
