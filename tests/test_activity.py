"""Unit tests for the activity model: the state differ and the feed lines."""

from __future__ import annotations

import dataclasses
import subprocess
import sys

import pytest

from bricktop.activity import (
    ActivityEvent,
    StateDiffer,
    Transition,
    cluster_activity,
    run_activity,
)
from bricktop.services.databricks import ClusterRow, RunRow

NOW_MS = 1_700_000_000_000

Row = tuple[str, str]


def _differ() -> StateDiffer[Row]:
    """A differ over plain (key, state) pairs: it knows nothing about rows."""
    return StateDiffer(key=lambda row: row[0], state=lambda row: row[1])


def test_first_sight_has_no_previous_state():
    rows = [("b", "RUNNING"), ("a", "TERMINATED")]
    assert _differ().diff(rows) == [
        Transition(key="b", prev=None, new="RUNNING", row=rows[0]),
        Transition(key="a", prev=None, new="TERMINATED", row=rows[1]),
    ]


def test_unchanged_state_gives_nothing():
    differ = _differ()
    differ.diff([("a", "RUNNING")])
    assert differ.diff([("a", "RUNNING")]) == []
    assert differ.diff([("a", "RUNNING")]) == []


def test_changed_state_gives_prev_and_new_and_carries_the_row():
    differ = _differ()
    differ.diff([("a", "PENDING"), ("b", "RUNNING"), ("c", "RUNNING")])
    rows = [("a", "RUNNING"), ("b", "RUNNING"), ("c", "TERMINATING")]
    transitions = differ.diff(rows)
    assert transitions == [
        Transition(key="a", prev="PENDING", new="RUNNING", row=rows[0]),
        Transition(key="c", prev="RUNNING", new="TERMINATING", row=rows[2]),
    ]
    assert transitions[0].row is rows[0]
    assert transitions[1].row is rows[2]
    # The new states are remembered, not the ones from the first call.
    assert differ.diff([("a", "PENDING")]) == [
        Transition(key="a", prev="RUNNING", new="PENDING", row=("a", "PENDING"))
    ]


def test_key_that_vanishes_and_returns_is_first_seen_again():
    differ = _differ()
    differ.diff([("a", "RUNNING"), ("b", "RUNNING")])
    assert differ.diff([("b", "RUNNING")]) == []
    assert differ.diff([("a", "RUNNING"), ("b", "RUNNING")]) == [
        Transition(key="a", prev=None, new="RUNNING", row=("a", "RUNNING"))
    ]


def test_repeated_key_counts_once_with_its_last_row():
    rows = [("a", "PENDING"), ("b", "RUNNING"), ("a", "RUNNING")]
    assert _differ().diff(rows) == [
        Transition(key="a", prev=None, new="RUNNING", row=rows[2]),
        Transition(key="b", prev=None, new="RUNNING", row=rows[1]),
    ]


def test_reset_forgets_every_state():
    differ = _differ()
    rows = [("a", "RUNNING"), ("b", "TERMINATED")]
    first = differ.diff(rows)
    assert len(first) == 2
    assert differ.diff(rows) == []
    differ.reset()
    assert differ.diff(rows) == first


def test_transition_is_frozen():
    transition = Transition(key="a", prev=None, new="RUNNING", row=("a", "RUNNING"))
    with pytest.raises(dataclasses.FrozenInstanceError):
        transition.new = "TERMINATED"  # type: ignore[misc]


def _cluster(cluster_id: str, state: str) -> ClusterRow:
    return ClusterRow(
        cluster_id=cluster_id,
        name="eng-shared",
        state=state,
        workers=2,
        min_workers=None,
        max_workers=None,
        dbr="14.3.x-scala2.12",
        node_type="i3.xlarge",
        creator="me@example.com",
        start_time_ms=None,
        last_restarted_ms=None,
        last_activity_ms=None,
        source="UI",
        raw=None,
    )


def _run(run_id: int, state: str) -> RunRow:
    return RunRow(
        run_id=run_id,
        job_id=42,
        run_name="nightly-etl",
        job_name="nightly-etl",
        lifecycle_state=state,
        result_state="",
        start_time_ms=None,
        end_time_ms=None,
        setup_ms=0,
        execution_ms=0,
        cleanup_ms=0,
        cluster_id=None,
        trigger="PERIODIC",
        run_page_url="https://dbc.example/#job/42/run/884213",
        creator="me@example.com",
        raw=None,
    )


def _cluster_transition(
    prev: str | None, new: str, cluster_id: str = "0512-abc"
) -> Transition[ClusterRow]:
    return Transition(key=cluster_id, prev=prev, new=new, row=_cluster(cluster_id, new))


def _run_transition(prev: str | None, new: str) -> Transition[RunRow]:
    return Transition(key="884213", prev=prev, new=new, row=_run(884213, new))


@pytest.mark.parametrize("state", ["PENDING", "RUNNING", "RESTARTING"])
def test_cluster_first_seen_in_a_transient_state(state):
    event = cluster_activity(_cluster_transition(None, state), NOW_MS)
    assert event == ActivityEvent(
        timestamp_ms=NOW_MS,
        entity="0512-abc",
        kind="CLUSTER",
        summary=f"first seen as {state}",
    )


@pytest.mark.parametrize(
    "state",
    ["TERMINATED", "TERMINATING", "RESIZING", "ERROR", "UNKNOWN", "QUEUED", ""],
)
def test_cluster_first_seen_in_any_other_state_is_no_event(state):
    assert cluster_activity(_cluster_transition(None, state), NOW_MS) is None


@pytest.mark.parametrize(
    ("prev", "new"),
    [("PENDING", "RUNNING"), ("RUNNING", "TERMINATING"), ("TERMINATING", "TERMINATED")],
)
def test_cluster_change_reads_prev_then_new(prev, new):
    event = cluster_activity(_cluster_transition(prev, new), NOW_MS)
    assert event == ActivityEvent(
        timestamp_ms=NOW_MS,
        entity="0512-abc",
        kind="CLUSTER",
        summary=f"{prev} -> {new}",
    )


def test_cluster_entity_is_the_last_12_characters_of_the_id():
    transition = _cluster_transition(None, "RUNNING", "0512-123456-abcdefgh")
    event = cluster_activity(transition, NOW_MS)
    assert event is not None
    assert event.entity == "456-abcdefgh"


@pytest.mark.parametrize("state", ["PENDING", "RUNNING", "QUEUED"])
def test_run_first_seen_in_a_transient_state(state):
    event = run_activity(_run_transition(None, state), NOW_MS)
    assert event == ActivityEvent(
        timestamp_ms=NOW_MS,
        entity="run 884213",
        kind="RUN",
        summary=f"first seen as {state}",
    )


@pytest.mark.parametrize(
    "state",
    [
        "TERMINATED",
        "TERMINATING",
        "SKIPPED",
        "INTERNAL_ERROR",
        "BLOCKED",
        "WAITING_FOR_RETRY",
        "RESTARTING",
        "",
    ],
)
def test_run_first_seen_in_any_other_state_is_no_event(state):
    assert run_activity(_run_transition(None, state), NOW_MS) is None


@pytest.mark.parametrize(
    ("prev", "new"),
    [("QUEUED", "RUNNING"), ("RUNNING", "TERMINATING"), ("TERMINATING", "TERMINATED")],
)
def test_run_change_reads_prev_then_new(prev, new):
    event = run_activity(_run_transition(prev, new), NOW_MS)
    assert event == ActivityEvent(
        timestamp_ms=NOW_MS,
        entity="run 884213",
        kind="RUN",
        summary=f"{prev} -> {new}",
    )


def test_module_imports_neither_the_widgets_nor_textual():
    # Other tests have already imported both, so ask a fresh interpreter.
    code = (
        "import sys\n"
        "import bricktop.activity\n"
        "print(sorted(m for m in sys.modules"
        " if m.split('.')[0] == 'textual' or m.startswith('bricktop.widgets')))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"
