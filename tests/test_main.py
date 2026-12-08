"""Tests for the command-line entry point, without starting the app."""

from __future__ import annotations

import tomllib
from types import SimpleNamespace

import pytest

import bricktop.__main__ as main_mod
from bricktop import config as cfg
from bricktop import paths
from bricktop.services.factory import ClientSpec

INVALID_TOML = b'[workspace\nhost = "https://dbc.example"\n'

DATABRICKS_CFG = (
    "[DEFAULT]\nhost = https://dbc-default.example\ntoken = token-default\n\n"
    "[staging]\nhost = https://dbc-staging.example\ntoken = token-staging\n"
)


@pytest.fixture
def started(monkeypatch):
    """Record what main() starts instead of opening the app or the setup dialog."""
    record = SimpleNamespace(runs=[], prompts=[], answer=None)

    def fake_run(config, **kwargs):
        record.runs.append((config, kwargs))

    def fake_prompt(**kwargs):
        record.prompts.append(kwargs)
        return record.answer

    monkeypatch.setattr(main_mod, "run", fake_run)
    monkeypatch.setattr(main_mod, "prompt_for_config", fake_prompt)
    # The real one swaps the root logger's handlers, which would outlive the test.
    monkeypatch.setattr(main_mod.logging_setup, "configure", lambda debug=False: None)
    return record


@pytest.fixture
def databricks_cfg(tmp_path):
    path = tmp_path / "databrickscfg"
    path.write_text(DATABRICKS_CFG, encoding="utf-8")
    return path


def _env_credentials(monkeypatch) -> None:
    monkeypatch.setenv("DATABRICKS_HOST", "https://dbc-env.example")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token-env")


@pytest.mark.parametrize("with_profile", [True, False])
def test_main_hands_the_app_a_factory_bound_to_the_spec(
    monkeypatch, started, databricks_cfg, tmp_path, with_profile
):
    built: list[tuple] = []
    monkeypatch.setattr(
        main_mod,
        "build_client",
        lambda spec, on_transport_change=None: built.append(
            (spec, on_transport_change)
        ),
    )
    _env_credentials(monkeypatch)
    path = tmp_path / "alt" / "config.toml"
    if with_profile:
        argv = ["--databricks-cfg", str(databricks_cfg), "--profile", "staging"]
        expected = ClientSpec(
            transport=None,
            host="https://dbc-staging.example",
            token="token-staging",
            config_file=databricks_cfg,
            profile="staging",
        )
    else:
        argv = ["--transport", "sdk"]
        expected = ClientSpec(
            transport="sdk",
            host="https://dbc-env.example",
            token="token-env",
            config_file=None,
            profile=None,
        )

    assert main_mod.main([*argv, "--config", str(path)]) == 0

    ((config, kwargs),) = started.runs
    assert config.workspace.host == expected.host
    assert kwargs["config_path"] == path
    # The app builds the client, in a worker of its own.
    assert built == []

    def on_change(name: str) -> None:
        pass

    kwargs["client_factory"](on_transport_change=on_change)
    assert built == [(expected, on_change)]


@pytest.mark.parametrize(
    ("content", "command", "explicit_path"),
    [
        (INVALID_TOML, [], True),
        (INVALID_TOML, ["doctor"], True),
        (INVALID_TOML, [], False),
        (INVALID_TOML, ["doctor"], False),
        (INVALID_TOML, ["configure"], True),
        (b'[ui]\nname = "\xff"\n', [], False),
    ],
)
def test_config_toml_that_cannot_be_read_is_reported_in_one_line(
    started, tmp_path, capsys, content, command, explicit_path
):
    path = tmp_path / "alt" / "config.toml" if explicit_path else paths.CONFIG_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    argv = ["--config", str(path)] if explicit_path else []

    assert main_mod.main([*argv, *command]) == 1

    err = capsys.readouterr().err
    # It names the file, what is wrong with it and the way out.
    assert str(path) in err and "not valid TOML" in err and "--reset-config" in err
    assert err.count("\n") == 1
    assert "Traceback" not in err
    assert started.prompts == []
    assert started.runs == []
    assert path.read_bytes() == content


@pytest.mark.parametrize("command", [[], ["doctor"]])
def test_unusable_profile_is_reported_without_dialog_or_app(
    monkeypatch, started, tmp_path, capsys, command
):
    # The env vars may not rescue a profile that was asked for by name.
    _env_credentials(monkeypatch)
    toml = tmp_path / "config.toml"
    toml.write_text("[ui]\nrefresh_seconds = 7\n", encoding="utf-8")
    dbx = tmp_path / "databrickscfg"
    dbx.write_bytes(
        b"[staging]\nhost = https://dbc-staging.example\ntoken = token-staging\n"
        b"note = caf\xe9\n"
    )
    argv = ["--config", str(toml), "--databricks-cfg", str(dbx)]

    assert main_mod.main([*argv, "--profile", "staging", *command]) == 1

    captured = capsys.readouterr()
    line = f"cannot use profile 'staging' from {dbx}: file could not be parsed\n"
    if command:
        assert f"  credentials: {line}" in captured.out
        # config.toml, which configure writes, is no help to a profile.
        assert "bricktop configure" not in captured.out
    else:
        assert captured.err == f"bricktop: {line}"
    # The cfg file that cannot be parsed is not blamed on config.toml.
    for stream in (captured.out, captured.err):
        assert "not valid TOML" not in stream
        assert "--reset-config" not in stream
    assert started.prompts == []
    assert started.runs == []


def test_reset_config_recovers_from_invalid_toml(monkeypatch, started, tmp_path):
    _env_credentials(monkeypatch)
    path = tmp_path / "config.toml"
    path.write_bytes(INVALID_TOML)

    assert main_mod.main(["--config", str(path), "--reset-config"]) == 0

    assert not path.exists()
    assert len(started.runs) == 1


def test_first_run_keeps_existing_ui_section(started, tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[ui]\nrefresh_seconds = 7\nprod_host_patterns = ["prod"]\n',
        encoding="utf-8",
    )
    started.answer = {"host": "https://dbc.example", "token": "token-typed"}
    argv = ["--config", str(path), "--databricks-cfg", str(tmp_path / "nope.cfg")]

    assert main_mod.main(argv) == 0

    assert len(started.prompts) == 1
    assert tomllib.loads(path.read_text(encoding="utf-8")) == {
        "workspace": {"host": "https://dbc.example", "token": "token-typed"},
        "ui": {
            "refresh_seconds": 7,
            "prod_host_patterns": ["prod"],
            "scope": "mine",
            "tag_prefix": "",
            "tag_user": "",
            "run_window_hours": 72,
        },
    }
    (config, _kwargs) = started.runs[0]
    assert config.workspace == cfg.WorkspaceCfg(
        host="https://dbc.example", token="token-typed"
    )
    assert config.ui == cfg.UiCfg(refresh_seconds=7, prod_host_patterns=["prod"])


class _DoctorClient:
    host = "https://dbc-reported.example"
    active_transport = "cli"

    def me(self) -> str:
        return "me@example.com"


def test_doctor_builds_its_client_through_the_factory(
    monkeypatch, started, databricks_cfg, capsys
):
    specs: list[ClientSpec] = []

    def fake_build(spec, on_transport_change=None):  # noqa: ARG001
        specs.append(spec)
        return _DoctorClient()

    monkeypatch.setattr(main_mod, "build_client", fake_build)
    _env_credentials(monkeypatch)
    argv = ["--databricks-cfg", str(databricks_cfg), "--profile", "staging"]

    assert main_mod.main([*argv, "--transport", "cli", "doctor"]) == 0

    assert specs == [
        ClientSpec(
            transport="cli",
            host="https://dbc-staging.example",
            token="token-staging",
            config_file=databricks_cfg,
            profile="staging",
        )
    ]
    out = capsys.readouterr().out
    assert f"  credentials: {databricks_cfg} [staging]\n" in out
    assert "  host       : https://dbc-reported.example\n" in out
    assert "  user       : me@example.com\n" in out
    assert "  status     : ok (active transport: cli)\n" in out
    assert "token-staging" not in out
    assert started.runs == []


def test_doctor_reports_a_client_that_cannot_be_built(monkeypatch, started, capsys):
    def fake_build(spec, on_transport_change=None):  # noqa: ARG001
        raise ValueError("default auth: cannot configure default credentials")

    monkeypatch.setattr(main_mod, "build_client", fake_build)
    _env_credentials(monkeypatch)

    assert main_mod.main(["doctor"]) == 2

    out = capsys.readouterr().out
    assert "  host       : https://dbc-env.example\n" in out
    assert "  status     : client setup failed: default auth: cannot" in out
