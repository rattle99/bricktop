"""Unit tests for the activity model: the differ, the labels, the feed lines."""

from __future__ import annotations

import dataclasses
import subprocess
import sys
from types import SimpleNamespace

import pytest
from rich.text import Text

from bricktop.activity import (
    ActivityEvent,
    StateDiffer,
    Transition,
    cluster_activity,
    cluster_labels,
    entity_labels,
    run_activity,
    run_labels,
)
from bricktop.services.databricks import ClusterRow, RunRow
from bricktop.widgets.activity_pane import ActivityPane, _entity_color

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


def test_quiet_reset_takes_the_next_rows_in_without_reporting_them():
    differ = _differ()
    differ.reset(quiet=True)
    assert differ.diff([("a", "RUNNING")]) == []
    rows = [("a", "TERMINATED"), ("b", "RUNNING")]
    assert differ.diff(rows) == [
        Transition(key="a", prev="RUNNING", new="TERMINATED", row=rows[0]),
        Transition(key="b", prev=None, new="RUNNING", row=rows[1]),
    ]


def test_transition_is_frozen():
    transition = Transition(key="a", prev=None, new="RUNNING", row=("a", "RUNNING"))
    with pytest.raises(dataclasses.FrozenInstanceError):
        transition.new = "TERMINATED"  # type: ignore[misc]


def _cluster(cluster_id: str, state: str, name: str = "eng-shared") -> ClusterRow:
    return ClusterRow(
        cluster_id=cluster_id,
        name=name,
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


def _run(run_id: int, state: str, name: str = "nightly-etl") -> RunRow:
    return RunRow(
        run_id=run_id,
        job_id=42,
        run_name=name,
        job_name=name,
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


def _labels(rows: list[Row]) -> dict[str, str]:
    """Labels over plain (key, name) pairs, with a fallback that stands out."""
    return entity_labels(
        rows,
        key=lambda row: row[0],
        name=lambda row: row[1],
        fallback=lambda key: f"<{key}>",
    )


def test_label_is_the_name_while_no_other_row_has_it():
    rows = [("0512-aaaa1111", "eng-shared"), ("0512-bbbb2222", "ml-train")]
    assert _labels(rows) == {
        "0512-aaaa1111": "eng-shared",
        "0512-bbbb2222": "ml-train",
    }


def test_shared_name_gets_the_last_4_characters_of_each_key():
    rows = [
        ("0512-aaaa1111", "eng-shared"),
        ("0512-bbbb2222", "ml-train"),
        ("0512-cccc3333", "eng-shared"),
        ("0512-dddd4444", "eng-shared"),
    ]
    assert _labels(rows) == {
        "0512-aaaa1111": "eng-shared #1111",
        "0512-bbbb2222": "ml-train",
        "0512-cccc3333": "eng-shared #3333",
        "0512-dddd4444": "eng-shared #4444",
    }


@pytest.mark.parametrize("name", ["", "   ", "(unnamed)", " (unnamed)\n"])
def test_row_without_a_usable_name_gets_the_fallback(name):
    rows = [("0512-aaaa1111", name), ("0512-bbbb2222", "ml-train")]
    assert _labels(rows) == {
        "0512-aaaa1111": "<0512-aaaa1111>",
        "0512-bbbb2222": "ml-train",
    }


def test_rows_without_a_name_do_not_share_one():
    rows = [
        ("0512-aaaa1111", "(unnamed)"),
        ("0512-bbbb2222", "(unnamed)"),
        ("0512-cccc3333", ""),
        ("0512-dddd4444", ""),
    ]
    assert _labels(rows) == {key: f"<{key}>" for key, _ in rows}


def test_repeated_key_is_one_row_with_its_last_name():
    rows = [
        ("0512-aaaa1111", "eng-old"),
        ("0512-bbbb2222", "ml-train"),
        ("0512-aaaa1111", "eng-shared"),
        ("0512-aaaa1111", "eng-shared"),
    ]
    # Listed twice under one name, yet still the only row that has it.
    assert _labels(rows) == {
        "0512-aaaa1111": "eng-shared",
        "0512-bbbb2222": "ml-train",
    }


def test_label_is_one_line_and_names_are_compared_as_shown():
    rows = [("0512-aaaa1111", " nightly\n etl\t"), ("0512-bbbb2222", "nightly etl")]
    assert _labels(rows) == {
        "0512-aaaa1111": "nightly etl #1111",
        "0512-bbbb2222": "nightly etl #2222",
    }


def test_labels_of_no_rows():
    assert _labels([]) == {}


def test_cluster_labels_go_by_cluster_id_and_name():
    rows = [
        _cluster("0512-123456-abcdefgh", "RUNNING"),
        _cluster("0513-123456-ijklmnop", "TERMINATED"),
        _cluster("0514-123456-qrstuvwx", "RUNNING", name="ml-train"),
        _cluster("0515-123456-yzabcdef", "PENDING", name="(unnamed)"),
    ]
    assert cluster_labels(rows) == {
        "0512-123456-abcdefgh": "eng-shared #efgh",
        "0513-123456-ijklmnop": "eng-shared #mnop",
        "0514-123456-qrstuvwx": "ml-train",
        # Without a name: the last 12 characters of the id.
        "0515-123456-yzabcdef": "456-yzabcdef",
    }


def test_run_labels_go_by_run_id_and_run_name():
    rows = [
        _run(884213, "RUNNING"),
        _run(884214, "TERMINATED"),
        _run(884300, "QUEUED", name="adhoc-export"),
        _run(884301, "RUNNING", name=""),
    ]
    assert run_labels(rows) == {
        "884213": "nightly-etl #4213",
        "884214": "nightly-etl #4214",
        "884300": "adhoc-export",
        "884301": "run 884301",
    }


@pytest.mark.parametrize("state", ["PENDING", "RUNNING", "RESTARTING"])
def test_cluster_first_seen_in_a_transient_state(state):
    event = cluster_activity(_cluster_transition(None, state), "eng-shared", NOW_MS)
    assert event == ActivityEvent(
        timestamp_ms=NOW_MS,
        key="0512-abc",
        entity="eng-shared",
        kind="CLUSTER",
        summary=f"first seen as {state}",
    )


@pytest.mark.parametrize(
    "state",
    ["TERMINATED", "TERMINATING", "RESIZING", "ERROR", "UNKNOWN", "QUEUED", ""],
)
def test_cluster_first_seen_in_any_other_state_is_no_event(state):
    transition = _cluster_transition(None, state)
    assert cluster_activity(transition, "eng-shared", NOW_MS) is None


@pytest.mark.parametrize(
    ("prev", "new"),
    [("PENDING", "RUNNING"), ("RUNNING", "TERMINATING"), ("TERMINATING", "TERMINATED")],
)
def test_cluster_change_reads_prev_then_new(prev, new):
    event = cluster_activity(_cluster_transition(prev, new), "eng-shared", NOW_MS)
    assert event == ActivityEvent(
        timestamp_ms=NOW_MS,
        key="0512-abc",
        entity="eng-shared",
        kind="CLUSTER",
        summary=f"{prev} -> {new}",
    )


def test_cluster_line_carries_the_label_it_is_given():
    transition = _cluster_transition(None, "RUNNING", "0512-123456-abcdefgh")
    event = cluster_activity(transition, "eng-shared #efgh", NOW_MS)
    assert event is not None
    assert event.entity == "eng-shared #efgh"
    # The key stays the id, whatever the cluster is called at the time.
    assert event.key == "0512-123456-abcdefgh"


@pytest.mark.parametrize("state", ["PENDING", "RUNNING", "QUEUED"])
def test_run_first_seen_in_a_transient_state(state):
    event = run_activity(_run_transition(None, state), "nightly-etl", NOW_MS)
    assert event == ActivityEvent(
        timestamp_ms=NOW_MS,
        key="884213",
        entity="nightly-etl",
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
    assert run_activity(_run_transition(None, state), "nightly-etl", NOW_MS) is None


@pytest.mark.parametrize(
    ("prev", "new"),
    [("QUEUED", "RUNNING"), ("RUNNING", "TERMINATING"), ("TERMINATING", "TERMINATED")],
)
def test_run_change_reads_prev_then_new(prev, new):
    event = run_activity(_run_transition(prev, new), "nightly-etl", NOW_MS)
    assert event == ActivityEvent(
        timestamp_ms=NOW_MS,
        key="884213",
        entity="nightly-etl",
        kind="RUN",
        summary=f"{prev} -> {new}",
    )


def test_run_line_carries_the_label_it_is_given():
    event = run_activity(_run_transition("QUEUED", "RUNNING"), "run 884213", NOW_MS)
    assert event is not None
    assert event.entity == "run 884213"
    assert event.key == "884213"


def test_feed_line_keeps_its_colour_when_its_label_changes(monkeypatch):
    pane = ActivityPane()
    lines: list[Text] = []
    log = SimpleNamespace(write=lines.append)
    monkeypatch.setattr(pane, "query_one", lambda *_: log)
    labels = ("eng-shared", "eng-shared #1111")
    # The label gains a suffix once another cluster takes the same name.
    pane.merge(
        [
            ActivityEvent(NOW_MS + i, "0512-aaaa1111", label, "CLUSTER", "RESIZING")
            for i, label in enumerate(labels)
        ]
    )

    colours = [
        str(span.style)
        for line, label in zip(lines, labels, strict=True)
        for span in line.spans
        if line.plain[span.start : span.end] == label
    ]
    assert colours == [_entity_color("0512-aaaa1111")] * 2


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
