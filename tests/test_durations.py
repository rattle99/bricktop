"""Tests for how long a job's runs usually take, and when a run is long."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

import pytest

from bricktop.services.databricks import RunRow
from bricktop.services.durations import UsualDurations, usual_seconds
from tests.helpers import FIXED_MS, SECOND_MS, FakeClock, ended_run, run_row

HOUR = 60 * 60
OK = "SUCCESS"


def _run(ran: int | None, **fields: Any) -> RunRow:
    """A run that started ran seconds before FIXED_MS; None for no start."""
    start = None if ran is None else FIXED_MS - ran * SECOND_MS
    return run_row(start_time_ms=start, **fields)


def _ended(result: str, seconds: int) -> RunRow:
    """A run that ended with result after seconds."""
    return _run(
        seconds, lifecycle_state="TERMINATED", result_state=result, end_time_ms=FIXED_MS
    )


SUCCEEDED = [_ended(OK, 60)] * 5


def _read(held: UsualDurations, job_id: int, runs: Sequence[RunRow] | None) -> None:
    """Begin a read of the job, which is due, and end it with runs."""
    ((_, began),) = held.begin_due([job_id])
    held.end(job_id, runs, began)


def _usual(held: UsualDurations, job_id: int) -> int | None:
    """What an active run of the job is shown with."""
    return held.with_usual(run_row(job_id=job_id)).usual_seconds


@pytest.mark.parametrize(
    ("runs", "usual"),
    [
        # Too few successful runs to say what is usual.
        ([(OK, 60)] * 4 + [("FAILED", 60)] * 6, None),
        ([], None),
        # Failures, time-outs and cancellations count for nothing.
        (
            [("FAILED", 900), ("TIMEDOUT", 900), ("CANCELED", 900)] * 2
            + [(OK, 60)] * 5,
            60,
        ),
        # Only the ten newest successful runs count.
        ([(OK, 100)] * 5 + [(OK, 200)] * 6, 150),
        # The middle one of an odd count; of an even count the mean of the
        # two middle ones, rounded down.
        ([(OK, s) for s in (50, 10, 40, 20, 30)], 30),
        ([(OK, s) for s in (50, 10, 41, 20, 30, 60)], 35),
    ],
)
def test_usual_duration_is_the_median_of_the_latest_successful_runs(runs, usual):
    assert usual_seconds([_ended(result, seconds) for result, seconds in runs]) == usual


@pytest.mark.usefixtures("clock_stands_still")
@pytest.mark.parametrize(
    ("ran", "fields", "long"),
    [
        # Over, however long it ran.
        (
            3 * HOUR,
            {
                "usual_seconds": 1200,
                "lifecycle_state": "TERMINATED",
                "result_state": OK,
                "end_time_ms": FIXED_MS,
            },
            False,
        ),
        # Waiting or ending, not running.
        *(
            (3 * HOUR, {"usual_seconds": 1200, "lifecycle_state": state}, False)
            for state in ("QUEUED", "PENDING", "TERMINATING")
        ),
        # Nothing usual to go by, or no start to count from.
        (3 * HOUR, {}, False),
        (None, {"usual_seconds": 1200}, False),
        # More than twice what is usual, and at least ten minutes more.
        (2400, {"usual_seconds": 1200}, False),
        (2401, {"usual_seconds": 1200}, True),
        (899, {"usual_seconds": 300}, False),
        (900, {"usual_seconds": 300}, True),
    ],
)
def test_run_is_long_when_far_past_what_its_job_usually_takes(ran, fields, long):
    assert _run(ran, **fields).is_long is long


@pytest.mark.parametrize(
    ("row", "usual"),
    [
        (run_row(job_id=1), 60),
        # Over, of no job, submitted under a job id, or of a job of which
        # nothing is held: what the row carried goes.
        (ended_run(run_row(job_id=1, usual_seconds=1200), OK), None),
        (run_row(job_id=None, usual_seconds=1200), None),
        (run_row(job_id=1, run_type="SUBMIT_RUN", usual_seconds=1200), None),
        (run_row(job_id=2, usual_seconds=1200), None),
    ],
)
def test_only_an_active_run_of_a_job_read_carries_what_is_usual(row, usual):
    held = UsualDurations(FakeClock(1000.0))
    _read(held, 1, SUCCEEDED)

    shown = held.with_usual(row)
    assert shown == dataclasses.replace(row, usual_seconds=usual)
    assert held.with_usual(shown) is shown


def test_due_leaves_out_jobs_read_or_being_read_and_takes_five_in_order():
    held = UsualDurations(FakeClock(1000.0))
    _read(held, 1, SUCCEEDED)
    held.begin_due([2])

    begun = held.begin_due([9, 1, 2, 8, 9, 7, 6, 5, 4])
    assert begun == [(job_id, 1000.0) for job_id in (9, 8, 7, 6, 5)]


@pytest.mark.parametrize(
    ("earlier", "runs", "hold", "usual"),
    [
        (None, SUCCEEDED, 30 * 60, 60),
        # Too few successful runs is an answer as well.
        (None, [], 30 * 60, None),
        # A failure is held briefly, so it is tried again soon: as unknown,
        # unless an earlier read found what is usual, however long ago.
        (None, None, 5 * 60, None),
        (SUCCEEDED, None, 5 * 60, 60),
    ],
)
def test_each_read_is_held_for_its_hold(earlier, runs, hold, usual):
    clock = FakeClock(1000.0)
    held = UsualDurations(clock)
    if earlier is not None:
        _read(held, 1, earlier)
        clock.now += HOUR
    _read(held, 1, runs)

    clock.now += hold
    assert held.begin_due([1]) == [] and _usual(held, 1) == usual
    clock.now += 1
    assert held.begin_due([1]) == [(1, clock.now)]


def test_jobs_held_are_bounded():
    clock = FakeClock(1000.0)
    held = UsualDurations(clock)
    for job_id in range(501):
        clock.now += 1
        _read(held, job_id, SUCCEEDED)
    # At most 500, the oldest going first.
    assert _usual(held, 0) is None and _usual(held, 1) == 60

    # Past its hold, a job waiting to be read again keeps what it knows.
    clock.now += HOUR
    _read(held, 500, SUCCEEDED)
    assert _usual(held, 1) == 60
