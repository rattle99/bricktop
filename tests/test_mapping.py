"""Tests for the row mappers shared by the SDK and CLI transports."""

from __future__ import annotations

import dataclasses
import json
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest
from databricks.sdk.service.compute import ClusterEvent, EventDetails
from databricks.sdk.service.jobs import BaseRun

from bricktop.services import databricks as databricks_mod
from bricktop.services.cli import CliDatabricksClient
from bricktop.services.databricks import (
    ClusterEventRow,
    DatabricksClient,
    cluster_row_from_json,
    format_event_details,
    to_event_row,
    to_run_row,
)

ME = "me@example.com"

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

# The CLI prints either a bare list or a dict with the list under this key.
WRAPPER_KEYS = {
    "clusters list": "clusters",
    "jobs list-runs": "runs",
    "clusters events": "events",
}


def _cli_client(
    monkeypatch, wrapped: bool = True, clusters: list[dict[str, Any]] | None = None
) -> CliDatabricksClient:
    """A CLI client whose subprocess prints the fixtures."""
    answers: dict[str, Any] = {
        "clusters list": [CLUSTER] if clusters is None else clusters,
        "jobs list-runs": [RUN],
        "clusters events": [EVENT],
    }
    if wrapped:
        answers = {cmd: {WRAPPER_KEYS[cmd]: rows} for cmd, rows in answers.items()}
    answers["current-user me"] = {"userName": ME}

    def run(cmd: list[str], **_kwargs: Any) -> SimpleNamespace:
        stdout = json.dumps(answers[" ".join(cmd[1:3])])
        return SimpleNamespace(stdout=stdout, stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    return CliDatabricksClient(cli_path="databricks")


def _sdk_client(monkeypatch) -> DatabricksClient:
    """A DatabricksClient over a fake workspace that serves the fixtures."""
    workspace = SimpleNamespace(
        config=SimpleNamespace(host="https://dbc.example", workspace_id=None),
        current_user=SimpleNamespace(me=lambda: SimpleNamespace(user_name=ME)),
        api_client=SimpleNamespace(do=lambda *_a, **_kw: {"clusters": [CLUSTER]}),
        clusters=SimpleNamespace(
            events=lambda cluster_id, limit: iter([ClusterEvent.from_dict(EVENT)]),
        ),
        jobs=SimpleNamespace(
            list_runs=lambda **_kwargs: iter([BaseRun.from_dict(RUN)]),
        ),
    )
    monkeypatch.setattr(databricks_mod, "Config", lambda **kwargs: kwargs)
    monkeypatch.setattr(databricks_mod, "WorkspaceClient", lambda config: workspace)
    return DatabricksClient()


def _fields(row: Any) -> dict[str, Any]:
    return {
        f.name: getattr(row, f.name) for f in dataclasses.fields(row) if f.name != "raw"
    }


@pytest.mark.parametrize("wrapped", [True, False])
def test_cluster_row_is_the_same_on_both_transports(monkeypatch, wrapped):
    cli_rows = _cli_client(monkeypatch, wrapped).fetch_all_purpose_clusters()
    sdk_rows = _sdk_client(monkeypatch).fetch_all_purpose_clusters()
    mapped = cluster_row_from_json(CLUSTER)

    assert [_fields(r) for r in cli_rows] == [_fields(mapped)]
    assert [_fields(r) for r in sdk_rows] == [_fields(mapped)]
    assert _fields(mapped) == {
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
    }


@pytest.mark.parametrize("wrapped", [True, False])
def test_run_row_is_the_same_on_both_transports(monkeypatch, wrapped):
    cli_rows = _cli_client(monkeypatch, wrapped).fetch_my_runs()
    sdk_rows = _sdk_client(monkeypatch).fetch_my_runs()
    mapped = to_run_row(BaseRun.from_dict(RUN))

    assert [_fields(r) for r in cli_rows] == [_fields(mapped)]
    assert [_fields(r) for r in sdk_rows] == [_fields(mapped)]
    assert _fields(mapped) == {
        "run_id": 884213,
        "job_id": 42,
        "run_name": "nightly-etl",
        "job_name": "nightly-etl",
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
    }


@pytest.mark.parametrize("wrapped", [True, False])
def test_event_row_is_the_same_on_both_transports(monkeypatch, wrapped):
    cli_rows = _cli_client(monkeypatch, wrapped).fetch_cluster_events("0512-abc")
    sdk_rows = _sdk_client(monkeypatch).fetch_cluster_events("0512-abc")
    mapped = to_event_row(ClusterEvent.from_dict(EVENT), "0512-abc")

    assert [r.type for r in cli_rows] == ["RUNNING"]
    assert [r.type for r in sdk_rows] == ["RUNNING"]
    assert cli_rows == [mapped]
    assert sdk_rows == [mapped]
    assert mapped == ClusterEventRow(
        timestamp_ms=1_700_000_600_000,
        type="RUNNING",
        details=f"AUTOSCALE, workers 2->4, by {ME}",
        cluster_id="0512-abc",
    )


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
    ],
)
def test_format_event_details(details, expected):
    assert format_event_details(EventDetails.from_dict(details)) == expected


def test_format_event_details_without_details():
    assert format_event_details(None) == ""


def test_cli_unknown_cluster_state_becomes_unknown(monkeypatch):
    clusters = [{**CLUSTER, "state": "NOT_A_STATE"}]

    rows = _cli_client(monkeypatch, clusters=clusters).fetch_all_purpose_clusters()

    assert [(r.cluster_id, r.state) for r in rows] == [("0512-abc", "UNKNOWN")]


def test_cli_keeps_only_clusters_with_an_all_purpose_source(monkeypatch):
    clusters = [
        {**CLUSTER, "cluster_id": "0512-ui", "cluster_source": "UI"},
        {**CLUSTER, "cluster_id": "0512-api", "cluster_source": "API"},
        {**CLUSTER, "cluster_id": "0512-job", "cluster_source": "JOB"},
        {**CLUSTER, "cluster_id": "0512-new", "cluster_source": "NOT_A_SOURCE"},
        {k: v for k, v in CLUSTER.items() if k != "cluster_source"},
    ]

    rows = _cli_client(monkeypatch, clusters=clusters).fetch_all_purpose_clusters()

    assert [(r.cluster_id, r.source) for r in rows] == [
        ("0512-ui", "UI"),
        ("0512-api", "API"),
    ]
