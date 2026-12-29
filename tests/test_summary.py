"""Tests for the summary the status command and the interface share."""

from __future__ import annotations

import json
from typing import Any

import pytest

from bricktop.services.databricks import RunRow
from bricktop.summary import Summary, as_json, one_line, summarize
from tests.helpers import (
    FIXED_MS,
    HOST,
    HOUR_MS,
    cluster_row,
    ended_run,
    failed_run,
    idle_cluster,
    now_ms,
    run_row,
    warehouse_row,
)


def _ran(ms: int, **fields: Any) -> RunRow:
    """A run that started ms ago and is still running; fields set the others."""
    return run_row(start_time_ms=now_ms() - ms, **fields)


@pytest.mark.parametrize(
    ("clusters", "warehouses", "runs", "counts"),
    [
        ([], [], [failed_run(end_time_ms=now_ms() - 23 * HOUR_MS)], (0, 1, 0, 0, 0)),
        ([], [], [failed_run(end_time_ms=now_ms() - 25 * HOUR_MS)], (0, 0, 0, 0, 0)),
        # Without an end time the start decides.
        (
            [],
            [],
            [failed_run(end_time_ms=None, start_time_ms=now_ms() - HOUR_MS)],
            (0, 1, 0, 0, 0),
        ),
        (
            [],
            [],
            [failed_run(end_time_ms=None, start_time_ms=now_ms() - 25 * HOUR_MS)],
            (0, 0, 0, 0, 0),
        ),
        ([], [], [run_row(lifecycle_state="RUNNING")], (1, 0, 0, 0, 0)),
        # Long: more than twice what is usual and ten minutes more, while running.
        ([], [], [_ran(2 * HOUR_MS, usual_seconds=1200)], (1, 0, 1, 0, 0)),
        ([], [], [_ran(HOUR_MS // 2, usual_seconds=1200)], (1, 0, 0, 0, 0)),
        (
            [],
            [],
            [ended_run(_ran(HOUR_MS, usual_seconds=60), "SUCCESS")],
            (0, 0, 0, 0, 0),
        ),
        # Failing, it counts as failed alone.
        (
            [],
            [],
            [
                _ran(
                    2 * HOUR_MS,
                    usual_seconds=1200,
                    lifecycle_state="TERMINATING",
                    result_state="FAILED",
                )
            ],
            (1, 1, 0, 0, 0),
        ),
        # Idle levels: alert counts, warn and none do not, nor does a cluster
        # idle past its auto-stop.
        ([idle_cluster(2 * HOUR_MS)], [], [], (0, 0, 0, 1, 1)),
        ([idle_cluster(None)], [], [], (0, 0, 0, 0, 1)),
        (
            [idle_cluster(2 * HOUR_MS, autotermination_minutes=60)],
            [],
            [],
            (0, 0, 0, 0, 1),
        ),
        ([cluster_row(state="TERMINATED")], [], [], (0, 0, 0, 0, 0)),
        # A running warehouse is up next to the clusters and no more than that,
        # with auto-stop off too.
        ([cluster_row()], [warehouse_row()], [], (0, 0, 0, 0, 2)),
        ([], [warehouse_row(auto_stop_minutes=0)], [], (0, 0, 0, 0, 1)),
        ([], [warehouse_row(state="STOPPED")], [], (0, 0, 0, 0, 0)),
    ],
)
def test_summarize_counts_what_needs_attention(clusters, warehouses, runs, counts):
    summary = summarize(clusters, runs, now_ms(), warehouses=warehouses)

    lists = (summary.running, summary.failed, summary.long, summary.idle)
    assert (*map(len, lists), summary.compute_up) == counts


def test_summarize_puts_the_newest_and_the_longest_idle_or_up_first():
    """The warehouses, of which no start is known, go by name.

    Of the long runs, the one the most seconds over what is usual goes first.
    """
    now = now_ms()
    runs = [
        run_row(1, start_time_ms=now - 2 * HOUR_MS),
        run_row(2, start_time_ms=now - HOUR_MS),
        failed_run(3, end_time_ms=now - 3 * HOUR_MS),
        failed_run(4, end_time_ms=now - HOUR_MS),
        run_row(5, start_time_ms=now - 4 * HOUR_MS, usual_seconds=3600),
        run_row(6, start_time_ms=now - 3 * HOUR_MS, usual_seconds=600),
    ]
    clusters = [
        idle_cluster(HOUR_MS, "a"),
        idle_cluster(3 * HOUR_MS, "b"),
        cluster_row("c", start_time_ms=now - 9 * HOUR_MS),
    ]
    warehouses = [
        warehouse_row("w-3", "beta"),
        warehouse_row("w-2", "beta"),
        warehouse_row("w-4", "Alpha"),
    ]

    summary = summarize(clusters, runs, now, warehouses=warehouses)

    assert [r.run_id for r in summary.running] == [2, 1, 6, 5]
    assert [r.run_id for r in summary.failed] == [4, 3]
    assert [r.run_id for r in summary.long] == [5, 6]
    assert [c.cluster_id for c in summary.idle] == ["b", "a"]
    assert [c.cluster_id for c in summary.up] == ["c", "a", "b"]
    assert [w.warehouse_id for w in summary.warehouses] == ["w-4", "w-2", "w-3"]


@pytest.mark.parametrize(
    ("summary", "line"),
    [
        (
            Summary(
                [run_row(1), run_row(2)],
                [failed_run()],
                [],
                [idle_cluster(2 * HOUR_MS)],
                [idle_cluster(2 * HOUR_MS)],
                [warehouse_row()],
            ),
            "2 running, 1 failed, 1 idle, 2 up",
        ),
        (Summary([], [], [], [], [], []), "0 running, 0 failed, 0 idle, 0 up"),
    ],
)
def test_one_line_names_all_four_counts(summary, line):
    assert one_line(summary) == line


def test_as_json_describes_each_row_by_its_named_fields():
    failed = failed_run(
        7,
        run_name="agent-train",
        start_time_ms=FIXED_MS,
        end_time_ms=FIXED_MS,
        termination_code="RUN_EXECUTION_ERROR",
        state_message="Task failed",
        termination_message="ValueError: bad input",
    )
    idle = idle_cluster(2 * HOUR_MS, "0512-idle", name="agent-box")
    running = run_row(
        8, "QUEUED", start_time_ms=FIXED_MS, queue_reason="Max concurrent runs"
    )
    warehouses = [warehouse_row("w-1"), warehouse_row("w-2")]
    summary = Summary([running], [failed], [], [idle], [idle], warehouses)

    answer = as_json(
        summary,
        host=HOST,
        user="me@example.com",
        scope="mine",
        truncated=False,
        now_ms=FIXED_MS,
    )

    assert list(answer) == [
        *("at", "host", "user", "scope", "truncated"),
        *("running", "failed", "idle", "clusters_up", "warehouses_up"),
        *("attention", "runs"),
    ]
    assert answer["at"] == "2023-11-14T22:13:20Z"
    assert (answer["running"], answer["failed"], answer["idle"]) == (1, 1, 1)
    assert (answer["clusters_up"], answer["warehouses_up"]) == (1, 2)
    assert answer["attention"] == [
        {
            "kind": "run",
            "id": 7,
            "name": "agent-train",
            "state": "FAILED",
            "reason": "RUN_EXECUTION_ERROR",
            "message": "ValueError: bad input",
            "url": f"{HOST}/#job/42/run/7",
        },
        {
            "kind": "cluster",
            "id": "0512-idle",
            "name": "agent-box",
            "state": "RUNNING",
            "reason": "idle 2h00m, auto-stop off",
            "message": "",
            "url": f"{HOST}/compute/clusters/0512-idle",
        },
    ]
    assert answer["runs"] == [
        {
            "id": 8,
            "name": "nightly-etl",
            "state": "QUEUED",
            "reason": "Max concurrent runs",
            "started": "2023-11-14T22:13:20Z",
            "url": f"{HOST}/#job/42/run/8",
        }
    ]
    assert json.loads(json.dumps(answer)) == answer
