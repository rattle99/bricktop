"""Unit tests for the notices: what counts as news, and how it is worded."""

from __future__ import annotations

import time

import pytest

from bricktop.notices import Notice, NoticeTracker
from bricktop.services.databricks import ClusterRow, RunRow
from tests.helpers import HOUR_MS, MINUTE_MS, cluster_row, run_row

NOW_MS = 1_700_000_000_000


@pytest.fixture(autouse=True)
def clock_stands_still(monkeypatch):
    """Idle time is measured against the clock, and a message has its minutes."""
    monkeypatch.setattr(time, "time", lambda: NOW_MS / 1000)


def _failed(run_id: int, name: str = "nightly-etl") -> RunRow:
    return run_row(
        run_id,
        "TERMINATED",
        "FAILED",
        run_name=name,
        termination_code="RUN_EXECUTION_ERROR",
    )


def _cluster(idle_minutes: int, cluster_id: str = "0512-abc") -> ClusterRow:
    """A running cluster with auto-stop off, idle for so many minutes."""
    return cluster_row(
        cluster_id,
        "analytics-adhoc",
        start_time_ms=NOW_MS - 5 * HOUR_MS,
        last_activity_ms=NOW_MS - idle_minutes * MINUTE_MS,
    )


# Failed, or idle, since before the first call.
OLD_RUN = _failed(2, "old-failure")
OLD_CLUSTER = _cluster(90, "0512-old")


@pytest.mark.parametrize(
    ("kind", "steps"),
    [
        # What the first call holds is no news, then or later. A run that
        # fails after it is told, once.
        (
            "runs",
            [
                ([run_row(1), OLD_RUN], []),
                (
                    [_failed(1), OLD_RUN],
                    ["Run failed: nightly-etl: RUN_EXECUTION_ERROR"],
                ),
                ([_failed(1), OLD_RUN], []),
            ],
        ),
        # More than three at once share one notice.
        (
            "runs",
            [
                ([], []),
                (
                    [_failed(n, name) for n, name in enumerate("abcd")],
                    ["Run failed: 4 runs, among them a, b, c"],
                ),
            ],
        ),
        # One line that starts with the fixed words, whatever the name holds,
        # and a run with neither a name nor a reason.
        (
            "runs",
            [
                ([], []),
                (
                    [
                        _failed(1, "--help\n -rf\r\n\tx"),
                        run_row(7, "INTERNAL_ERROR", run_name=" "),
                    ],
                    [
                        "Run failed: --help -rf x: RUN_EXECUTION_ERROR",
                        "Run failed: run 7",
                    ],
                ),
            ],
        ),
        # Told on reaching the alert, not while it lasts, and again when the
        # cluster comes back to it after being used.
        (
            "clusters",
            [
                ([_cluster(10), OLD_CLUSTER], []),
                (
                    [_cluster(35), OLD_CLUSTER],
                    ["Cluster idle: analytics-adhoc: idle 35m, auto-stop off"],
                ),
                ([_cluster(36), OLD_CLUSTER], []),
                ([_cluster(1), OLD_CLUSTER], []),
                (
                    [_cluster(31), OLD_CLUSTER],
                    ["Cluster idle: analytics-adhoc: idle 31m, auto-stop off"],
                ),
            ],
        ),
    ],
)
def test_only_news_gives_a_notice(kind, steps):
    tracker = NoticeTracker()
    feed, severity = (
        (tracker.for_runs, "error")
        if kind == "runs"
        else (tracker.for_clusters, "warning")
    )
    for rows, messages in steps:
        assert feed(rows) == [Notice(severity, message) for message in messages]
