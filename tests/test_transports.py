"""Tests for the transports, the auto-fallback wrapper and the client protocol."""

from __future__ import annotations

import copy
import functools
import inspect
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from databricks.sdk.errors import InvalidParameterValue, NotFound, PermissionDenied
from databricks.sdk.service.jobs import BaseRun, Run, RunOutput

from bricktop.services import sdk as sdk_mod
from bricktop.services.auto import AutoFallbackClient
from bricktop.services.cli import CliCallError, CliDatabricksClient, CliNotFoundError
from bricktop.services.databricks import ClusterRow
from bricktop.services.demo import DemoClient
from bricktop.services.protocol import Client
from bricktop.services.run_detail import HISTORY_RUNS
from bricktop.services.runs import DEFAULT_RUN_WINDOW_MS
from bricktop.services.sdk import DatabricksClient, NoBrowserCredentials
from tests.helpers import CLEAR, HOST, ME, FakeCli, StubClient, sdk_client

AUTO = "bricktop.services.auto"


ENV = {
    "DATABRICKS_HOST": "https://dbc-env.example",
    "DATABRICKS_TOKEN": "token-env",
    "DATABRICKS_CONFIG_PROFILE": "other",
    "DATABRICKS_CONFIG_FILE": "env.cfg",
}
GIVEN = {
    "host": "https://dbc.example",
    "token": "token-given",
    "config_file": Path("databrickscfg"),
}
CFG_FILE = {"DATABRICKS_CONFIG_FILE": "databrickscfg"}


@pytest.mark.parametrize(
    ("given", "profile", "databricks_vars"),
    [
        # A profile hides every DATABRICKS_ variable but the cfg file to read.
        (GIVEN, "staging", CFG_FILE),
        (GIVEN, "DEFAULT", CFG_FILE),
        ({**GIVEN, "config_file": None}, "staging", {}),
        # Without one, what the client was given goes over the environment.
        (
            GIVEN,
            None,
            {
                "DATABRICKS_HOST": "https://dbc.example",
                "DATABRICKS_TOKEN": "token-given",
                "DATABRICKS_CONFIG_PROFILE": "other",
                "DATABRICKS_CONFIG_FILE": "databrickscfg",
            },
        ),
        ({}, None, ENV),
        # A host without a token replaces the host alone: bricktop adds no token.
        (
            {"host": "https://dbc.example"},
            None,
            {**ENV, "DATABRICKS_HOST": "https://dbc.example"},
        ),
    ],
)
def test_cli_hands_the_subprocess_the_credentials_it_was_given(
    monkeypatch, given, profile, databricks_vars
):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    cli = FakeCli(monkeypatch, lambda cmd: {"userName": ME})
    c = CliDatabricksClient(**given, profile=profile, cli_path="databricks")

    assert c.me() == ME

    (cmd,), (env,) = cli.commands, cli.envs
    extra = [] if profile is None else ["--profile", profile]
    assert cmd == ["databricks", "current-user", "me", "--output", "json", *extra]
    # Every other variable reaches the subprocess as it is.
    others = {k: v for k, v in os.environ.items() if not k.startswith("DATABRICKS_")}
    assert env == {**others, **databricks_vars}
    assert c.host == given.get("host", ENV["DATABRICKS_HOST"])


def test_cli_exit_with_an_error_raises_with_its_stderr(monkeypatch):
    FakeCli(monkeypatch, lambda cmd: RuntimeError("boom"))
    with pytest.raises(CliCallError, match="boom"):
        CliDatabricksClient(cli_path="databricks").me()


@pytest.mark.parametrize(
    ("token", "sign_in"),
    [
        ("token-given", {"token": "token-given", "auth_type": "pat"}),
        # Without a token the SDK is left to sign in the way the profile says.
        (None, {}),
    ],
)
def test_sdk_config_gets_the_token_or_is_left_to_sign_in(monkeypatch, token, sign_in):
    monkeypatch.setattr(sdk_mod, "Config", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        sdk_mod, "WorkspaceClient", lambda config: SimpleNamespace(config=config)
    )

    client = DatabricksClient(**{**GIVEN, "token": token}, profile="staging")

    sent = dict(client.workspace.config)
    strategy = sent.pop("credentials_strategy", None)
    assert sent == {
        "http_timeout_seconds": 15,
        "retry_timeout_seconds": 10,
        "host": "https://dbc.example",
        "config_file": "databrickscfg",
        "profile": "staging",
        **sign_in,
    }
    assert isinstance(strategy, NoBrowserCredentials) is (token is None)


def test_sdk_reports_the_sign_in_its_config_settled_on(monkeypatch):
    config = SimpleNamespace(host=HOST, workspace_id=None, auth_type="pat")
    assert sdk_client(monkeypatch, config=config).auth_type == "pat"


@pytest.mark.parametrize("transport", ["sdk", "cli"])
def test_user_name_comes_without_what_a_terminal_would_obey(monkeypatch, transport):
    name = f"{CLEAR}{ME}"
    if transport == "sdk":
        user = SimpleNamespace(user_name=name)
        current_user = SimpleNamespace(me=lambda: user)
        client = sdk_client(monkeypatch, current_user=current_user)
    else:
        FakeCli(monkeypatch, lambda cmd: {"userName": name})
        client = CliDatabricksClient(cli_path="databricks")
    assert client.me() == ME


def test_sdk_refuses_the_sign_in_that_opens_a_browser():
    with pytest.raises(ValueError, match="databricks auth login") as excinfo:
        NoBrowserCredentials()(SimpleNamespace(auth_type="external-browser"))
    # The error banner shows a message up to its first full stop.
    assert ". " not in str(excinfo.value)


class _FakeSdk:
    """Stand-in for DatabricksClient: any method raises the error type set for it.

    every is the error type of every method without one of its own.
    """

    def __init__(self, every: type[Exception] | None = None, **errors: type[Exception]):
        self.every = every
        self.errors = errors
        self.calls: list[str] = []
        self.passed: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    @property
    def host(self) -> str:
        return "https://dbc.example"

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name.startswith("_"):
            raise AttributeError(name)
        return functools.partial(self._answer, name)

    def _answer(self, name: str, *args: Any, **kwargs: Any) -> Any:
        self.calls.append(name)
        self.passed.append((args, kwargs))
        error = self.errors.get(name, self.every)
        if error is not None:
            raise error(f"{name} failed")
        return ME if name == "me" else []


CLI_ANSWERS = {
    "current-user": {"userName": ME},
    "api": {
        "clusters": [
            {"cluster_id": "0512-abc", "state": "RUNNING", "cluster_source": "UI"}
        ]
    },
    "jobs": {"runs": [{"run_id": 884213, "state": {"life_cycle_state": "RUNNING"}}]},
}


@pytest.fixture
def cli_commands(monkeypatch) -> list[list[str]]:
    """Pretend the CLI is installed and record the commands it is asked to run."""
    commands: list[list[str]] = []

    def answer(cmd: list[str]) -> Any:
        commands.append(cmd[1:3])
        return CLI_ANSWERS[cmd[1]]

    FakeCli(monkeypatch, answer)
    monkeypatch.setattr(f"{AUTO}.is_cli_available", lambda *_: True)
    return commands


def _auto_over(
    monkeypatch, sdk: object, notified: list[str] | None = None
) -> AutoFallbackClient:
    """The auto client over sdk; a switch is told to notified, if given."""
    monkeypatch.setattr(f"{AUTO}.DatabricksClient", lambda **_kwargs: sdk)
    callback = None if notified is None else notified.append
    return AutoFallbackClient(on_transport_change=callback)


def _no_sdk(**_kwargs: Any) -> _FakeSdk:
    raise ValueError("default auth: cannot configure default credentials")


@pytest.mark.parametrize(
    ("errors", "sdk_calls"),
    [
        # No answer at all, so nothing to ask the workspace.
        ({"fetch_all_purpose_clusters": TimeoutError}, ["fetch_all_purpose_clusters"]),
        # The workspace refuses even to say who the user is.
        ({"every": PermissionDenied}, ["fetch_all_purpose_clusters", "me"]),
    ],
)
def test_auto_switches_to_cli_for_good_when_the_sdk_cannot_be_used(
    monkeypatch, cli_commands, errors, sdk_calls
):
    sdk = _FakeSdk(**errors)
    sdk.auth_type = "pat"
    notified: list[str] = []
    c = _auto_over(monkeypatch, sdk, notified)
    assert c.auth_type == "pat"

    assert [r.cluster_id for r in c.fetch_all_purpose_clusters()] == ["0512-abc"]
    assert c.me() == ME

    assert c.active_transport == "cli"
    # How the SDK signed in says nothing about the CLI.
    assert c.auth_type == ""
    assert sdk.calls == sdk_calls
    assert cli_commands == [["api", "get"], ["current-user", "me"]]
    assert notified == ["cli"]


def test_auto_permission_denied_on_one_resource_stays_on_sdk(monkeypatch, cli_commands):
    sdk = _FakeSdk(fetch_all_purpose_clusters=PermissionDenied)
    notified: list[str] = []
    c = _auto_over(monkeypatch, sdk, notified)

    with pytest.raises(PermissionDenied, match="fetch_all_purpose_clusters failed"):
        c.fetch_all_purpose_clusters()

    assert c.active_transport == "sdk"
    assert sdk.calls == ["fetch_all_purpose_clusters", "me"]

    assert c.fetch_active_runs() == []
    with pytest.raises(PermissionDenied):
        c.fetch_all_purpose_clusters()

    # The probe ran once: the second failure met an SDK already known to work.
    assert sdk.calls == [
        "fetch_all_purpose_clusters",
        "me",
        "fetch_active_runs",
        "fetch_all_purpose_clusters",
    ]
    assert c.active_transport == "sdk"
    assert notified == []
    assert cli_commands == []


@pytest.mark.parametrize(
    ("errors", "warm_up", "raised", "sdk_calls"),
    [
        # A timeout after an SDK success is no reason to leave the SDK.
        (
            {"fetch_all_purpose_clusters": TimeoutError},
            True,
            TimeoutError,
            ["me", "fetch_all_purpose_clusters"],
        ),
        # Nor is a bug, in the call or in the probe.
        (
            {"fetch_all_purpose_clusters": TypeError},
            False,
            TypeError,
            ["fetch_all_purpose_clusters"],
        ),
        (
            {"fetch_all_purpose_clusters": PermissionDenied, "me": TypeError},
            False,
            TypeError,
            ["fetch_all_purpose_clusters", "me"],
        ),
    ],
)
def test_auto_raises_and_stays_on_sdk(
    monkeypatch, cli_commands, errors, warm_up, raised, sdk_calls
):
    sdk = _FakeSdk(**errors)
    notified: list[str] = []
    c = _auto_over(monkeypatch, sdk, notified)

    if warm_up:
        assert c.me() == ME
    with pytest.raises(raised):
        c.fetch_all_purpose_clusters()

    assert c.active_transport == "sdk"
    assert sdk.calls == sdk_calls
    assert notified == []
    assert cli_commands == []


def test_auto_without_cli_raises_when_the_sdk_cannot_be_used(monkeypatch, cli_commands):
    c = _auto_over(monkeypatch, _FakeSdk(PermissionDenied))
    monkeypatch.setattr(f"{AUTO}.is_cli_available", lambda *_: False)

    with pytest.raises(CliNotFoundError, match="me failed"):
        c.me()


def test_auto_sdk_constructor_failure_starts_on_cli(monkeypatch, cli_commands, caplog):
    monkeypatch.setattr(f"{AUTO}.DatabricksClient", _no_sdk)
    notified: list[str] = []

    with caplog.at_level(logging.WARNING, logger=AUTO):
        c = AutoFallbackClient(**GIVEN, on_transport_change=notified.append)

    assert c.active_transport == "cli"
    assert c.host == "https://dbc.example"
    assert "cannot configure default credentials" in caplog.text
    assert c.me() == ME
    assert cli_commands == [["current-user", "me"]]
    # The caller learns of it from active_transport, never from the callback.
    assert notified == []


def test_auto_sdk_constructor_failure_without_cli_names_both_problems(
    monkeypatch, cli_commands
):
    monkeypatch.setattr(f"{AUTO}.DatabricksClient", _no_sdk)
    monkeypatch.setattr(f"{AUTO}.is_cli_available", lambda *_: False)

    with pytest.raises(CliNotFoundError) as excinfo:
        AutoFallbackClient(**GIVEN)

    message = str(excinfo.value)
    assert "cannot configure default credentials" in message
    assert "`databricks` CLI is not installed" in message
    assert isinstance(excinfo.value.__cause__, ValueError)
    assert cli_commands == []


def test_auto_sdk_constructor_failure_without_a_token_is_raised_as_it_is(
    monkeypatch, cli_commands
):
    monkeypatch.setattr(f"{AUTO}.DatabricksClient", _no_sdk)
    built: list[dict[str, Any]] = []
    monkeypatch.setattr(
        f"{AUTO}.CliDatabricksClient", lambda **kwargs: built.append(kwargs)
    )

    # A sign-in problem, which the CLI that is installed would hit as well.
    with pytest.raises(ValueError, match="cannot configure default credentials"):
        AutoFallbackClient(host="https://dbc.example", profile="staging")

    assert built == []


def _run_together(workers: int, work: Callable[[], object]) -> list[Exception]:
    """Run work on that many threads at once; return what they raised."""
    errors: list[Exception] = []

    def worker() -> None:
        try:
            work()
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return errors


def test_auto_concurrent_failures_switch_once_and_all_succeed_on_the_cli(
    monkeypatch, cli_commands
):
    notified: list[str] = []
    c = _auto_over(monkeypatch, _FakeSdk(PermissionDenied), notified)
    assert c.active_transport == "sdk"
    barrier = threading.Barrier(3)
    results: list[str] = []

    def call() -> None:
        barrier.wait()
        results.append(c.me())

    # None of them re-raises the SDK error.
    assert _run_together(3, call) == []
    assert results == [ME] * 3
    assert c.active_transport == "cli"
    assert notified == ["cli"]


def test_auto_concurrent_failures_on_one_resource_probe_once(monkeypatch, cli_commands):
    """Workers that fail together share one probe, and none of them switches."""
    workers = 4
    barrier = threading.Barrier(workers)

    class _GatedSdk(_FakeSdk):
        def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
            # Every worker is inside the SDK call before any of them fails.
            barrier.wait(timeout=5)
            return self._answer("fetch_all_purpose_clusters")

        def me(self) -> str:
            # Long enough for the other workers to reach the probe if they could.
            time.sleep(0.05)
            return self._answer("me")

    sdk = _GatedSdk(fetch_all_purpose_clusters=PermissionDenied)
    notified: list[str] = []
    c = _auto_over(monkeypatch, sdk, notified)

    errors = _run_together(workers, c.fetch_all_purpose_clusters)

    assert [type(e) for e in errors] == [PermissionDenied] * workers
    assert sdk.calls.count("me") == 1
    assert c.active_transport == "sdk"
    assert notified == []
    assert cli_commands == []


def test_auto_sdk_success_during_a_failing_probe_prevents_the_switch(
    monkeypatch, cli_commands
):
    probing = threading.Event()
    release = threading.Event()

    class _HeldProbeSdk(_FakeSdk):
        def me(self) -> str:
            probing.set()
            release.wait(timeout=5)
            return self._answer("me")

    sdk = _HeldProbeSdk(fetch_all_purpose_clusters=PermissionDenied, me=TimeoutError)
    notified: list[str] = []
    c = _auto_over(monkeypatch, sdk, notified)
    errors: list[Exception] = []

    def worker() -> None:
        try:
            c.fetch_all_purpose_clusters()
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    thread = threading.Thread(target=worker)
    thread.start()
    assert probing.wait(timeout=5)
    assert c.fetch_active_runs() == []
    release.set()
    thread.join()

    assert [type(e) for e in errors] == [PermissionDenied]
    assert c.active_transport == "sdk"
    assert notified == []
    assert cli_commands == []


PROTOCOL_METHODS = sorted(
    name
    for name, member in vars(Client).items()
    if inspect.isfunction(member) and not name.startswith("_")
)


def test_protocol_names_the_calls_the_app_makes():
    assert {
        "me",
        "fetch_all_purpose_clusters",
        "fetch_warehouses",
        "fetch_active_runs",
        "fetch_recent_runs",
        "fetch_run",
        "fetch_run_detail",
        "fetch_job_runs",
        "fetch_cluster_events",
    } <= set(PROTOCOL_METHODS)
    assert list(inspect.signature(Client.fetch_recent_runs).parameters) == [
        "self",
        "window_ms",
    ]
    clients = (DatabricksClient, CliDatabricksClient, AutoFallbackClient, DemoClient)
    for cls in (Client, *clients):
        assert isinstance(vars(cls)["host"], property), cls


# The stand-in of the app tests and the demo keep to the protocol as well.
@pytest.mark.parametrize(
    "cls", [DatabricksClient, CliDatabricksClient, StubClient, DemoClient]
)
@pytest.mark.parametrize("name", PROTOCOL_METHODS)
def test_clients_implement_the_protocol_methods(cls, name):
    method = getattr(cls, name)
    assert callable(method)
    assert inspect.signature(method) == inspect.signature(getattr(Client, name))


@pytest.mark.parametrize("name", PROTOCOL_METHODS)
def test_auto_forwards_every_protocol_method_with_its_arguments(
    monkeypatch, cli_commands, name
):
    sdk = _FakeSdk()
    c = _auto_over(monkeypatch, sdk)

    method = getattr(c, name)
    assert callable(method)
    # The double takes any arguments, so one call shape serves every method.
    method("0512-abc", limit=5)

    assert sdk.calls == [name]
    assert sdk.passed == [(("0512-abc",), {"limit": 5})]
    assert cli_commands == []


def test_auto_fetch_recent_runs_hands_the_window_to_either_transport(
    monkeypatch, cli_commands
):
    sdk = _FakeSdk(fetch_recent_runs=TimeoutError)
    # Switching needs no one to tell.
    c = _auto_over(monkeypatch, sdk)

    rows = c.fetch_recent_runs(DEFAULT_RUN_WINDOW_MS).rows

    assert [r.run_id for r in rows] == [884213]
    assert sdk.passed == [((DEFAULT_RUN_WINDOW_MS,), {})]
    assert cli_commands == [["jobs", "list-runs"]]


def test_auto_call_the_transport_lacks_raises_and_stays_on_sdk(
    monkeypatch, cli_commands
):
    notified: list[str] = []
    c = _auto_over(monkeypatch, SimpleNamespace(host="https://dbc.example"), notified)

    with pytest.raises(AttributeError, match="no_such_call"):
        c.no_such_call()

    assert c.active_transport == "sdk"
    assert notified == []
    assert cli_commands == []


def test_auto_property_that_fails_is_not_forwarded_as_a_call():
    # Without __init__ the host property has nothing to read.
    blank = AutoFallbackClient.__new__(AutoFallbackClient)

    with pytest.raises(AttributeError, match="host"):
        getattr(blank, "host")

    assert not hasattr(blank, "_active_name")


def test_auto_private_name_is_not_forwarded_so_the_client_can_be_copied(
    monkeypatch, cli_commands
):
    sdk = _FakeSdk()
    c = _auto_over(monkeypatch, sdk)

    for name in ("_missing", "__setstate__"):
        with pytest.raises(AttributeError, match=name):
            getattr(c, name)
        assert not hasattr(c, name)
    assert sdk.calls == []
    # copy probes the new, still empty instance for __setstate__.
    clone = copy.copy(c)

    assert clone.active_transport == "sdk"
    assert clone.me() == ME
    assert sdk.calls == ["me"]


DETAIL_RUN = {
    "run_id": 7,
    "job_id": 42,
    "run_type": "JOB_RUN",
    "state": {"life_cycle_state": "TERMINATED", "result_state": "FAILED"},
    "job_parameters": [{"name": "day", "value": "mon"}],
    "tasks": [
        {
            "task_key": "load",
            "run_id": 71,
            "state": {"life_cycle_state": "TERMINATED", "result_state": "FAILED"},
            "notebook_task": {"notebook_path": "/Workspace/Shared/etl/load"},
        }
    ],
}
DETAIL_OUTPUT = {"error": "ValueError: no rows", "error_trace": "Traceback"}
DETAIL_HISTORY = [{"run_id": 7, "job_id": 42}, {"run_id": 6, "job_id": 42}]


def test_both_transports_give_the_same_run_detail(monkeypatch):
    queries: list[dict[str, Any]] = []

    def list_runs(**query: Any) -> list[BaseRun]:
        queries.append(query)
        return [BaseRun.from_dict(run) for run in DETAIL_HISTORY]

    # Each answers one id only: the run, and the run of its failed task.
    jobs = SimpleNamespace(
        get_run=lambda run_id: Run.from_dict({7: DETAIL_RUN}[run_id]),
        get_run_output=lambda run_id: RunOutput.from_dict({71: DETAIL_OUTPUT}[run_id]),
        list_runs=list_runs,
    )
    answers = {
        "get-run": DETAIL_RUN,
        "get-run-output": DETAIL_OUTPUT,
        "list-runs": {"runs": DETAIL_HISTORY},
    }
    cli = FakeCli(monkeypatch, lambda cmd: answers[cmd[2]])

    from_sdk = sdk_client(monkeypatch, jobs=jobs).fetch_run_detail(7)
    from_cli = CliDatabricksClient(cli_path="databricks").fetch_run_detail(7)

    assert from_sdk is not None and from_sdk == from_cli
    assert [(t.code, t.error, t.trace) for t in from_sdk.tasks] == [
        ("/Workspace/Shared/etl/load", "ValueError: no rows", "Traceback")
    ]
    assert from_sdk.parameters == [("day", "mon")]
    assert [r.run_id for r in from_sdk.history] == [7, 6]
    assert queries == [{"job_id": 42, "limit": 10, "expand_tasks": False}]
    assert [" ".join(cmd[1:]) for cmd in cli.commands] == [
        "jobs get-run 7 --output json",
        "jobs get-run-output 71 --output json",
        "jobs list-runs --job-id 42 --limit 10 --output json",
    ]


def test_run_detail_stops_at_ten_runs_on_the_sdk_and_is_none_for_a_missing_run(
    monkeypatch,
):
    def get_run(run_id: int) -> Run:
        missing = {8: NotFound, 9: InvalidParameterValue}
        if run_id in missing:
            raise missing[run_id](f"no run {run_id}")
        return Run.from_dict({"run_id": run_id, "job_id": 42, "run_type": "JOB_RUN"})

    def list_runs(**query: Any) -> Iterator[BaseRun]:
        for n in range(HISTORY_RUNS):
            yield BaseRun.from_dict({"run_id": 100 - n})
        raise AssertionError("the history read past its ten runs")

    jobs = SimpleNamespace(get_run=get_run, list_runs=list_runs)
    client = sdk_client(monkeypatch, jobs=jobs)

    detail = client.fetch_run_detail(7)

    assert detail is not None and len(detail.history) == HISTORY_RUNS == 10
    assert client.fetch_run_detail(8) is None
    assert client.fetch_run_detail(9) is None
    # The CLI prints nothing for a run it does not find.
    FakeCli(monkeypatch, lambda cmd: None)
    assert CliDatabricksClient(cli_path="databricks").fetch_run_detail(8) is None
