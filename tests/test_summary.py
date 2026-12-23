"""Tests for the summary the status command and the interface share."""

from __future__ import annotations

import json

import pytest

from bricktop.summary import Summary, as_json, one_line, summarize
from tests.helpers import (
    FIXED_MS,
    HOST,
    HOUR_MS,
    MINUTE_MS,
    cluster_row,
    failed_run,
    idle_cluster,
    now_ms,
    run_row,
)


@pytest.mark.parametrize(
    ("clusters", "runs", "counts"),
    [
        ([], [failed_run(end_time_ms=now_ms() - 23 * HOUR_MS)], (0, 1, 0, 0)),
        ([], [failed_run(end_time_ms=now_ms() - 25 * HOUR_MS)], (0, 0, 0, 0)),
        # Without an end time the start decides.
        (
            [],
            [failed_run(end_time_ms=None, start_time_ms=now_ms() - HOUR_MS)],
            (0, 1, 0, 0),
        ),
        (
            [],
            [failed_run(end_time_ms=None, start_time_ms=now_ms() - 25 * HOUR_MS)],
            (0, 0, 0, 0),
        ),
        ([], [run_row(lifecycle_state="RUNNING")], (1, 0, 0, 0)),
        # Idle levels: alert counts, warn and none do not.
        ([idle_cluster(2 * HOUR_MS)], [], (0, 0, 1, 1)),
        ([idle_cluster(None)], [], (0, 0, 0, 1)),
        (
            [idle_cluster(10 * MINUTE_MS, autotermination_minutes=60)],
            [],
            (0, 0, 0, 1),
        ),
        ([cluster_row(state="TERMINATED")], [], (0, 0, 0, 0)),
    ],
)
def test_summarize_counts_what_needs_attention(clusters, runs, counts):
    summary = summarize(clusters, runs, now_ms())

    assert tuple(
        map(len, (summary.running, summary.failed, summary.idle, summary.up))
    ) == counts


def test_summarize_puts_the_newest_and_the_longest_idle_or_up_first():
    now = now_ms()
    runs = [
        run_row(1, start_time_ms=now - 2 * HOUR_MS),
        run_row(2, start_time_ms=now - HOUR_MS),
        failed_run(3, end_time_ms=now - 3 * HOUR_MS),
        failed_run(4, end_time_ms=now - HOUR_MS),
    ]
    clusters = [
        idle_cluster(HOUR_MS, "a"),
        idle_cluster(3 * HOUR_MS, "b"),
        cluster_row("c", start_time_ms=now - 9 * HOUR_MS),
    ]

    summary = summarize(clusters, runs, now)

    assert [r.run_id for r in summary.running] == [2, 1]
    assert [r.run_id for r in summary.failed] == [4, 3]
    assert [c.cluster_id for c in summary.idle] == ["b", "a"]
    assert [c.cluster_id for c in summary.up] == ["c", "a", "b"]


@pytest.mark.parametrize(
    ("summary", "line"),
    [
        (
            Summary(
                [run_row(1), run_row(2)],
                [failed_run()],
                [idle_cluster(2 * HOUR_MS)],
                [idle_cluster(2 * HOUR_MS)],
            ),
            "2 running, 1 failed, 1 idle, 1 up",
        ),
        (Summary([], [], [], []), "0 running, 0 failed, 0 idle, 0 up"),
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
    idle = idle_cluster(
        2 * HOUR_MS, "0512-idle", name="agent-box", autotermination_minutes=60
    )
    running = run_row(
        8, "QUEUED", start_time_ms=FIXED_MS, queue_reason="Max concurrent runs"
    )
    summary = Summary([running], [failed], [idle], [idle])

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
        *("running", "failed", "idle", "clusters_up", "attention", "runs"),
    ]
    assert answer["at"] == "2023-11-14T22:13:20Z"
    assert (answer["running"], answer["failed"], answer["idle"]) == (1, 1, 1)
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
            "reason": "idle 2h00m, auto-stop 60m",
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
