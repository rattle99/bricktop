"""Tests for the command-line entry point, without starting the app."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import threading
import tomllib
from types import SimpleNamespace
from unittest.mock import ANY

import pytest

import bricktop.__main__ as main_mod
from bricktop import config as cfg
from bricktop import paths
from bricktop.services.demo import DEMO_HOST, DemoClient
from bricktop.services.factory import ClientSpec, sign_in_command
from tests.helpers import (
    CLEAR,
    DAY_MS,
    HOUR_MS,
    OTHER,
    StubClient,
    failed_run,
    now_ms,
    run_row,
    warehouse_row,
)

INVALID_TOML = b'[workspace\nhost = "https://dbc.example"\n'

DATABRICKS_CFG = (
    "[DEFAULT]\nhost = https://dbc-default.example\ntoken = token-default\n\n"
    "[staging]\nhost = https://dbc-staging.example\ntoken = token-staging\n"
)
# The same workspaces, for someone who signed in without a token.
NO_TOKEN_CFG = (
    "[DEFAULT]\nhost = https://dbc-default.example\n\n"
    "[staging]\nhost = https://dbc-staging.example\n"
)

ENV_CREDENTIALS = {
    "DATABRICKS_HOST": "https://dbc-env.example",
    "DATABRICKS_TOKEN": "token-env",
}
# No source of credentials without a host, yet the SDK would read it.
STRAY_TOKEN = {"DATABRICKS_TOKEN": "token-env"}
HOST_ONLY = {"DATABRICKS_HOST": "https://dbc-env.example"}
# Marks a case that names the cfg file by the variable, not by the flag. The
# test fills in the path.
CFG_BY_VARIABLE = {"DATABRICKS_CONFIG_FILE": ""}
CLI_PATH = {"DATABRICKS_CLI_PATH": "databricks"}


def _databricks_vars() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.startswith("DATABRICKS_")}


DOCTOR_OPTIONS = ["--profile", "p", "--transport", "cli", "--config", "c.toml"]
DOCTOR_OPTIONS += ["--databricks-cfg", "d.cfg", "--debug"]
DOCTOR_VALUES = {
    "cmd": "doctor",
    "profile": "p",
    "transport": "cli",
    "config": "c.toml",
    "databricks_cfg": "d.cfg",
    "debug": True,
}


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        ([*DOCTOR_OPTIONS, "doctor"], DOCTOR_VALUES),
        (["doctor", *DOCTOR_OPTIONS], DOCTOR_VALUES),
        (
            ["--profile", "a", "doctor", "--transport", "cli"],
            {"profile": "a", "transport": "cli", "config": None, "debug": False},
        ),
        (["--profile", "a", "doctor", "--profile", "b"], {"profile": "b"}),
        (["--config", "c.toml", "configure"], {"cmd": "configure", "config": "c.toml"}),
        (["configure", "--config", "c.toml"], {"cmd": "configure", "config": "c.toml"}),
        (["configure", "--profile", "x"], None),
        (["doctor", "--demo"], None),
        (["status", *DOCTOR_OPTIONS], {**DOCTOR_VALUES, "cmd": "status"}),
        (["--json", "status"], None),
        (["status", "--scope", "nobody"], None),
        # No abbreviations, on any Python version.
        (["status", "--prof", "p"], None),
    ],
)
def test_options_mean_the_same_before_and_after_the_subcommand(argv, expected):
    if expected is None:
        with pytest.raises(SystemExit):
            main_mod._parse_args(argv)
        return
    args = vars(main_mod._parse_args(argv))
    assert {name: args[name] for name in expected} == expected


@pytest.fixture
def started(monkeypatch):
    """Record what main() starts instead of opening the app or the setup dialog."""
    record = SimpleNamespace(runs=[], prompts=[], answer=None, environ=None)

    def fake_run(config, **kwargs):
        record.runs.append((config, kwargs))
        # What the workers of the app would find.
        record.environ = _databricks_vars()

    def fake_prompt(**kwargs):
        record.prompts.append(kwargs)
        return record.answer

    monkeypatch.setattr(main_mod, "run", fake_run)
    monkeypatch.setattr(main_mod, "prompt_for_config", fake_prompt)
    # The real one swaps the root logger's handlers, which would outlive the test.
    monkeypatch.setattr(main_mod.logging_setup, "configure", lambda debug=False: None)
    yield record
    # main() sets this one itself, where monkeypatch cannot see it to undo it.
    os.environ.pop("DATABRICKS_CONFIG_FILE", None)


@pytest.fixture
def databricks_cfg(tmp_path):
    path = tmp_path / "databrickscfg"
    path.write_text(DATABRICKS_CFG, encoding="utf-8")
    return path


def _env_credentials(monkeypatch) -> None:
    for name, value in ENV_CREDENTIALS.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize(
    ("cfg_text", "env", "argv", "spec", "kept"),
    [
        (
            DATABRICKS_CFG,
            ENV_CREDENTIALS,
            ["--profile", "staging"],
            ClientSpec(
                host="https://dbc-staging.example",
                token="token-staging",
                profile="staging",
            ),
            {},
        ),
        # Without a token the profile is how the SDK knows the way to sign in.
        (
            NO_TOKEN_CFG,
            ENV_CREDENTIALS,
            ["--profile", "staging"],
            ClientSpec(host="https://dbc-staging.example", profile="staging"),
            {},
        ),
        (
            DATABRICKS_CFG,
            STRAY_TOKEN,
            [],
            ClientSpec(host="https://dbc-default.example", token="token-default"),
            {},
        ),
        (
            NO_TOKEN_CFG,
            STRAY_TOKEN,
            [],
            ClientSpec(host="https://dbc-default.example", profile="DEFAULT"),
            {},
        ),
        # The variable names the cfg file as the flag does.
        (
            NO_TOKEN_CFG,
            {**STRAY_TOKEN, **CFG_BY_VARIABLE},
            [],
            ClientSpec(host="https://dbc-default.example", profile="DEFAULT"),
            {},
        ),
        # Credentials from the environment leave it as it is.
        (
            None,
            ENV_CREDENTIALS,
            ["--transport", "sdk"],
            ClientSpec(
                transport="sdk", host="https://dbc-env.example", token="token-env"
            ),
            ENV_CREDENTIALS,
        ),
    ],
)
def test_main_hands_the_app_a_factory_bound_to_the_spec(
    monkeypatch, started, databricks_cfg, tmp_path, cfg_text, env, argv, spec, kept
):
    built: list[tuple] = []
    monkeypatch.setattr(
        main_mod,
        "build_client",
        lambda spec, on_transport_change=None: built.append(
            (spec, on_transport_change)
        ),
    )
    for name, value in {**env, **CLI_PATH}.items():
        monkeypatch.setenv(name, value)
    path = tmp_path / "alt" / "config.toml"
    expected, cfg_file = spec, {}
    if cfg_text is not None:
        databricks_cfg.write_text(cfg_text, encoding="utf-8")
        if "DATABRICKS_CONFIG_FILE" in env:
            monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(databricks_cfg))
        else:
            argv = ["--databricks-cfg", str(databricks_cfg), *argv]
        expected = dataclasses.replace(spec, config_file=databricks_cfg)
        cfg_file = {"DATABRICKS_CONFIG_FILE": str(databricks_cfg)}

    assert main_mod.main([*argv, "--config", str(path)]) == 0

    ((config, kwargs),) = started.runs
    assert config.workspace.host == expected.host
    assert kwargs["config_path"] == path
    assert kwargs["sign_in"] == sign_in_command(expected)
    # The app builds the client, in a worker of its own.
    assert built == []

    def on_change(name: str) -> None:
        pass

    kwargs["client_factory"](on_transport_change=on_change)
    assert built == [(expected, on_change)]
    # The SDK reads the environment first, so by the time the app starts it
    # holds nothing that the source of the credentials did not put there.
    assert started.environ == {**kept, **CLI_PATH, **cfg_file}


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


@pytest.mark.parametrize("argv", [["--demo"], ["--demo", "--reset-config"]])
def test_demo_runs_over_sample_data_and_leaves_files_and_environment_alone(
    monkeypatch, started, argv
):
    def resolve(**_):
        raise AssertionError("the demo resolved credentials")

    monkeypatch.setattr(cfg, "resolve", resolve)
    monkeypatch.setenv("DATABRICKS_TOKEN", "token-env")
    # Read, it would end main() with an error.
    paths.CONFIG_FILE.parent.mkdir(parents=True)
    paths.CONFIG_FILE.write_bytes(INVALID_TOML)

    assert main_mod.main(argv) == 0

    ((config, kwargs),) = started.runs
    assert kwargs["demo"] is True
    assert config == cfg.Config(
        workspace=cfg.WorkspaceCfg(host=DEMO_HOST),
        ui=cfg.UiCfg(
            refresh_seconds=2, tag_prefix="ci-", tag_user="ci-bot@example.com"
        ),
    )
    client = kwargs["client_factory"](on_transport_change=lambda name: None)
    assert isinstance(client, DemoClient)
    assert started.prompts == []
    assert started.environ == {"DATABRICKS_TOKEN": "token-env"}
    assert paths.CONFIG_FILE.read_bytes() == INVALID_TOML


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
            "notify_command": "",
            "flag_long_runs": True,
            "theme": "textual-dark",
        },
    }
    (config, _kwargs) = started.runs[0]
    assert config.workspace == cfg.WorkspaceCfg(
        host="https://dbc.example", token="token-typed"
    )
    assert config.ui == cfg.UiCfg(refresh_seconds=7, prod_host_patterns=["prod"])


def test_configure_offers_what_is_stored_and_saves_a_cleared_token(started, tmp_path):
    path = tmp_path / "config.toml"
    stored = cfg.WorkspaceCfg(host="https://dbc.example", token="token-stored")
    cfg.save(cfg.Config(workspace=stored), path)
    started.answer = {"host": "https://dbc.example", "token": ""}

    assert main_mod.main(["--config", str(path), "configure"]) == 0

    assert started.prompts == [
        {"initial_host": "https://dbc.example", "initial_token": "token-stored"}
    ]
    assert cfg.load(path).workspace == cfg.WorkspaceCfg(host="https://dbc.example")


class _DoctorClient:
    host = "https://dbc-reported.example"
    active_transport = "cli"
    auth_type = "pat"

    def me(self) -> str:
        return "me@example.com"


def test_doctor_builds_its_client_through_the_factory(
    monkeypatch, started, databricks_cfg, capsys
):
    specs: list[ClientSpec] = []
    environs: list[dict[str, str]] = []

    def fake_build(spec, on_transport_change=None):  # noqa: ARG001
        specs.append(spec)
        environs.append(_databricks_vars())
        return _DoctorClient()

    monkeypatch.setattr(main_mod, "build_client", fake_build)
    _env_credentials(monkeypatch)
    argv = ["--databricks-cfg", str(databricks_cfg), "--profile", "staging"]

    # Options after the subcommand reach it as those before it do.
    assert main_mod.main(["--transport", "cli", "doctor", *argv]) == 0

    assert specs == [
        ClientSpec(
            transport="cli",
            host="https://dbc-staging.example",
            token="token-staging",
            config_file=databricks_cfg,
            profile="staging",
        )
    ]
    # The variables of the shell are gone before the client is built.
    assert environs == [{"DATABRICKS_CONFIG_FILE": str(databricks_cfg)}]
    out = capsys.readouterr().out
    assert f"  credentials: {databricks_cfg} [staging]\n" in out
    assert "  token      : yes\n" in out
    assert "  host       : https://dbc-reported.example\n" in out
    assert "  auth       : pat\n" in out
    assert "  user       : me@example.com\n" in out
    assert "  status     : ok (active transport: cli)\n" in out
    assert "token-staging" not in out
    assert started.runs == []


# What a failed sign-in says, with an escape sequence and a line break in it.
SIGNED_OUT = f"default auth: {CLEAR}cannot\n  configure default credentials"


class _SignedOutClient:
    host = ""

    def me(self) -> str:
        raise ValueError(SIGNED_OUT)


@pytest.mark.parametrize(
    ("env", "failing", "cli_installed", "sign_in"),
    [
        (ENV_CREDENTIALS, "client setup", False, False),
        (HOST_ONLY, "client setup", True, True),
        # Where a login that has expired shows.
        (HOST_ONLY, "connectivity", False, True),
    ],
)
def test_doctor_reports_a_client_that_cannot_be_built(
    monkeypatch, started, capsys, env, failing, cli_installed, sign_in
):
    def fake_build(spec, on_transport_change=None):  # noqa: ARG001
        if failing == "client setup":
            raise ValueError(SIGNED_OUT)
        return _SignedOutClient()

    monkeypatch.setattr(main_mod, "build_client", fake_build)
    monkeypatch.setattr(main_mod, "is_cli_available", lambda: cli_installed)
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    assert main_mod.main(["doctor"]) == 2

    out = capsys.readouterr().out
    assert "  host       : https://dbc-env.example\n" in out
    # On one line, without what a terminal would obey.
    said = "default auth: cannot configure default credentials"
    assert f"  status     : {failing} failed: {said}\n" in out
    # Only a session without a token is told how to sign in.
    token = "no (signs in without one)" if sign_in else "yes"
    assert f"  token      : {token}\n" in out
    command = "  sign in    : databricks auth login --host https://dbc-env.example"
    assert (command in out) is sign_in
    assert ("install" in out) is (sign_in and not cli_installed)


def _status_client() -> StubClient:
    """One cluster up, two runs running and one failed, two warehouses running.

    One of the runs that run and one of the warehouses are another user's.
    """
    failed = failed_run(3, end_time_ms=now_ms() - HOUR_MS)
    return StubClient(
        runs=[run_row(1), run_row(2, creator=OTHER), failed],
        warehouses=[warehouse_row("w-1"), warehouse_row("w-2", creator=OTHER)],
    )


@pytest.mark.parametrize(
    ("argv", "client_state", "code", "out", "err"),
    [
        (["status"], "", 0, "1 running, 1 failed, 0 idle, 2 up\n", ""),
        # Warehouses that cannot be listed, or not in time, count as none, and no
        # more is said.
        (["status"], "no warehouses", 0, "1 running, 1 failed, 0 idle, 1 up\n", ""),
        (["status"], "slow warehouses", 0, "1 running, 1 failed, 0 idle, 1 up\n", ""),
        (
            ["status", "--scope", "everyone"],
            "",
            0,
            "2 running, 1 failed, 0 idle, 3 up\n",
            "",
        ),
        (
            ["status", "--json"],
            "",
            0,
            {
                **{"scope": "mine", "running": 1, "failed": 1, "idle": 0},
                **{"clusters_up": 1, "warehouses_up": 1},
            },
            "",
        ),
        (["status"], "no credentials", 1, "bricktop ?\n", "bricktop: "),
        (["status"], "invalid toml", 1, "bricktop ?\n", "not valid TOML"),
        (["status", "--profile", "x"], "", 1, "bricktop ?\n", "profile 'x'"),
        (["status", "--scope", "tagged"], "", 1, "bricktop ?\n", "bricktop: "),
        (["status"], "unbuildable", 2, "bricktop ?\n", "no route"),
        (["status"], "raising", 2, "bricktop ?\n", "boom"),
        (["status", "--json"], "raising", 2, {"error": ANY}, "boom"),
        (["status"], "hanging", 2, "bricktop ?\n", "timed out"),
        # Not the workspace: the summary of what it answered fails.
        (["status"], "summary raising", 2, "bricktop ?\n", "bad row"),
        (
            ["--demo", "status"],
            "no credentials",
            0,
            re.compile(r"\d+ running, \d+ failed, \d+ idle, \d+ up\n"),
            "",
        ),
    ],
)
def test_status_prints_a_summary_or_a_placeholder(
    monkeypatch, started, tmp_path, capsys, argv, client_state, code, out, err
):
    def fail(*_args, **_kwargs):
        raise AssertionError("status asked for what it must not")

    client = _status_client()

    def build(spec, **_):  # noqa: ARG001
        if client_state == "unbuildable":
            raise RuntimeError("no route")
        return client

    monkeypatch.setattr(main_mod, "build_client", build)
    monkeypatch.setattr(main_mod, "prompt_for_config", fail)
    if client_state == "no credentials":
        if "--demo" in argv:
            monkeypatch.setattr(main_mod, "_resolve", fail)
    else:
        _env_credentials(monkeypatch)
    if client_state == "raising":
        # The reason comes without what a terminal would obey.
        client.errors["fetch_all_purpose_clusters"] = RuntimeError(f"bo{CLEAR}om")
    if client_state == "no warehouses":
        client.errors["fetch_warehouses"] = RuntimeError("not allowed")
    listed = threading.Event()
    if client_state == "slow warehouses":
        client.fetch_warehouses = lambda: listed.wait(10)
        monkeypatch.setattr("bricktop.status.WAREHOUSES_TIMEOUT_SECONDS", 0.05)
    if client_state == "hanging":
        client.answering.clear()
        monkeypatch.setattr(main_mod, "STATUS_TIMEOUT_SECONDS", 0.05)
    if client_state == "summary raising":

        def broken(*_args, **_kwargs):
            raise ValueError("bad row")

        monkeypatch.setattr("bricktop.status.summarize", broken)
    if client_state == "invalid toml":
        paths.CONFIG_FILE.parent.mkdir(parents=True)
        paths.CONFIG_FILE.write_bytes(INVALID_TOML)
    # Never the real cfg file in the home directory.
    argv = [*argv, "--databricks-cfg", str(tmp_path / "none.cfg")]

    try:
        assert main_mod.main(argv) == code
    finally:
        client.answering.set()
        listed.set()

    captured = capsys.readouterr()
    if isinstance(out, dict):
        answer = json.loads(captured.out)
        assert {key: answer[key] for key in out} == out
    elif isinstance(out, re.Pattern):
        assert out.fullmatch(captured.out)
    else:
        assert captured.out == out
    if code == 0:
        assert captured.err == ""
        if "--demo" not in argv:
            # Failed runs older than a day are not counted, so the default
            # window of three days is not scanned.
            assert client.windows == [DAY_MS]
    else:
        assert captured.err.startswith("bricktop: ") and err in captured.err
        assert captured.err.count("\n") == 1
