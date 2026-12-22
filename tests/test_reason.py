"""Row properties that say what failed, what is waiting, and why."""

from __future__ import annotations

import pytest

from bricktop.services.databricks import ClusterRow, RunRow
from tests.helpers import cluster_row, run_row

FINDING = "Finding instances for new nodes, acquiring more instances if necessary"
LAUNCH_FAILURE = "Cluster terminated. Reason: Cloud provider launch failure"
INACTIVE = "Inactive cluster terminated (inactive for 120 minutes)."
WORKLOAD_FAILED = "Workload failed, see run output for details"
QUEUED = "Queued due to reaching maximum concurrent runs of 1."


def _cluster(state: str, **fields: str) -> ClusterRow:
    return cluster_row(state=state, **fields)


def _run(lifecycle_state: str, result_state: str = "", **fields: str) -> RunRow:
    return run_row(lifecycle_state=lifecycle_state, result_state=result_state, **fields)


def test_rows_built_without_the_newer_fields_have_nothing_to_say():
    cluster = _cluster("RUNNING")
    run = _run("RUNNING")

    assert (cluster.state_message, cluster.termination_code) == ("", "")
    assert cluster.termination_type == ""
    assert (cluster.is_unhealthy, cluster.reason) == (False, "")
    # Auto-stop is off, and nothing says how long the cluster has been idle.
    assert cluster.autotermination_minutes is None
    assert (cluster.auto_stop_seconds, cluster.idle_level) == (None, "warn")
    assert (run.state_message, run.queue_reason) == ("", "")
    assert (run.termination_code, run.termination_message) == ("", "")
    assert (run.is_failed, run.is_waiting, run.reason) == (False, False, "")


@pytest.mark.parametrize(
    ("lifecycle_state", "result_state", "failed", "waiting"),
    [
        ("TERMINATED", "FAILED", True, False),
        ("TERMINATED", "TIMEDOUT", True, False),
        ("INTERNAL_ERROR", "", True, False),
        ("INTERNAL_ERROR", "FAILED", True, False),
        ("TERMINATING", "FAILED", True, False),
        ("TERMINATED", "SUCCESS", False, False),
        ("TERMINATED", "SUCCESS_WITH_FAILURES", False, False),
        ("TERMINATED", "CANCELED", False, False),
        ("TERMINATED", "UPSTREAM_FAILED", False, False),
        ("TERMINATED", "", False, False),
        ("TERMINATING", "", False, False),
        ("SKIPPED", "", False, False),
        ("RUNNING", "", False, False),
        ("QUEUED", "", False, True),
        ("BLOCKED", "", False, True),
        ("WAITING_FOR_RETRY", "", False, True),
        ("PENDING", "", False, True),
        ("", "", False, False),
    ],
)
def test_run_is_failed_and_is_waiting(lifecycle_state, result_state, failed, waiting):
    run = _run(lifecycle_state, result_state)
    assert (run.is_failed, run.is_waiting) == (failed, waiting)


@pytest.mark.parametrize(
    ("lifecycle_state", "result_state", "shown"),
    [
        ("RUNNING", "", "RUNNING"),
        ("TERMINATED", "SUCCESS", "SUCCESS"),
        ("TERMINATED", "FAILED", "FAILED"),
        ("TERMINATED", "", "TERMINATED"),
        ("INTERNAL_ERROR", "FAILED", "FAILED"),
        ("INTERNAL_ERROR", "", "INTERNAL_ERROR"),
        # Still ending: the result is not shown before the run has ended.
        ("TERMINATING", "FAILED", "TERMINATING"),
    ],
)
def test_run_shown_state(lifecycle_state, result_state, shown):
    assert _run(lifecycle_state, result_state).shown_state == shown


@pytest.mark.parametrize(
    ("lifecycle_state", "result_state", "fields", "reason"),
    [
        # A failed run: the termination code, else the state message.
        (
            "TERMINATED",
            "FAILED",
            {
                "termination_code": "RUN_EXECUTION_ERROR",
                "termination_message": "Task etl failed",
                "state_message": WORKLOAD_FAILED,
            },
            "RUN_EXECUTION_ERROR",
        ),
        ("TERMINATED", "FAILED", {"state_message": WORKLOAD_FAILED}, WORKLOAD_FAILED),
        ("TERMINATED", "TIMEDOUT", {"state_message": "Timed out"}, "Timed out"),
        ("INTERNAL_ERROR", "", {"state_message": "No driver"}, "No driver"),
        ("TERMINATED", "FAILED", {"termination_message": "Task etl failed"}, ""),
        ("TERMINATED", "FAILED", {"queue_reason": QUEUED}, ""),
        ("TERMINATED", "FAILED", {}, ""),
        # A waiting run: the queue reason, else the state message.
        (
            "QUEUED",
            "",
            {"queue_reason": QUEUED, "state_message": "Waiting"},
            QUEUED,
        ),
        ("PENDING", "", {"state_message": "No cluster yet"}, "No cluster yet"),
        ("BLOCKED", "", {"state_message": "Blocked"}, "Blocked"),
        ("WAITING_FOR_RETRY", "", {"queue_reason": " \n"}, ""),
        ("QUEUED", "", {"queue_reason": " \n", "state_message": "Waiting"}, "Waiting"),
        ("QUEUED", "", {"termination_code": "SUCCESS"}, ""),
        ("QUEUED", "", {}, ""),
        # Failed comes first for a run that is both.
        (
            "WAITING_FOR_RETRY",
            "FAILED",
            {"termination_code": "DRIVER_ERROR", "queue_reason": QUEUED},
            "DRIVER_ERROR",
        ),
        # Any other run has nothing to say, whatever it carries.
        ("RUNNING", "", {"state_message": "In run", "queue_reason": QUEUED}, ""),
        ("TERMINATING", "", {"state_message": "Terminating"}, ""),
        ("TERMINATED", "SUCCESS", {"termination_code": "SUCCESS"}, ""),
        ("TERMINATED", "CANCELED", {"state_message": "Run cancelled."}, ""),
        ("SKIPPED", "", {"state_message": "Skipped"}, ""),
    ],
)
def test_run_reason(lifecycle_state, result_state, fields, reason):
    assert _run(lifecycle_state, result_state, **fields).reason == reason


@pytest.mark.parametrize(
    ("state", "termination_type", "unhealthy"),
    [
        ("ERROR", "", True),
        ("ERROR", "SUCCESS", True),
        ("TERMINATED", "CLIENT_ERROR", True),
        ("TERMINATED", "SERVICE_FAULT", True),
        ("TERMINATED", "CLOUD_FAILURE", True),
        ("TERMINATING", "CLOUD_FAILURE", True),
        # A normal end, such as INACTIVITY or USER_REQUEST.
        ("TERMINATED", "SUCCESS", False),
        ("TERMINATING", "SUCCESS", False),
        ("TERMINATED", "", False),
        ("TERMINATING", "", False),
        # Only an ended cluster is judged by a termination type.
        ("RUNNING", "CLOUD_FAILURE", False),
        ("PENDING", "CLIENT_ERROR", False),
        ("RESIZING", "", False),
        ("RESTARTING", "", False),
        ("UNKNOWN", "", False),
    ],
)
def test_cluster_is_unhealthy(state, termination_type, unhealthy):
    row = _cluster(state, termination_type=termination_type)

    assert row.is_unhealthy is unhealthy


@pytest.mark.parametrize(
    ("state", "fields", "reason"),
    [
        # An unhealthy cluster: the termination code, else the state message.
        (
            "TERMINATED",
            {
                "termination_type": "CLOUD_FAILURE",
                "termination_code": "CLOUD_PROVIDER_LAUNCH_FAILURE",
                "state_message": LAUNCH_FAILURE,
            },
            "CLOUD_PROVIDER_LAUNCH_FAILURE",
        ),
        (
            "TERMINATING",
            {"termination_type": "CLIENT_ERROR", "state_message": LAUNCH_FAILURE},
            LAUNCH_FAILURE,
        ),
        ("TERMINATED", {"termination_type": "SERVICE_FAULT"}, ""),
        ("ERROR", {"state_message": "Driver is down"}, "Driver is down"),
        ("ERROR", {"termination_code": "DRIVER_UNREACHABLE"}, "DRIVER_UNREACHABLE"),
        ("ERROR", {}, ""),
        # A cluster on its way to another state: the state message only.
        ("PENDING", {"state_message": FINDING}, FINDING),
        ("RESIZING", {"state_message": "Adding 2 workers"}, "Adding 2 workers"),
        ("RESTARTING", {"state_message": "Restarting"}, "Restarting"),
        ("PENDING", {"termination_code": "INACTIVITY"}, ""),
        ("PENDING", {}, ""),
        # A normal end is not a problem, so it has no reason.
        (
            "TERMINATED",
            {
                "termination_type": "SUCCESS",
                "termination_code": "INACTIVITY",
                "state_message": INACTIVE,
            },
            "",
        ),
        (
            "TERMINATING",
            {"termination_type": "SUCCESS", "termination_code": "USER_REQUEST"},
            "",
        ),
        ("TERMINATED", {"state_message": INACTIVE}, ""),
        # Neither has a cluster that is up.
        ("RUNNING", {"state_message": "Started"}, ""),
        ("UNKNOWN", {"state_message": "Started"}, ""),
    ],
)
def test_cluster_reason(state, fields, reason):
    assert _cluster(state, **fields).reason == reason


MESSY = "  Task etl failed:\n\n\tTraceback (most recent\r\n   call last)  "
TIDY = "Task etl failed: Traceback (most recent call last)"


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        # One line, whitespace collapsed.
        (_run("TERMINATED", "FAILED", state_message=MESSY), TIDY),
        (_run("QUEUED", queue_reason=MESSY), TIDY),
        (_run("PENDING", state_message=MESSY), TIDY),
        (_cluster("ERROR", state_message=MESSY), TIDY),
        (_cluster("PENDING", state_message=MESSY), TIDY),
        # Never cut: only a table cell cuts it.
        (_run("TERMINATED", "FAILED", state_message="x" * 500), "x" * 500),
        (_run("QUEUED", queue_reason="x" * 500), "x" * 500),
        (_cluster("ERROR", state_message="x" * 500), "x" * 500),
        (_cluster("PENDING", state_message="x" * 500), "x" * 500),
    ],
)
def test_reason_is_one_line_and_never_cut(row, reason):
    assert row.reason == reason
