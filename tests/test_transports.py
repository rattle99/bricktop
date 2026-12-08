"""Tests for the CLI transport and the auto-fallback wrapper."""

from __future__ import annotations

import copy
import functools
import inspect
import json
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from databricks.sdk.errors import PermissionDenied

from bricktop.services.auto import AutoFallbackClient
from bricktop.services.cli import CliDatabricksClient, CliNotFoundError
from bricktop.services.databricks import ClusterRow, DatabricksClient
from bricktop.services.protocol import Client

CLUSTER_JSON = {
    "clusters": [
        {
            "cluster_id": "0512-abc",
            "cluster_name": "eng-shared",
            "state": "RUNNING",
            # autoscale cluster: num_workers absent, real count comes from executors
            "executors": [{"node_id": "e1"}, {"node_id": "e2"}, {"node_id": "e3"}],
            "autoscale": {"min_workers": 2, "max_workers": 16},
            "spark_version": "14.3.x-scala2.12",
            "node_type_id": "i3.xlarge",
            "creator_user_name": "me@example.com",
            "start_time": 1_700_000_000_000,
            "last_restarted_time": 1_700_000_500_000,
            "cluster_source": "UI",
        },
        {
            "cluster_id": "0512-job",
            "cluster_name": "ephemeral",
            "state": "TERMINATED",
            "cluster_source": "JOB",  # filtered out
        },
    ]
}

RUNS_JSON = {
    "runs": [
        {
            "run_id": 884213,
            "job_id": 42,
            "run_name": "nightly-etl",
            "state": {"life_cycle_state": "RUNNING", "result_state": ""},
            "start_time": 1_700_000_000_000,
            "end_time": None,
            "setup_duration": 12_000,
            "execution_duration": 2_000_000,
            "cleanup_duration": 0,
            "cluster_instance": {"cluster_id": "0512-abc"},
            "trigger": "PERIODIC",
            "run_page_url": "https://example/run/884213",
            "creator_user_name": "me@example.com",
        }
    ]
}


def _fake_run(stdout: str, returncode: int = 0, stderr: str = ""):
    def _run(*args, **kwargs):
        return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)

    return _run


def test_cli_me_returns_userName():
    with patch.object(
        subprocess, "run", _fake_run(json.dumps({"userName": "me@example.com"}))
    ):
        c = CliDatabricksClient()
        assert c.me() == "me@example.com"


def test_cli_clusters_filters_to_all_purpose():
    fake = _fake_run(json.dumps(CLUSTER_JSON))
    with patch.object(subprocess, "run", fake):
        c = CliDatabricksClient()
        rows = c.fetch_all_purpose_clusters()
    assert len(rows) == 1
    r = rows[0]
    assert r.cluster_id == "0512-abc"
    assert r.state == "RUNNING"
    assert r.workers == 3  # derived from executors list, not num_workers
    assert r.min_workers == 2
    assert r.max_workers == 16
    assert r.source == "UI"


def test_cli_clusters_keep_last_activity_time():
    """The SDK model drops last_activity_time; the CLI path reads it from the JSON."""
    cluster = {**CLUSTER_JSON["clusters"][0], "last_activity_time": 1_700_000_900_000}
    fake = _fake_run(json.dumps({"clusters": [cluster]}))
    with patch.object(subprocess, "run", fake):
        rows = CliDatabricksClient().fetch_all_purpose_clusters()
    assert rows[0].last_activity_ms == 1_700_000_900_000
    assert rows[0].idle_seconds is not None


def test_uptime_uses_last_restarted_for_long_lived_clusters():
    """A cluster created a year ago but restarted today must report a small uptime."""
    import time as _time

    from bricktop.services.databricks import ClusterRow

    now_ms = int(_time.time() * 1000)
    year_ago_ms = now_ms - 365 * 86_400 * 1000
    minutes_ago_ms = now_ms - 10 * 60 * 1000

    row = ClusterRow(
        cluster_id="x",
        name="long-lived",
        state="RUNNING",
        workers=1,
        min_workers=None,
        max_workers=None,
        dbr="",
        node_type="",
        creator="",
        start_time_ms=year_ago_ms,
        last_restarted_ms=minutes_ago_ms,
        last_activity_ms=None,
        source="UI",
        raw=None,
    )
    # Uptime should be ~10 minutes (since the last restart), not ~365 days
    assert 9 * 60 <= row.uptime_seconds <= 11 * 60

    # And a freshly-created cluster (never restarted) still works
    row_fresh = ClusterRow(
        cluster_id="y",
        name="fresh",
        state="RUNNING",
        workers=1,
        min_workers=None,
        max_workers=None,
        dbr="",
        node_type="",
        creator="",
        start_time_ms=minutes_ago_ms,
        last_restarted_ms=None,
        last_activity_ms=None,
        source="UI",
        raw=None,
    )
    assert 9 * 60 <= row_fresh.uptime_seconds <= 11 * 60


def test_cli_runs_filters_by_creator():
    call_count = {"n": 0}

    def fake(*args, **kwargs):
        call_count["n"] += 1
        # First call: current-user me
        if call_count["n"] == 1:
            return SimpleNamespace(
                stdout=json.dumps({"userName": "me@example.com"}),
                stderr="",
                returncode=0,
            )
        # Every later call: jobs list-runs
        return SimpleNamespace(stdout=json.dumps(RUNS_JSON), stderr="", returncode=0)

    with patch.object(subprocess, "run", fake):
        c = CliDatabricksClient()
        runs = c.fetch_my_runs()
    assert len(runs) == 1
    assert runs[0].run_id == 884213
    assert runs[0].lifecycle_state == "RUNNING"
    assert runs[0].cluster_id == "0512-abc"
    assert runs[0].trigger == "PERIODIC"


def test_cli_propagates_nonzero_exit_as_runtime_error():
    fake = _fake_run("", returncode=1, stderr="boom")
    with patch.object(subprocess, "run", fake), pytest.raises(RuntimeError) as excinfo:
        CliDatabricksClient().me()
    assert "boom" in str(excinfo.value)


def _recording_run(calls: list[tuple[list[str], dict[str, str]]]):
    def _run(cmd, **kwargs):
        calls.append((cmd, kwargs["env"]))
        return SimpleNamespace(
            stdout=json.dumps({"userName": "me@example.com"}), stderr="", returncode=0
        )

    return _run


def _databricks_vars(env: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in env.items() if k.startswith("DATABRICKS_")}


def _set_databricks_env(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DATABRICKS_HOST", "https://dbc-env.example")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token-env")
    monkeypatch.setenv("DATABRICKS_CONFIG_PROFILE", "other")
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "env.cfg"))


@pytest.mark.parametrize("profile", ["staging", "DEFAULT"])
def test_cli_profile_hides_databricks_env_from_the_subprocess(
    monkeypatch, tmp_path, profile
):
    _set_databricks_env(monkeypatch, tmp_path)
    cfg_file = tmp_path / "databrickscfg"
    calls: list = []
    with patch.object(subprocess, "run", _recording_run(calls)):
        c = CliDatabricksClient(
            host="https://dbc.example",
            token="token-profile",
            config_file=cfg_file,
            profile=profile,
            cli_path="databricks",
        )
        assert c.me() == "me@example.com"

    cmd, env = calls[0]
    assert cmd == [
        "databricks",
        "current-user",
        "me",
        "--output",
        "json",
        "--profile",
        profile,
    ]
    assert _databricks_vars(env) == {"DATABRICKS_CONFIG_FILE": str(cfg_file)}
    assert "token-profile" not in env.values()
    assert env["PATH"] == os.environ["PATH"]
    assert c.host == "https://dbc.example"


def test_cli_profile_without_cfg_file_passes_no_databricks_variable(
    monkeypatch, tmp_path
):
    _set_databricks_env(monkeypatch, tmp_path)
    calls: list = []
    with patch.object(subprocess, "run", _recording_run(calls)):
        CliDatabricksClient(profile="staging", cli_path="databricks").me()

    cmd, env = calls[0]
    assert cmd[-2:] == ["--profile", "staging"]
    assert _databricks_vars(env) == {}


def test_cli_without_profile_keeps_env_and_injects_credentials(monkeypatch, tmp_path):
    _set_databricks_env(monkeypatch, tmp_path)
    cfg_file = tmp_path / "databrickscfg"
    calls: list = []
    with patch.object(subprocess, "run", _recording_run(calls)):
        c = CliDatabricksClient(
            host="https://dbc.example",
            token="token-given",
            config_file=cfg_file,
            cli_path="databricks",
        )
        c.me()
        CliDatabricksClient(cli_path="databricks").me()

    cmd, env = calls[0]
    assert cmd == ["databricks", "current-user", "me", "--output", "json"]
    assert _databricks_vars(env) == {
        "DATABRICKS_HOST": "https://dbc.example",
        "DATABRICKS_TOKEN": "token-given",
        "DATABRICKS_CONFIG_PROFILE": "other",
        "DATABRICKS_CONFIG_FILE": str(cfg_file),
    }
    assert c.host == "https://dbc.example"

    _, untouched = calls[1]
    assert _databricks_vars(untouched) == _databricks_vars(dict(os.environ))


class _FakeSdk:
    """Stand-in for DatabricksClient: any method raises the error type set for it.

    An error type given without a name applies to every other method.
    """

    def __init__(
        self, every: type[Exception] | None = None, /, **errors: type[Exception]
    ) -> None:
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
        return "me@example.com" if name == "me" else []


def _blocked_sdk(**_kwargs: Any) -> _FakeSdk:
    return _FakeSdk(PermissionDenied)


def test_auto_fallback_switches_to_cli_on_sdk_failure(monkeypatch):
    # Force the SDK transport in the wrapper to be the failing stub
    from bricktop.services import auto as auto_mod

    monkeypatch.setattr(auto_mod, "DatabricksClient", _blocked_sdk)

    fake = _fake_run(json.dumps({"userName": "me@example.com"}))
    notified: list[str] = []
    with (
        patch.object(subprocess, "run", fake),
        patch.object(auto_mod, "is_cli_available", lambda *_: True),
    ):
        c = AutoFallbackClient(on_transport_change=notified.append)
        assert c.active_transport == "sdk"
        assert c.me() == "me@example.com"
        assert c.active_transport == "cli"
    assert notified == ["cli"]


def test_auto_fallback_errors_when_no_cli_available(monkeypatch):
    from bricktop.services import auto as auto_mod

    monkeypatch.setattr(auto_mod, "DatabricksClient", _blocked_sdk)
    with (
        patch.object(auto_mod, "is_cli_available", lambda *_: False),
        pytest.raises(CliNotFoundError, match="me failed"),
    ):
        AutoFallbackClient().me()


def test_auto_fallback_concurrent_workers_all_succeed(monkeypatch):
    """All concurrent workers must end up using the CLI, none re-raising SDK error."""
    import threading

    from bricktop.services import auto as auto_mod

    monkeypatch.setattr(auto_mod, "DatabricksClient", _blocked_sdk)

    fake = _fake_run(json.dumps({"userName": "me@example.com"}))
    with (
        patch.object(subprocess, "run", fake),
        patch.object(auto_mod, "is_cli_available", lambda *_: True),
    ):
        c = AutoFallbackClient()
        results: list = []
        errors: list = []
        barrier = threading.Barrier(3)

        def worker() -> None:
            barrier.wait()
            try:
                results.append(c.me())
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    assert errors == [], f"workers raised: {errors}"
    assert results == ["me@example.com"] * 3
    assert c.active_transport == "cli"


AUTO = "bricktop.services.auto"

CLI_ANSWERS = {
    "current-user": {"userName": "me@example.com"},
    "clusters": CLUSTER_JSON,
    "jobs": RUNS_JSON,
}


def _no_sdk(**_kwargs: Any) -> _FakeSdk:
    raise ValueError("default auth: cannot configure default credentials")


@pytest.fixture
def cli_commands(monkeypatch) -> list[list[str]]:
    """Pretend the CLI is installed and record the commands it is asked to run."""
    commands: list[list[str]] = []

    def run(cmd: list[str], **_kwargs: Any) -> SimpleNamespace:
        commands.append(cmd[1:3])
        return SimpleNamespace(
            stdout=json.dumps(CLI_ANSWERS[cmd[1]]), stderr="", returncode=0
        )

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(f"{AUTO}.is_cli_available", lambda *_: True)
    return commands


def _auto_over(monkeypatch, sdk: _FakeSdk, notified: list[str]) -> AutoFallbackClient:
    monkeypatch.setattr(f"{AUTO}.DatabricksClient", lambda **_kwargs: sdk)
    return AutoFallbackClient(on_transport_change=notified.append)


def test_auto_permission_denied_on_one_resource_stays_on_sdk(monkeypatch, cli_commands):
    sdk = _FakeSdk(fetch_all_purpose_clusters=PermissionDenied)
    notified: list[str] = []
    c = _auto_over(monkeypatch, sdk, notified)

    with pytest.raises(PermissionDenied, match="fetch_all_purpose_clusters failed"):
        c.fetch_all_purpose_clusters()

    assert c.active_transport == "sdk"
    assert sdk.calls == ["fetch_all_purpose_clusters", "me"]

    assert c.fetch_my_runs() == []
    with pytest.raises(PermissionDenied):
        c.fetch_all_purpose_clusters()

    # The probe ran once: the second failure met an SDK already known to work.
    assert sdk.calls == [
        "fetch_all_purpose_clusters",
        "me",
        "fetch_my_runs",
        "fetch_all_purpose_clusters",
    ]
    assert c.active_transport == "sdk"
    assert notified == []
    assert cli_commands == []


def test_auto_permission_denied_on_every_call_switches_to_cli(
    monkeypatch, cli_commands
):
    sdk = _FakeSdk(PermissionDenied)
    notified: list[str] = []
    c = _auto_over(monkeypatch, sdk, notified)

    rows = c.fetch_all_purpose_clusters()

    assert [r.cluster_id for r in rows] == ["0512-abc"]
    assert c.active_transport == "cli"
    assert sdk.calls == ["fetch_all_purpose_clusters", "me"]

    assert c.me() == "me@example.com"
    assert sdk.calls == ["fetch_all_purpose_clusters", "me"]
    assert cli_commands == [["clusters", "list"], ["current-user", "me"]]
    assert notified == ["cli"]


def test_auto_timeout_on_first_call_switches_without_a_probe(monkeypatch, cli_commands):
    sdk = _FakeSdk(fetch_all_purpose_clusters=TimeoutError)
    notified: list[str] = []
    c = _auto_over(monkeypatch, sdk, notified)

    rows = c.fetch_all_purpose_clusters()

    assert [r.cluster_id for r in rows] == ["0512-abc"]
    assert c.active_transport == "cli"
    assert sdk.calls == ["fetch_all_purpose_clusters"]
    assert notified == ["cli"]


def test_auto_timeout_after_an_sdk_success_raises_and_stays_on_sdk(
    monkeypatch, cli_commands
):
    sdk = _FakeSdk(fetch_all_purpose_clusters=TimeoutError)
    notified: list[str] = []
    c = _auto_over(monkeypatch, sdk, notified)

    assert c.me() == "me@example.com"
    with pytest.raises(TimeoutError):
        c.fetch_all_purpose_clusters()

    assert c.active_transport == "sdk"
    assert sdk.calls == ["me", "fetch_all_purpose_clusters"]
    assert notified == []
    assert cli_commands == []


@pytest.mark.parametrize(
    ("errors", "sdk_calls"),
    [
        (
            {"fetch_all_purpose_clusters": TypeError},
            ["fetch_all_purpose_clusters"],
        ),
        # A bug met while probing is no reason to switch either.
        (
            {"fetch_all_purpose_clusters": PermissionDenied, "me": TypeError},
            ["fetch_all_purpose_clusters", "me"],
        ),
    ],
)
def test_auto_bug_in_the_sdk_path_raises_and_stays_on_sdk(
    monkeypatch, cli_commands, errors, sdk_calls
):
    sdk = _FakeSdk(**errors)
    notified: list[str] = []
    c = _auto_over(monkeypatch, sdk, notified)

    with pytest.raises(TypeError):
        c.fetch_all_purpose_clusters()

    assert c.active_transport == "sdk"
    assert sdk.calls == sdk_calls
    assert notified == []
    assert cli_commands == []


def test_auto_sdk_constructor_failure_starts_on_cli(monkeypatch, cli_commands, caplog):
    monkeypatch.setattr(f"{AUTO}.DatabricksClient", _no_sdk)
    notified: list[str] = []

    with caplog.at_level(logging.WARNING, logger=AUTO):
        c = AutoFallbackClient(
            host="https://dbc.example", on_transport_change=notified.append
        )

    assert c.active_transport == "cli"
    assert c.host == "https://dbc.example"
    assert "cannot configure default credentials" in caplog.text
    assert c.me() == "me@example.com"
    assert cli_commands == [["current-user", "me"]]
    # The caller learns of it from active_transport, never from the callback.
    assert notified == []


def test_auto_sdk_constructor_failure_without_cli_names_both_problems(
    monkeypatch, cli_commands
):
    monkeypatch.setattr(f"{AUTO}.DatabricksClient", _no_sdk)
    monkeypatch.setattr(f"{AUTO}.is_cli_available", lambda *_: False)

    with pytest.raises(CliNotFoundError) as excinfo:
        AutoFallbackClient()

    message = str(excinfo.value)
    assert "cannot configure default credentials" in message
    assert "`databricks` CLI is not installed" in message
    assert isinstance(excinfo.value.__cause__, ValueError)
    assert cli_commands == []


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
    errors: list[Exception] = []

    def worker() -> None:
        try:
            c.fetch_all_purpose_clusters()
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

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
    assert c.fetch_my_runs() == []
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
        "fetch_my_runs",
        "fetch_cluster_events",
    } <= set(PROTOCOL_METHODS)
    assert isinstance(vars(Client)["host"], property)


@pytest.mark.parametrize("cls", [DatabricksClient, CliDatabricksClient])
@pytest.mark.parametrize("name", PROTOCOL_METHODS)
def test_transport_classes_implement_the_protocol_methods(cls, name):
    method = getattr(cls, name)
    assert callable(method)
    assert inspect.signature(method) == inspect.signature(getattr(Client, name))


@pytest.mark.parametrize(
    "cls", [DatabricksClient, CliDatabricksClient, AutoFallbackClient]
)
def test_host_is_a_property_on_every_client(cls):
    assert isinstance(vars(cls)["host"], property)


@pytest.mark.parametrize("name", PROTOCOL_METHODS)
def test_auto_forwards_every_protocol_method_with_its_arguments(
    monkeypatch, cli_commands, name
):
    sdk = _FakeSdk()
    c = _auto_over(monkeypatch, sdk, [])

    method = getattr(c, name)
    assert callable(method)
    # The double takes any arguments, so one call shape serves every method.
    method("0512-abc", limit=5)

    assert sdk.calls == [name]
    assert sdk.passed == [(("0512-abc",), {"limit": 5})]
    assert cli_commands == []


def test_auto_fetch_my_runs_takes_no_arguments_on_either_transport(
    monkeypatch, cli_commands
):
    sdk = _FakeSdk(fetch_my_runs=TimeoutError)
    c = _auto_over(monkeypatch, sdk, [])

    rows = c.fetch_my_runs()

    assert [r.run_id for r in rows] == [884213]
    assert sdk.passed == [((), {})]
    assert cli_commands == [
        ["current-user", "me"],
        ["jobs", "list-runs"],
        ["jobs", "list-runs"],
    ]


def test_auto_call_the_transport_lacks_raises_and_stays_on_sdk(
    monkeypatch, cli_commands
):
    sdk = SimpleNamespace(host="https://dbc.example")
    notified: list[str] = []
    c = _auto_over(monkeypatch, sdk, notified)

    with pytest.raises(AttributeError, match="no_such_call"):
        c.no_such_call()

    assert c.active_transport == "sdk"
    assert notified == []
    assert cli_commands == []


@pytest.mark.parametrize("name", ["_missing", "__setstate__"])
def test_auto_private_attribute_is_not_forwarded(monkeypatch, cli_commands, name):
    sdk = _FakeSdk()
    c = _auto_over(monkeypatch, sdk, [])

    with pytest.raises(AttributeError, match=name):
        getattr(c, name)

    assert not hasattr(c, name)
    assert sdk.calls == []


def test_auto_property_that_fails_is_not_forwarded_as_a_call():
    # Without __init__ the host property has nothing to read.
    blank = AutoFallbackClient.__new__(AutoFallbackClient)

    with pytest.raises(AttributeError, match="host"):
        getattr(blank, "host")

    assert not hasattr(blank, "_active_name")


def test_auto_client_can_be_copied(monkeypatch, cli_commands):
    sdk = _FakeSdk()
    c = _auto_over(monkeypatch, sdk, [])

    # copy probes the new, still empty instance for __setstate__.
    clone = copy.copy(c)

    assert clone.active_transport == "sdk"
    assert clone.me() == "me@example.com"
    assert sdk.calls == ["me"]
