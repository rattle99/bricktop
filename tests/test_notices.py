"""Unit tests for the notices: what counts as news, and how it is worded."""

from __future__ import annotations

import pytest

from bricktop.notices import MAX_WATCHED, Notice, NoticeTracker
from tests.helpers import (
    FIXED_MS,
    HOUR_MS,
    MINUTE_MS,
    SECOND_MS,
    ended_run,
    failed_run,
    idle_cluster,
    run_row,
)

# Idle time is measured against the clock, and a message has its minutes.
pytestmark = pytest.mark.usefixtures("clock_stands_still")

CODE = "RUN_EXECUTION_ERROR"

# Failed, or idle, since before the first call.
OLD_RUN = failed_run(2, run_name="old-failure")
OLD_CLUSTER = idle_cluster(90 * MINUTE_MS, "0512-old", now=FIXED_MS)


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
                    [failed_run(1, termination_code=CODE), OLD_RUN],
                    ["Run failed: nightly-etl: RUN_EXECUTION_ERROR"],
                ),
                ([failed_run(1, termination_code=CODE), OLD_RUN], []),
            ],
        ),
        # More than three at once share one notice.
        (
            "runs",
            [
                ([], []),
                (
                    [failed_run(n, run_name=name) for n, name in enumerate("abcd")],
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
                        failed_run(
                            1, run_name="--help\n -rf\r\n\tx", termination_code=CODE
                        ),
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
        # cluster comes back to it after being used. One idle past its own
        # auto-stop is not told.
        (
            "clusters",
            [
                ([idle_cluster(10 * MINUTE_MS, now=FIXED_MS), OLD_CLUSTER], []),
                (
                    [
                        idle_cluster(35 * MINUTE_MS, now=FIXED_MS),
                        OLD_CLUSTER,
                        idle_cluster(
                            2 * HOUR_MS,
                            "0512-auto",
                            now=FIXED_MS,
                            autotermination_minutes=60,
                        ),
                    ],
                    ["Cluster idle: analytics-adhoc: idle 35m, auto-stop off"],
                ),
                ([idle_cluster(36 * MINUTE_MS, now=FIXED_MS), OLD_CLUSTER], []),
                ([idle_cluster(MINUTE_MS, now=FIXED_MS), OLD_CLUSTER], []),
                (
                    [idle_cluster(31 * MINUTE_MS, now=FIXED_MS), OLD_CLUSTER],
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


# Started 75 minutes ago and still running; then ended, or failed 45 seconds
# after it started. Either time reads as the tables write it.
WATCHED = run_row(9, start_time_ms=FIXED_MS - 75 * MINUTE_MS)
SUCCEEDED = ended_run(WATCHED, "SUCCESS", end_time_ms=FIXED_MS)
FAILED = ended_run(
    WATCHED,
    "FAILED",
    end_time_ms=FIXED_MS - 75 * MINUTE_MS + 45 * SECOND_MS,
    termination_code=CODE,
)

ENDED = Notice("information", "Run ended: nightly-etl: SUCCESS in 1h15m")
GONE = Notice("information", "Run ended: nightly-etl: no longer in the workspace")
DROPPED = Notice("warning", "Watch dropped: nightly-etl: could not be read (denied)")


@pytest.mark.parametrize(
    "steps",
    [
        # A watch placed before the first call survives it, and the run is
        # told once when it ends. Watched no longer, an ended run is refused.
        [
            ("watch", [WATCHED], ["watched"]),
            ("feed", [WATCHED], []),
            ("feed", [SUCCEEDED], [ENDED]),
            ("feed", [SUCCEEDED], []),
            ("watch", [SUCCEEDED], ["ended"]),
        ],
        # A watched run that fails is told as ended, not as failed, then or
        # later, and is left out of the count of the failures it came with.
        [
            ("feed", [], []),
            ("watch", [WATCHED], ["watched"]),
            (
                "feed",
                [FAILED, *(failed_run(n, run_name=c) for n, c in enumerate("abcd"))],
                [
                    Notice(
                        "error",
                        "Run ended: nightly-etl: FAILED in 45s: RUN_EXECUTION_ERROR",
                    ),
                    Notice("error", "Run failed: 4 runs, among them a, b, c"),
                ],
            ),
            ("feed", [FAILED], []),
        ],
        # Pressed twice, no watch is left.
        [
            ("feed", [], []),
            ("watch", [WATCHED, WATCHED], ["watched", "unwatched"]),
            ("feed", [SUCCEEDED], []),
        ],
        # One watch more than the most is refused.
        [
            (
                "watch",
                [run_row(n) for n in range(MAX_WATCHED + 1)],
                ["watched"] * MAX_WATCHED + ["full"],
            ),
        ],
        # A run the workspace no longer has is told once, and not watched on.
        [
            ("feed", [], []),
            ("watch", [WATCHED], ["watched"]),
            ("gone", [9], [GONE]),
            ("gone", [9], []),
        ],
        # A run that cannot be read is given up on the third lookup in a row,
        # with the last reason; one read in between starts again.
        [
            ("feed", [], []),
            ("watch", [WATCHED], ["watched"]),
            ("unreadable", {9: "timed out"}, []),
            ("unreadable", {9: "timed out"}, []),
            ("feed", [WATCHED], []),
            ("unreadable", {9: "timed out"}, []),
            ("unreadable", {9: "timed out"}, []),
            ("unreadable", {9: "denied"}, [DROPPED]),
            ("watch", [WATCHED], ["watched"]),
        ],
    ],
)
def test_a_watched_run_is_told_once_when_it_ends(steps):
    tracker = NoticeTracker()
    for call, arg, expected in steps:
        if call == "watch":
            assert [tracker.toggle_watch(row) for row in arg] == expected
        elif call == "feed":
            assert tracker.for_runs(arg) == expected
        elif call == "unreadable":
            assert tracker.for_runs([], unreadable=arg) == expected
        else:
            assert tracker.for_runs([], gone=arg) == expected
