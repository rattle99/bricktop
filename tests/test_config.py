"""Tests for config persistence and credential resolution."""

from __future__ import annotations

import datetime
import os
import stat
import tomllib

import pytest

from bricktop import config as cfg


def test_save_round_trips_keeps_other_sections_and_reset_removes_the_file(tmp_path):
    p = tmp_path / "config.toml"
    assert cfg.load(p) is None
    p.write_text(
        '[workspace]\nhost = "https://dbc-a.example"\ntoken = "token-a"\n\n'
        '[plugins]\nenabled = true\n\n[plugins.colors]\naccent = "red"\n',
        encoding="utf-8",
    )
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
            run_window_hours=24,
        ),
    )
    prev = os.umask(0o022)
    try:
        cfg.save(original, p)
    finally:
        restored = os.umask(prev)

    assert restored == 0o022
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert cfg.load(p) == original
    saved = tomllib.loads(p.read_text(encoding="utf-8"))
    assert saved["plugins"] == {"enabled": True, "colors": {"accent": "red"}}
    cfg.reset(p)
    assert not p.exists()


@pytest.mark.parametrize(
    ("ui", "loaded"),
    [
        ("refresh_seconds = 9999", {"refresh_seconds": cfg.MAX_REFRESH_SECONDS}),
        ('scope = "team"', {"scope": "mine"}),
        # Tagged, without a tag setting to go by.
        ('scope = "tagged"', {"scope": "mine"}),
        ("run_window_hours = 0", {"run_window_hours": 1}),
        ("run_window_hours = 500", {"run_window_hours": 168}),
        # Not a number, so the default.
        ('run_window_hours = "a week"', {"run_window_hours": 72}),
        ("run_window_hours = true", {"run_window_hours": 72}),
        ("run_window_hours = nan", {"run_window_hours": 72}),
        ('refresh_seconds = "fast"', {"refresh_seconds": 10}),
        ("refresh_seconds = true", {"refresh_seconds": 10}),
        # Too large for a float.
        (
            f"refresh_seconds = 1{'0' * 400}",
            {"refresh_seconds": cfg.MAX_REFRESH_SECONDS},
        ),
        # One pattern, not one per character.
        ('prod_host_patterns = "prod"', {"prod_host_patterns": ["prod"]}),
        ('prod_host_patterns = ["prod", 1]', {"prod_host_patterns": ["prod"]}),
        # An empty pattern would match every host.
        ('prod_host_patterns = ""', {"prod_host_patterns": []}),
    ],
)
def test_load_takes_a_value_that_cannot_be_used_as_the_nearest_that_can(
    tmp_path, ui, loaded
):
    p = tmp_path / "config.toml"
    p.write_text(f"[ui]\n{ui}\n", encoding="utf-8")
    config = cfg.load(p)
    assert config is not None
    assert config.ui == cfg.UiCfg(**loaded)


def test_env_credentials_need_both_host_and_token(monkeypatch):
    monkeypatch.setenv("DATABRICKS_HOST", "https://h.example")
    monkeypatch.setenv("DATABRICKS_TOKEN", "dapi-xyz")
    assert cfg.env_credentials() == cfg.WorkspaceCfg("https://h.example", "dapi-xyz")
    monkeypatch.delenv("DATABRICKS_TOKEN")
    assert cfg.env_credentials() is None


def test_toml_writer_round_trips_through_tomllib():
    data = {
        "bare-key_1": 1,
        "needs quoting": 2,
        "ratio": 0.25,
        "control": "bell\x07 return\r delete\x7f",
        "strings": {
            "quote": 'a "quoted" word',
            "backslash": "back\\slash \\n stays literal",
            "newline": "line one\nline two",
            "tab": "left\tright",
        },
        "when": datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc),
        "local": datetime.datetime(2026, 1, 2, 3, 4, 5, 250000),
        "day": datetime.date(2026, 1, 2),
        "clock": datetime.time(3, 4, 5),
        "mixed": [1, 2.5, False, "x"],
        "rows": [{"name": "a"}, {"name": "b", "tags": ["x"]}],
        "outer": {
            "count": 3,
            "inner": {"enabled": True, "names": ["a", "b c", 'd"e']},
        },
        "table": {"dotted.name": {"x": 1}, "after": "scalar", "empty": {}},
    }
    text = cfg._toml_dumps(data)
    assert tomllib.loads(text) == data
    assert "bare-key_1 = 1" in text
    assert '"needs quoting" = 2' in text
    assert "\\u0007" in text and "\\r" in text and "\\u007F" in text
    # TOML reads a key after a sub-table header as part of that sub-table.
    assert text.index('after = "scalar"') < text.index('[table."dotted.name"]')


@pytest.mark.parametrize(
    ("original", "ui", "saved"),
    [
        # A key at its default is left out: missing, it reads as that.
        (None, cfg.UiCfg(refresh_seconds=5), {"ui": {"refresh_seconds": 5}}),
        # Only the ui keys change; everything else stays as loaded.
        (
            '[workspace]\nhost = "https://dbc-a.example"\ntoken = "token-a"\n\n'
            '[ui]\nrefresh_seconds = 10\nprod_host_patterns = ["prod"]\n'
            'theme = "nord"\n\n'
            '[plugins]\nenabled = true\n\n[plugins.colors]\naccent = "red"\n',
            cfg.UiCfg(refresh_seconds=12, prod_host_patterns=["prod"]),
            {
                "workspace": {"host": "https://dbc-a.example", "token": "token-a"},
                "ui": {
                    "refresh_seconds": 12,
                    "prod_host_patterns": ["prod"],
                    "theme": "nord",
                },
                "plugins": {"enabled": True, "colors": {"accent": "red"}},
            },
        ),
    ],
)
def test_save_ui_merges_the_preferences_into_the_file(tmp_path, original, ui, saved):
    p = tmp_path / "nested" / "config.toml"
    if original is not None:
        p.parent.mkdir()
        p.write_text(original, encoding="utf-8")

    cfg.save_ui(ui, p)

    assert tomllib.loads(p.read_text(encoding="utf-8")) == saved
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


INVALID_TOML = '[workspace\nhost = "https://dbc-a.example"\n'


@pytest.mark.parametrize(
    ("original", "ui"),
    [
        # Nothing to save, and no file to keep it in.
        (None, cfg.UiCfg()),
        # Nothing changed, where a rewrite would drop the comment and the order.
        (
            "# edited by hand\n"
            '[workspace]\ntoken = "token-a"\nhost = "https://dbc-a.example"\n\n'
            "[ui]\nprod_host_patterns = []\nrefresh_seconds = 10\n"
            'scope = "mine"\ntag_prefix = ""\ntag_user = ""\n',
            cfg.UiCfg(),
        ),
        # An older version wrote it, without the newer keys.
        ("[ui]\nprod_host_patterns = []\nrefresh_seconds = 10\n", cfg.UiCfg()),
        (INVALID_TOML, cfg.UiCfg(refresh_seconds=11)),
    ],
)
def test_save_ui_leaves_the_file_alone_without_a_change_to_save(
    tmp_path, caplog, original, ui
):
    p = tmp_path / "config.toml"
    if original is not None:
        p.write_text(original, encoding="utf-8")

    cfg.save_ui(ui, p)

    assert (p.read_text(encoding="utf-8") if p.exists() else None) == original
    assert ("not valid TOML" in caplog.text) is (original == INVALID_TOML)


DATABRICKS_CFG = (
    b"[DEFAULT]\nhost = https://dbc-default.example\ntoken = token-default\n\n"
    b"[staging]\nhost = https://dbc-staging.example\ntoken = token-staging\n\n"
    b"[hostonly]\nhost = https://dbc-hostonly.example\n\n"
    b"[empty]\ncluster_id = 0512-abc\n"
)

NOT_UTF8 = (
    b"[staging]\nhost = https://dbc-staging.example\ntoken = token-staging\n"
    b"note = caf\xe9\n"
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
    dbx.write_bytes(DATABRICKS_CFG)
    return toml, dbx


@pytest.mark.parametrize("profile", ["staging", "DEFAULT"])
def test_resolve_profile_wins_over_env_and_config(monkeypatch, tmp_path, profile):
    toml, dbx = _every_other_source(monkeypatch, tmp_path)
    resolved, source = cfg.resolve(
        cli_config=toml, cli_databricks_cfg=dbx, profile=profile
    )
    name = profile.lower()
    assert resolved == cfg.Config(
        workspace=cfg.WorkspaceCfg(f"https://dbc-{name}.example", f"token-{name}"),
        ui=cfg.UiCfg(refresh_seconds=7, prod_host_patterns=["prod"]),
    )
    assert source == f"{dbx} [{profile}]"


@pytest.mark.parametrize(
    ("content", "profile", "reason"),
    [
        (DATABRICKS_CFG, "nope", "no such profile"),
        # configparser would lend it the token of [DEFAULT]; the SDK does not.
        (DATABRICKS_CFG, "hostonly", "profile has no token"),
        (DATABRICKS_CFG, "empty", "profile has no host or token"),
        (NOT_UTF8, "staging", "file could not be parsed"),
        (
            b"[staging]\nhost = https://dbc-staging.example\n",
            "DEFAULT",
            "no such profile",
        ),
        (None, "staging", "file not found"),
    ],
)
def test_resolve_unusable_profile_explains_and_falls_back_to_nothing(
    monkeypatch, tmp_path, content, profile, reason
):
    toml, dbx = _every_other_source(monkeypatch, tmp_path)
    if content is None:
        dbx.unlink()
    else:
        dbx.write_bytes(content)
    resolved, source = cfg.resolve(
        cli_config=toml, cli_databricks_cfg=dbx, profile=profile
    )
    assert resolved is None
    assert source == f"cannot use profile {profile!r} from {dbx}: {reason}"


def test_resolve_without_profile_keeps_the_usual_order(monkeypatch, tmp_path):
    toml, dbx = _every_other_source(monkeypatch, tmp_path)
    resolved, source = cfg.resolve(cli_config=toml, cli_databricks_cfg=dbx)
    assert resolved is not None
    assert resolved.workspace.host == "https://dbc-env.example"
    assert "env" in source
    # The ui settings come from config.toml whoever has the credentials.
    assert resolved.ui == cfg.UiCfg(refresh_seconds=7, prod_host_patterns=["prod"])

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
    assert resolved.ui == cfg.UiCfg()

    # A cfg file that cannot be parsed is no source, and no error either.
    dbx.write_bytes(NOT_UTF8)
    resolved, source = cfg.resolve(cli_config=toml, cli_databricks_cfg=dbx)
    assert resolved is None
    assert source == "none, first-run setup required"
