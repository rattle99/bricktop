"""Tests for config persistence and credential resolution."""

from __future__ import annotations

import datetime
import os
import stat
import tomllib

import pytest

from bricktop import config as cfg


def test_round_trip(tmp_path):
    p = tmp_path / "config.toml"
    original = cfg.Config(
        workspace=cfg.WorkspaceCfg(
            host="https://dbc-x.cloud.databricks.com", token="dapi-secret"
        ),
        ui=cfg.UiCfg(
            refresh_seconds=7,
            prod_host_patterns=["prod"],
            scope="tagged",
            tag_prefix="ci-",
            tag_user="bot@example.com",
        ),
    )
    cfg.save(original, p)
    loaded = cfg.load(p)
    assert loaded is not None
    assert loaded.workspace.host == original.workspace.host
    assert loaded.workspace.token == original.workspace.token
    assert loaded.ui == original.ui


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


@pytest.mark.parametrize(
    "ui",
    ['scope = "team"', 'scope = "tagged"'],
    ids=["unknown", "tagged without a tag setting"],
)
def test_scope_that_cannot_be_used_loads_as_mine(tmp_path, ui):
    p = tmp_path / "config.toml"
    p.write_text(f"[ui]\n{ui}\n", encoding="utf-8")
    loaded = cfg.load(p)
    assert loaded is not None
    assert loaded.ui.scope == "mine"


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
        "ui": {
            "refresh_seconds": 7,
            "prod_host_patterns": [],
            "scope": "mine",
            "tag_prefix": "",
            "tag_user": "",
        },
        "plugins": {"enabled": True, "colors": {"accent": "red"}},
    }


def test_save_ui_creates_ui_only_file_with_mode_0600(tmp_path):
    p = tmp_path / "nested" / "config.toml"
    cfg.save_ui(cfg.UiCfg(refresh_seconds=5), p)
    # The other keys hold their defaults, and a missing key reads as that.
    assert tomllib.loads(p.read_text(encoding="utf-8")) == {
        "ui": {"refresh_seconds": 5}
    }
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_save_ui_leaves_a_file_without_the_newer_keys_alone(tmp_path):
    p = tmp_path / "config.toml"
    original = "[ui]\nprod_host_patterns = []\nrefresh_seconds = 10\n"
    p.write_text(original, encoding="utf-8")

    cfg.save_ui(cfg.UiCfg(), p)

    assert p.read_text(encoding="utf-8") == original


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


DATABRICKS_CFG = (
    "[DEFAULT]\nhost = https://dbc-default.example\ntoken = token-default\n\n"
    "[staging]\nhost = https://dbc-staging.example\ntoken = token-staging\n\n"
    "[hostonly]\nhost = https://dbc-hostonly.example\n\n"
    "[empty]\ncluster_id = 0512-abc\n"
)


def _every_other_source(monkeypatch, tmp_path):
    """Env vars and a complete config.toml, both of which a profile must beat."""
    monkeypatch.setenv("DATABRICKS_HOST", "https://dbc-env.example")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token-env")
    toml = tmp_path / "config.toml"
    toml.write_text(
        '[workspace]\nhost = "https://dbc-toml.example"\ntoken = "token-toml"\n\n'
        '[ui]\nrefresh_seconds = 7\nprod_host_patterns = ["prod"]\n',
        encoding="utf-8",
    )
    dbx = tmp_path / "databrickscfg"
    dbx.write_text(DATABRICKS_CFG, encoding="utf-8")
    return toml, dbx


def test_resolve_profile_wins_over_env_and_config(monkeypatch, tmp_path):
    toml, dbx = _every_other_source(monkeypatch, tmp_path)
    resolved, source = cfg.resolve(
        cli_config=toml, cli_databricks_cfg=dbx, profile="staging"
    )
    assert resolved is not None
    assert resolved.workspace == cfg.WorkspaceCfg(
        host="https://dbc-staging.example", token="token-staging"
    )
    assert source == f"{dbx} [staging]"
    assert resolved.ui == cfg.UiCfg(refresh_seconds=7, prod_host_patterns=["prod"])


def test_resolve_explicit_default_profile_wins_over_env(monkeypatch, tmp_path):
    toml, dbx = _every_other_source(monkeypatch, tmp_path)
    resolved, source = cfg.resolve(
        cli_config=toml, cli_databricks_cfg=dbx, profile="DEFAULT"
    )
    assert resolved is not None
    assert resolved.workspace.host == "https://dbc-default.example"
    assert source == f"{dbx} [DEFAULT]"


@pytest.mark.parametrize(
    ("profile", "reason"),
    [
        ("nope", "no such profile"),
        # configparser would lend it the token of [DEFAULT]; the SDK does not.
        ("hostonly", "profile has no token"),
        ("empty", "profile has no host or token"),
    ],
)
def test_resolve_unusable_profile_explains_and_falls_back_to_nothing(
    monkeypatch, tmp_path, profile, reason
):
    toml, dbx = _every_other_source(monkeypatch, tmp_path)
    resolved, source = cfg.resolve(
        cli_config=toml, cli_databricks_cfg=dbx, profile=profile
    )
    assert resolved is None
    assert source == f"cannot use profile {profile!r} from {dbx}: {reason}"


def test_resolve_profile_with_missing_cfg_file_or_default_section(
    monkeypatch, tmp_path
):
    toml, dbx = _every_other_source(monkeypatch, tmp_path)
    missing = tmp_path / "nope.cfg"
    resolved, source = cfg.resolve(
        cli_config=toml, cli_databricks_cfg=missing, profile="staging"
    )
    assert resolved is None
    assert source == f"cannot use profile 'staging' from {missing}: file not found"

    dbx.write_text("[staging]\nhost = https://dbc-staging.example\n")
    resolved, source = cfg.resolve(
        cli_config=toml, cli_databricks_cfg=dbx, profile="DEFAULT"
    )
    assert resolved is None
    assert source == f"cannot use profile 'DEFAULT' from {dbx}: no such profile"


def test_resolve_databricks_cfg_that_is_not_utf8_is_unusable_not_an_error(tmp_path):
    toml = tmp_path / "config.toml"
    toml.write_text("[ui]\nrefresh_seconds = 7\n", encoding="utf-8")
    dbx = tmp_path / "databrickscfg"
    dbx.write_bytes(
        b"[DEFAULT]\nhost = https://dbc-default.example\ntoken = token-default\n\n"
        b"[staging]\nhost = https://dbc-staging.example\ntoken = token-staging\n"
        b"note = caf\xe9\n"
    )

    resolved, source = cfg.resolve(
        cli_config=toml, cli_databricks_cfg=dbx, profile="staging"
    )
    assert resolved is None
    assert source == (
        f"cannot use profile 'staging' from {dbx}: file could not be parsed"
    )

    resolved, source = cfg.resolve(cli_config=toml, cli_databricks_cfg=dbx)
    assert resolved is None
    assert source == "none, first-run setup required"


def test_resolve_without_profile_keeps_the_usual_order(monkeypatch, tmp_path):
    toml, dbx = _every_other_source(monkeypatch, tmp_path)
    resolved, source = cfg.resolve(cli_config=toml, cli_databricks_cfg=dbx)
    assert resolved is not None
    assert resolved.workspace.host == "https://dbc-env.example"
    assert "env" in source

    monkeypatch.delenv("DATABRICKS_HOST")
    resolved, source = cfg.resolve(cli_config=toml, cli_databricks_cfg=dbx)
    assert resolved is not None
    assert resolved.workspace.host == "https://dbc-toml.example"
    assert source == f"config.toml ({toml})"

    toml.unlink()
    resolved, source = cfg.resolve(cli_config=toml, cli_databricks_cfg=dbx)
    assert resolved is not None
    assert resolved.workspace.host == "https://dbc-default.example"
    assert source == f"{dbx} [DEFAULT]"
