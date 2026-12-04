"""Tests for the CLI transport and the auto-fallback wrapper."""

from __future__ import annotations

import json
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from bricktop.services.auto import AutoFallbackClient
from bricktop.services.cli import CliDatabricksClient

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
        # Second call: jobs list-runs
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


class _BoomSdk:
    def __init__(self, **_kw):
        pass

    @property
    def host(self) -> str:
        return ""

    def me(self) -> str:
        raise RuntimeError("ip blocked")

    def fetch_all_purpose_clusters(self):
        raise RuntimeError("ip blocked")

    def fetch_my_runs(self, limit=50):
        raise RuntimeError("ip blocked")

    def fetch_cluster_events(self, cluster_id, limit=20):
        raise RuntimeError("ip blocked")


def test_auto_fallback_switches_to_cli_on_sdk_failure(monkeypatch):
    # Force the SDK transport in the wrapper to be the boom-stub
    from bricktop.services import auto as auto_mod

    monkeypatch.setattr(auto_mod, "DatabricksClient", _BoomSdk)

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

    monkeypatch.setattr(auto_mod, "DatabricksClient", _BoomSdk)
    with (
        patch.object(auto_mod, "is_cli_available", lambda *_: False),
        pytest.raises(Exception),
    ):
        AutoFallbackClient().me()


def test_auto_fallback_concurrent_workers_all_succeed(monkeypatch):
    """All concurrent workers must end up using the CLI, none re-raising SDK error."""
    import threading

    from bricktop.services import auto as auto_mod

    monkeypatch.setattr(auto_mod, "DatabricksClient", _BoomSdk)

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
