"""Tests for the summary the status command and the interface share."""

from __future__ import annotations

import json

import pytest

from bricktop.summary import Summary, as_json, one_line, summarize
from tests.helpers import HOST, HOUR_MS, MINUTE_MS, cluster_row, now_ms, run_row

# 2023-11-14T22:13:20Z
FIXED_MS = 1_700_000_000_000


def _failed(run_id: int = 1, ended_ago: int | None = HOUR_MS, started_ago=None):
    """A failed run that ended ended_ago before now; None for no end time."""
    now = now_ms()
    start = now - (started_ago or (ended_ago or 0) + HOUR_MS)
    end = None if ended_ago is None else now - ended_ago
    return run_row(
        run_id, "TERMINATED", "FAILED", start_time_ms=start, end_time_ms=end
    )


def _cluster(cluster_id: str = "0512-abc", idle_ms: int | None = 2 * HOUR_MS, **f):
    """A running cluster idle for idle_ms, with auto-stop off unless f sets it."""
    now = now_ms()
    last = None if idle_ms is None else now - idle_ms
    return cluster_row(
        cluster_id, start_time_ms=now - 5 * HOUR_MS, last_activity_ms=last, **f
    )


@pytest.mark.parametrize(
    ("clusters", "runs", "counts"),
    [
        ([], [_failed(ended_ago=23 * HOUR_MS)], (0, 1, 0, 0)),
        ([], [_failed(ended_ago=25 * HOUR_MS)], (0, 0, 0, 0)),
        # Without an end time the start decides.
        ([], [_failed(ended_ago=None, started_ago=HOUR_MS)], (0, 1, 0, 0)),
        ([], [_failed(ended_ago=None, started_ago=25 * HOUR_MS)], (0, 0, 0, 0)),
        ([], [run_row(lifecycle_state="RUNNING")], (1, 0, 0, 0)),
        # Idle levels: alert counts, warn and none do not.
        ([_cluster()], [], (0, 0, 1, 1)),
        ([_cluster(idle_ms=None)], [], (0, 0, 0, 1)),
        (
            [_cluster(idle_ms=10 * MINUTE_MS, autotermination_minutes=60)],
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


def test_summarize_puts_the_newest_and_the_longest_idle_first():
    now = now_ms()
    runs = [
        run_row(1, start_time_ms=now - 2 * HOUR_MS),
        run_row(2, start_time_ms=now - HOUR_MS),
        _failed(3, ended_ago=3 * HOUR_MS),
        _failed(4, ended_ago=HOUR_MS),
    ]
    clusters = [_cluster("a", idle_ms=HOUR_MS), _cluster("b", idle_ms=3 * HOUR_MS)]

    summary = summarize(clusters, runs, now)

    assert [r.run_id for r in summary.running] == [2, 1]
    assert [r.run_id for r in summary.failed] == [4, 3]
    assert [c.cluster_id for c in summary.idle] == ["b", "a"]


@pytest.mark.parametrize(
    ("summary", "line"),
    [
        (
            Summary([run_row(1), run_row(2)], [_failed()], [_cluster()], [_cluster()]),
            "2 running, 1 failed, 1 idle, 1 up",
        ),
        (Summary([], [], [], []), "0 running, 0 failed, 0 idle, 0 up"),
    ],
)
def test_one_line_names_all_four_counts(summary, line):
    assert one_line(summary) == line


def test_as_json_describes_each_row_by_its_named_fields():
    failed = run_row(
        7,
        "TERMINATED",
        "FAILED",
        run_name="agent-train",
        start_time_ms=FIXED_MS,
        end_time_ms=FIXED_MS,
        termination_code="RUN_EXECUTION_ERROR",
        state_message="Task failed",
        termination_message="ValueError: bad input",
    )
    idle = _cluster("0512-idle", name="agent-box", autotermination_minutes=60)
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
            "reason": "idle 120m, auto-stop 60m",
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
