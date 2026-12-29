"""Tests for the row mappers shared by the SDK and CLI transports."""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from databricks.sdk.service.compute import ClusterDetails, ClusterEvent, EventDetails
from databricks.sdk.service.jobs import BaseRun
from databricks.sdk.service.sql import EndpointInfo

from bricktop.services.cli import CliDatabricksClient
from bricktop.services.databricks import (
    ClusterEventRow,
    cluster_row_from_json,
    format_event_details,
    to_cluster_row,
    to_event_row,
    to_run_row,
    to_warehouse_row,
)
from bricktop.services.runs import DEFAULT_RUN_WINDOW_MS
from bricktop.services.sdk import DatabricksClient
from bricktop.services.text import UNNAMED
from tests.helpers import CLEAR, ME, FakeCli, sdk_client

CLUSTER = {
    "cluster_id": "0512-abc",
    "cluster_name": "eng-shared",
    "state": "RUNNING",
    # autoscale cluster: num_workers absent, real count comes from executors
    "executors": [{"node_id": "e1"}, {"node_id": "e2"}, {"node_id": "e3"}],
    "autoscale": {"min_workers": 2, "max_workers": 16},
    "spark_version": "14.3.x-scala2.12",
    "node_type_id": "i3.xlarge",
    "creator_user_name": ME,
    "start_time": 1_700_000_000_000,
    "last_restarted_time": 1_700_000_500_000,
    # The SDK's ClusterDetails has no such field, so only the JSON carries it.
    "last_activity_time": 1_700_000_900_000,
    "cluster_source": "UI",
}

RUN = {
    "run_id": 884213,
    "job_id": 42,
    "run_name": "nightly-etl",
    "state": {"life_cycle_state": "TERMINATED", "result_state": "FAILED"},
    "start_time": 1_700_000_000_000,
    "end_time": 1_700_002_100_000,
    "setup_duration": 12_000,
    "execution_duration": 2_000_000,
    "cleanup_duration": 500,
    "cluster_instance": {"cluster_id": "0512-abc"},
    "trigger": "PERIODIC",
    "run_page_url": "https://dbc.example/#job/42/run/884213",
    "creator_user_name": ME,
    "run_type": "JOB_RUN",
}

EVENT = {
    "cluster_id": "0512-abc",
    "timestamp": 1_700_000_600_000,
    "type": "RUNNING",
    "details": {
        "cause": "AUTOSCALE",
        "current_num_workers": 2,
        "target_num_workers": 4,
        "user": ME,
    },
}

WAREHOUSE = {
    "id": "3f1c9a7be2d40586",
    "name": "reporting",
    "state": "RUNNING",
    "cluster_size": "Small",
    "num_clusters": 1,
    "min_num_clusters": 1,
    "max_num_clusters": 2,
    "auto_stop_mins": 10,
    "creator_name": ME,
    "warehouse_type": "PRO",
    "enable_serverless_compute": True,
    "num_active_sessions": 3,
    "health": {
        "status": "DEGRADED",
        "summary": "Slow to\nscale up",
        "details": "No instances left",
    },
    "tags": {
        "custom_tags": [
            {"key": "team", "value": "data"},
            {"key": "env", "value": "dev"},
        ]
    },
}

# The CLI prints either a bare list or a dict with the list under this key.
WRAPPER_KEYS = {
    "jobs list-runs": "runs",
    "clusters events": "events",
}


def _cli_client(
    monkeypatch,
    wrapped: bool = True,
    clusters: list[dict[str, Any]] | None = None,
    runs: list[dict[str, Any]] | None = None,
) -> CliDatabricksClient:
    """A CLI client whose subprocess prints the fixtures."""
    answers: dict[str, Any] = {
        "jobs list-runs": [RUN] if runs is None else runs,
        "clusters events": [EVENT],
    }
    if wrapped:
        answers = {cmd: {WRAPPER_KEYS[cmd]: rows} for cmd, rows in answers.items()}
    # `api get` prints the raw API response, which always wraps the list.
    answers["api get"] = {"clusters": [CLUSTER] if clusters is None else clusters}
    # The CLI pages through the warehouses itself and prints a bare list.
    answers["warehouses list"] = [WAREHOUSE]
    FakeCli(monkeypatch, lambda cmd: answers[" ".join(cmd[1:3])])
    return CliDatabricksClient(cli_path="databricks")


def _sdk_client(
    monkeypatch,
    clusters: list[dict[str, Any]] | None = None,
    runs: list[dict[str, Any]] | None = None,
) -> DatabricksClient:
    """A DatabricksClient over a fake workspace that serves the fixtures."""
    clusters = [CLUSTER] if clusters is None else clusters
    runs = [RUN] if runs is None else runs
    return sdk_client(
        monkeypatch,
        api_client=SimpleNamespace(do=lambda *_a, **_kw: {"clusters": clusters}),
        clusters=SimpleNamespace(
            events=lambda cluster_id, limit: iter([ClusterEvent.from_dict(EVENT)]),
        ),
        jobs=SimpleNamespace(
            list_runs=lambda **_kwargs: iter(BaseRun.from_dict(r) for r in runs),
        ),
        warehouses=SimpleNamespace(
            list=lambda: iter([EndpointInfo.from_dict(WAREHOUSE)]),
        ),
    )


def _fields(row: Any) -> dict[str, Any]:
    return {
        f.name: getattr(row, f.name) for f in dataclasses.fields(row) if f.name != "raw"
    }


# The row CLUSTER maps to.
CLUSTER_ROW = {
    "cluster_id": "0512-abc",
    "name": "eng-shared",
    "state": "RUNNING",
    "workers": 3,
    "min_workers": 2,
    "max_workers": 16,
    "dbr": "14.3.x-scala2.12",
    "node_type": "i3.xlarge",
    "creator": ME,
    "start_time_ms": 1_700_000_000_000,
    "last_restarted_ms": 1_700_000_500_000,
    "last_activity_ms": 1_700_000_900_000,
    "source": "UI",
    "state_message": "",
    "termination_code": "",
    "termination_type": "",
    "autotermination_minutes": None,
    "custom_tags": (),
}


@pytest.mark.parametrize("wrapped", [True, False])
def test_run_row_is_the_same_on_both_transports(monkeypatch, wrapped):
    window_ms = DEFAULT_RUN_WINDOW_MS
    cli_rows = _cli_client(monkeypatch, wrapped).fetch_recent_runs(window_ms).rows
    sdk_rows = _sdk_client(monkeypatch).fetch_recent_runs(window_ms).rows
    mapped = to_run_row(BaseRun.from_dict(RUN))

    assert [_fields(r) for r in cli_rows] == [_fields(mapped)]
    assert [_fields(r) for r in sdk_rows] == [_fields(mapped)]
    assert _fields(mapped) == {
        "run_id": 884213,
        "job_id": 42,
        "run_name": "nightly-etl",
        "lifecycle_state": "TERMINATED",
        "result_state": "FAILED",
        "start_time_ms": 1_700_000_000_000,
        "end_time_ms": 1_700_002_100_000,
        "setup_ms": 12_000,
        "execution_ms": 2_000_000,
        "cleanup_ms": 500,
        "cluster_id": "0512-abc",
        "trigger": "PERIODIC",
        "run_page_url": "https://dbc.example/#job/42/run/884213",
        "creator": ME,
        "state_message": "",
        "queue_reason": "",
        "termination_code": "",
        "termination_message": "",
        "run_type": "JOB_RUN",
        "usual_seconds": None,
    }


def test_job_runs_are_the_same_on_both_transports(monkeypatch):
    runs = [{**RUN, "run_id": run_id} for run_id in (3, 2, 1)]
    queries: list[dict[str, Any]] = []

    def list_runs(**query: Any) -> Iterator[BaseRun]:
        queries.append(query)
        return (BaseRun.from_dict(r) for r in runs)

    cli = FakeCli(monkeypatch, lambda cmd: runs)
    jobs = SimpleNamespace(list_runs=list_runs)

    cli_rows = CliDatabricksClient(cli_path="databricks").fetch_job_runs(42, 2)
    sdk_rows = sdk_client(monkeypatch, jobs=jobs).fetch_job_runs(42, 2)

    assert cli_rows == sdk_rows == [to_run_row(BaseRun.from_dict(r)) for r in runs[:2]]
    assert [" ".join(cmd[1:]) for cmd in cli.commands] == [
        "jobs list-runs --job-id 42 --completed-only --limit 2 --output json"
    ]
    assert queries == [
        {"job_id": 42, "completed_only": True, "limit": 2, "expand_tasks": False}
    ]


def test_run_time_of_zero_is_unknown():
    row = to_run_row(BaseRun.from_dict({**RUN, "start_time": 0, "end_time": 0}))

    assert (row.start_time_ms, row.end_time_ms, row.duration_seconds) == (None,) * 3


LAUNCH_FAILURE = "Cluster terminated. Reason: Cloud provider launch failure"


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, {}),
        (
            {
                "state": "TERMINATED",
                "state_message": LAUNCH_FAILURE,
                "termination_reason": {
                    "code": "CLOUD_PROVIDER_LAUNCH_FAILURE",
                    "type": "CLOUD_FAILURE",
                    "parameters": {"aws_api_error_code": "Unsupported"},
                },
            },
            {
                "state": "TERMINATED",
                "state_message": LAUNCH_FAILURE,
                "termination_code": "CLOUD_PROVIDER_LAUNCH_FAILURE",
                "termination_type": "CLOUD_FAILURE",
            },
        ),
        (
            {
                "state": "TERMINATED",
                "termination_reason": {"code": "INACTIVITY", "type": "SUCCESS"},
            },
            {
                "state": "TERMINATED",
                "termination_code": "INACTIVITY",
                "termination_type": "SUCCESS",
            },
        ),
        (
            {"state": "PENDING", "state_message": "Finding instances"},
            {"state": "PENDING", "state_message": "Finding instances"},
        ),
        ({"termination_reason": {"code": "NOT_A_CODE", "type": "NOT_A_TYPE"}}, {}),
        (
            {"termination_reason": {"code": "USER_REQUEST"}},
            {"termination_code": "USER_REQUEST"},
        ),
        (
            {"termination_reason": {"type": "CLIENT_ERROR"}},
            {"termination_type": "CLIENT_ERROR"},
        ),
        ({"termination_reason": {}}, {}),
        ({"state": "NOT_A_STATE"}, {"state": "UNKNOWN"}),
        ({"autotermination_minutes": 60}, {"autotermination_minutes": 60}),
        # Zero is how a cluster says that auto-stop is off; it is not "unset".
        ({"autotermination_minutes": 0}, {"autotermination_minutes": 0}),
        ({"last_activity_time": None}, {"last_activity_ms": None}),
        (
            {"custom_tags": {"team": "data", "env": "dev"}},
            {"custom_tags": (("env", "dev"), ("team", "data"))},
        ),
    ],
)
def test_cluster_fields_reach_the_row_on_both_transports(monkeypatch, fields, expected):
    cluster = {**CLUSTER, **fields}

    cli_rows = _cli_client(monkeypatch, clusters=[cluster]).fetch_all_purpose_clusters()
    sdk_rows = _sdk_client(monkeypatch, clusters=[cluster]).fetch_all_purpose_clusters()
    mapped = cluster_row_from_json(cluster)

    assert [_fields(r) for r in cli_rows] == [_fields(mapped)]
    assert [_fields(r) for r in sdk_rows] == [_fields(mapped)]
    assert _fields(mapped) == {**CLUSTER_ROW, **expected}


def test_warehouse_row_is_the_same_on_both_transports(monkeypatch):
    cli_rows = _cli_client(monkeypatch).fetch_warehouses()
    sdk_rows = _sdk_client(monkeypatch).fetch_warehouses()

    assert cli_rows == sdk_rows
    assert [_fields(r) for r in sdk_rows] == [
        {
            "warehouse_id": "3f1c9a7be2d40586",
            "name": "reporting",
            "state": "RUNNING",
            "size": "Small",
            "clusters": 1,
            "min_clusters": 1,
            "max_clusters": 2,
            "auto_stop_minutes": 10,
            "creator": ME,
            "warehouse_type": "PRO",
            "serverless": True,
            "sessions": 3,
            "health": "DEGRADED",
            "health_message": "Slow to scale up",
            "custom_tags": (("env", "dev"), ("team", "data")),
        }
    ]


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        (
            {},
            {"name": UNNAMED, "state": "UNKNOWN", "clusters": 0, "is_alive": False},
        ),
        (
            {"state": "RUNNING", "auto_stop_mins": 10},
            {"is_alive": True, "auto_stop_seconds": 600, "idle_level": ""},
        ),
        # Auto-stop is off when it is zero or missing.
        (
            {"state": "RUNNING", "auto_stop_mins": 0},
            {"is_alive": True, "auto_stop_seconds": None, "idle_level": "warn"},
        ),
        ({"state": "RUNNING"}, {"auto_stop_seconds": None, "idle_level": "warn"}),
        (
            {"state": "STOPPED", "auto_stop_mins": 0},
            {"is_alive": False, "auto_stop_seconds": None, "idle_level": ""},
        ),
        ({"state": "STARTING"}, {"is_alive": False, "idle_level": ""}),
        (
            {"health": {"status": "DEGRADED", "message": "Slow", "details": "Why"}},
            {"reason": "Slow"},
        ),
        ({"health": {"status": "FAILED", "details": "Why"}}, {"reason": "Why"}),
        ({"health": {"status": "HEALTHY", "details": "Why"}}, {"reason": ""}),
        # The listing of the CLI can carry the details without a status.
        ({"health": {"details": "Why"}}, {"health_message": "Why", "reason": ""}),
    ],
)
def test_warehouse_state_auto_stop_and_health(fields, expected):
    row = to_warehouse_row(EndpointInfo.from_dict(fields))

    assert {name: getattr(row, name) for name in expected} == expected


WORKLOAD_FAILED = "Workload failed, see run output for details"
QUEUED_BY_STATE = "Queued due to reaching maximum concurrent runs of 1."
QUEUED_BY_STATUS = "The run was queued: the job has 1 active run."


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        (
            {
                "state": {
                    "life_cycle_state": "TERMINATED",
                    "result_state": "FAILED",
                    "state_message": WORKLOAD_FAILED,
                },
                "status": {
                    "state": "TERMINATED",
                    "termination_details": {
                        "code": "RUN_EXECUTION_ERROR",
                        "type": "CLIENT_ERROR",
                        "message": "Task etl failed",
                    },
                },
            },
            {
                "state_message": WORKLOAD_FAILED,
                "termination_code": "RUN_EXECUTION_ERROR",
                "termination_message": "Task etl failed",
            },
        ),
        (
            {
                "state": {
                    "life_cycle_state": "QUEUED",
                    "queue_reason": QUEUED_BY_STATE,
                },
                "status": {
                    "state": "QUEUED",
                    "queue_details": {
                        "code": "MAX_CONCURRENT_RUNS_REACHED",
                        "message": QUEUED_BY_STATUS,
                    },
                },
            },
            {"queue_reason": QUEUED_BY_STATE},
        ),
        (
            {
                "state": {"life_cycle_state": "QUEUED"},
                "status": {
                    "queue_details": {
                        "code": "MAX_CONCURRENT_RUNS_REACHED",
                        "message": QUEUED_BY_STATUS,
                    },
                },
            },
            {"queue_reason": QUEUED_BY_STATUS},
        ),
        (
            {
                "state": {"life_cycle_state": "QUEUED", "queue_reason": ""},
                "status": {"queue_details": {"code": "ACTIVE_RUNS_LIMIT_REACHED"}},
            },
            {"queue_reason": "ACTIVE_RUNS_LIMIT_REACHED"},
        ),
        (
            {
                "state": {"life_cycle_state": "QUEUED"},
                "status": {"queue_details": {"code": "NOT_A_CODE"}},
            },
            {},
        ),
        (
            {
                "status": {
                    "termination_details": {
                        "code": "NOT_A_CODE",
                        "type": "NOT_A_TYPE",
                        "message": "Task etl failed",
                    },
                },
            },
            {"termination_message": "Task etl failed"},
        ),
        (
            {"status": {"termination_details": {"code": "DRIVER_ERROR"}}},
            {"termination_code": "DRIVER_ERROR"},
        ),
        ({"status": {"state": "TERMINATED"}}, {}),
        ({"state": None}, {}),
    ],
)
def test_run_state_message_queue_reason_and_status_reach_the_row(
    monkeypatch, fields, expected
):
    run = {**RUN, **fields}
    window_ms = DEFAULT_RUN_WINDOW_MS

    cli_rows = _cli_client(monkeypatch, runs=[run]).fetch_recent_runs(window_ms).rows
    sdk_rows = _sdk_client(monkeypatch, runs=[run]).fetch_recent_runs(window_ms).rows
    mapped = to_run_row(BaseRun.from_dict(run))

    assert [_fields(r) for r in cli_rows] == [_fields(mapped)]
    assert [_fields(r) for r in sdk_rows] == [_fields(mapped)]
    said = ("state_message", "queue_reason", "termination_code", "termination_message")
    assert {name: getattr(mapped, name) for name in said} == {
        **dict.fromkeys(said, ""),
        **expected,
    }


@pytest.mark.parametrize("wrapped", [True, False])
def test_event_row_is_the_same_on_both_transports(monkeypatch, wrapped):
    cli_rows = _cli_client(monkeypatch, wrapped).fetch_cluster_events("0512-abc")
    sdk_rows = _sdk_client(monkeypatch).fetch_cluster_events("0512-abc")
    mapped = to_event_row(ClusterEvent.from_dict(EVENT), "0512-abc")

    assert cli_rows == [mapped]
    assert sdk_rows == [mapped]
    assert mapped == ClusterEventRow(
        timestamp_ms=1_700_000_600_000,
        type="RUNNING",
        details=f"AUTOSCALE, workers 2->4, by {ME}",
        cluster_id="0512-abc",
    )


@pytest.mark.parametrize(
    ("to_row", "item", "expected"),
    [
        (
            to_cluster_row,
            ClusterDetails.from_dict(
                {
                    **CLUSTER,
                    "cluster_name": f"eng-{CLEAR}shared",
                    "creator_user_name": f"{CLEAR}{ME}",
                    "state_message": "Finding\x1b]0;x\x07\ninstances",
                    "custom_tags": {"team": f"data{CLEAR}"},
                }
            ),
            {
                "name": "eng-shared",
                "creator": ME,
                "state_message": "Finding\ninstances",
                "custom_tags": (("team", "data"),),
            },
        ),
        # Nothing to drop.
        (
            to_cluster_row,
            ClusterDetails.from_dict({**CLUSTER, "state_message": "Finding\tit\n"}),
            {"name": "eng-shared", "creator": ME, "state_message": "Finding\tit\n"},
        ),
        # A name that is only an escape sequence is no name.
        (
            to_cluster_row,
            ClusterDetails.from_dict({**CLUSTER, "cluster_name": CLEAR}),
            {"name": UNNAMED},
        ),
        (
            to_run_row,
            BaseRun.from_dict(
                {
                    **RUN,
                    "run_name": f"nightly{CLEAR}-etl",
                    "creator_user_name": f"{CLEAR}{ME}",
                    "state": {"state_message": f"Workload {CLEAR}failed"},
                    "status": {
                        "termination_details": {"message": f"{CLEAR}Task failed"}
                    },
                }
            ),
            {
                "run_name": "nightly-etl",
                "creator": ME,
                "state_message": "Workload failed",
                "termination_message": "Task failed",
            },
        ),
        (
            to_warehouse_row,
            EndpointInfo.from_dict(
                {**WAREHOUSE, "name": CLEAR, "creator_name": f"{CLEAR}{ME}"}
            ),
            {"name": UNNAMED, "creator": ME},
        ),
        (
            functools.partial(to_event_row, cluster_id="0512-abc"),
            ClusterEvent.from_dict(
                {**EVENT, "details": {**EVENT["details"], "user": f"{CLEAR}{ME}"}}
            ),
            {"details": f"AUTOSCALE, workers 2->4, by {ME}"},
        ),
    ],
)
def test_row_text_comes_without_what_a_terminal_would_obey(to_row, item, expected):
    row = to_row(item)

    assert {name: getattr(row, name) for name in expected} == expected
    # An event row keeps no SDK object.
    assert getattr(row, "raw", item) is item


def test_event_row_without_a_known_type_details_or_timestamp():
    event = ClusterEvent.from_dict({"cluster_id": "0512-abc", "type": "NOT_A_TYPE"})

    # The cluster id is the one that was asked for, not the one in the payload.
    assert to_event_row(event, "0512-def") == ClusterEventRow(
        timestamp_ms=0, type="", details="", cluster_id="0512-def"
    )


@pytest.mark.parametrize(
    ("details", "expected"),
    [
        ({"reason": {"code": "INACTIVITY", "type": "SUCCESS"}}, "INACTIVITY"),
        ({"cause": "AUTOSCALE"}, "AUTOSCALE"),
        ({"current_num_workers": 2, "target_num_workers": 4}, "workers 2->4"),
        ({"current_num_workers": 0, "target_num_workers": 0}, "workers 0->0"),
        ({"current_num_workers": 2}, "workers 2->?"),
        ({"target_num_workers": 4}, "workers ?->4"),
        ({"user": ME}, f"by {ME}"),
        (
            {
                "user": ME,
                "target_num_workers": 4,
                "current_num_workers": 2,
                "cause": "AUTORECOVERY",
                "reason": {"code": "INACTIVITY"},
            },
            f"INACTIVITY, AUTORECOVERY, workers 2->4, by {ME}",
        ),
        ({}, ""),
        ({"reason": {"code": "NOT_A_CODE"}, "cause": "NOT_A_CAUSE", "user": ""}, ""),
        ({"job_run_name": "nightly-etl", "disk_size": 5, "instance_id": "i-1"}, ""),
        (None, ""),
    ],
)
def test_format_event_details(details, expected):
    given = None if details is None else EventDetails.from_dict(details)
    assert format_event_details(given) == expected
