"""Unit tests for the activity model: the differ, the labels, the feed lines."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest
from rich.text import Text

from bricktop.activity import (
    CLUSTERS,
    RUNS,
    WAREHOUSES,
    ActivityEvent,
    RowKind,
    StateDiffer,
    Transition,
    changes,
    labels,
)
from bricktop.widgets.activity_pane import ActivityPane, _entity_color
from tests.helpers import FIXED_MS, cluster_row, run_row, warehouse_row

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


def test_changed_state_gives_prev_and_new_and_carries_the_row():
    differ = _differ()
    differ.diff([("a", "PENDING"), ("b", "RUNNING"), ("c", "RUNNING")])
    rows = [("a", "RUNNING"), ("b", "RUNNING"), ("c", "TERMINATING")]
    transitions = differ.diff(rows)
    # b kept its state, so it gives nothing.
    assert transitions == [
        Transition(key="a", prev="PENDING", new="RUNNING", row=rows[0]),
        Transition(key="c", prev="RUNNING", new="TERMINATING", row=rows[2]),
    ]
    assert transitions[0].row is rows[0]
    assert transitions[1].row is rows[2]
    assert differ.diff(rows) == []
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


def test_reset_forgets_every_state_and_a_quiet_one_reports_the_next_rows_not():
    differ = _differ()
    rows = [("a", "RUNNING"), ("b", "TERMINATED")]
    first = differ.diff(rows)
    differ.reset()
    assert differ.diff(rows) == first

    differ.reset(quiet=True)
    assert differ.diff([("a", "RUNNING")]) == []
    # b is forgotten too, so it comes back as first seen.
    rows = [("a", "TERMINATED"), ("b", "RUNNING")]
    assert differ.diff(rows) == [
        Transition(key="a", prev="RUNNING", new="TERMINATED", row=rows[0]),
        Transition(key="b", prev=None, new="RUNNING", row=rows[1]),
    ]


def test_transition_is_frozen():
    transition = Transition(key="a", prev=None, new="RUNNING", row=("a", "RUNNING"))
    with pytest.raises(dataclasses.FrozenInstanceError):
        transition.new = "TERMINATED"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([], {}),
        # A name that no other row has is the label; a shared one gets the
        # last 4 characters of each key.
        (
            [
                ("0512-aaaa1111", "eng-shared"),
                ("0512-bbbb2222", "ml-train"),
                ("0512-cccc3333", "eng-shared"),
                ("0512-dddd4444", "eng-shared"),
            ],
            {
                "0512-aaaa1111": "eng-shared #1111",
                "0512-bbbb2222": "ml-train",
                "0512-cccc3333": "eng-shared #3333",
                "0512-dddd4444": "eng-shared #4444",
            },
        ),
        # A row without a usable name gets the fallback, and such rows do
        # not share a name.
        (
            [
                ("0512-aaaa1111", ""),
                ("0512-bbbb2222", "   "),
                ("0512-cccc3333", "(unnamed)"),
                ("0512-dddd4444", " (unnamed)\n"),
                ("0512-eeee5555", ""),
            ],
            {
                "0512-aaaa1111": "<0512-aaaa1111>",
                "0512-bbbb2222": "<0512-bbbb2222>",
                "0512-cccc3333": "<0512-cccc3333>",
                "0512-dddd4444": "<0512-dddd4444>",
                "0512-eeee5555": "<0512-eeee5555>",
            },
        ),
        # A key listed twice is one row, under its last name.
        (
            [
                ("0512-aaaa1111", "eng-old"),
                ("0512-bbbb2222", "ml-train"),
                ("0512-aaaa1111", "eng-shared"),
                ("0512-aaaa1111", "eng-shared"),
            ],
            {"0512-aaaa1111": "eng-shared", "0512-bbbb2222": "ml-train"},
        ),
        # A label is one line, and names are compared as shown.
        (
            [("0512-aaaa1111", " nightly\n etl\t"), ("0512-bbbb2222", "nightly etl")],
            {
                "0512-aaaa1111": "nightly etl #1111",
                "0512-bbbb2222": "nightly etl #2222",
            },
        ),
    ],
)
def test_labels(rows: list[Row], expected: dict[str, str]):
    kind: RowKind[Row] = RowKind(
        word="PAIR",
        key=lambda row: row[0],
        state=lambda row: "",
        name=lambda row: row[1],
        fallback=lambda key: f"<{key}>",
        transient=frozenset(),
    )
    assert labels(kind, rows) == expected


@pytest.mark.parametrize(
    ("kind", "rows", "expected"),
    [
        (
            CLUSTERS,
            [
                cluster_row("0512-123456-abcdefgh"),
                cluster_row("0513-123456-ijklmnop", state="TERMINATED"),
                cluster_row("0514-123456-qrstuvwx", "ml-train"),
                cluster_row("0515-123456-yzabcdef", "(unnamed)", "PENDING"),
            ],
            {
                "0512-123456-abcdefgh": "eng-shared #efgh",
                "0513-123456-ijklmnop": "eng-shared #mnop",
                "0514-123456-qrstuvwx": "ml-train",
                # Without a name: the last 12 characters of the id.
                "0515-123456-yzabcdef": "456-yzabcdef",
            },
        ),
        (
            RUNS,
            [
                run_row(884213),
                run_row(884214, "TERMINATED"),
                run_row(884300, "QUEUED", run_name="adhoc-export"),
                run_row(884301, run_name=""),
            ],
            {
                "884213": "nightly-etl #4213",
                "884214": "nightly-etl #4214",
                "884300": "adhoc-export",
                "884301": "run 884301",
            },
        ),
        (
            WAREHOUSES,
            [warehouse_row("3f1c9a7be2d40586", "bi"), warehouse_row("8b20d6f4", "")],
            {"3f1c9a7be2d40586": "bi", "8b20d6f4": "warehouse 8b20d6f4"},
        ),
    ],
)
def test_labels_of_each_kind_go_by_id_and_name(kind, rows, expected):
    assert labels(kind, rows) == expected


CLUSTER_ON_THE_WAY = ("PENDING", "RUNNING", "RESTARTING")
CLUSTER_OTHER = (
    "TERMINATED", "TERMINATING", "RESIZING", "ERROR", "UNKNOWN", "QUEUED", ""
)
WAREHOUSE_ON_THE_WAY = ("STARTING", "RUNNING", "STOPPING")
WAREHOUSE_OTHER = ("STOPPED", "DELETING", "DELETED", "")
RUN_ON_THE_WAY = ("PENDING", "RUNNING", "QUEUED")
RUN_OTHER = (
    "TERMINATED", "TERMINATING", "SKIPPED", "INTERNAL_ERROR", "BLOCKED",
    "WAITING_FOR_RETRY", "RESTARTING", ""
)


@pytest.mark.parametrize(
    ("kind", "prev", "new", "summary"),
    [
        # Seen first in a state on the way to another: worth a line.
        *(("CLUSTER", None, s, f"first seen as {s}") for s in CLUSTER_ON_THE_WAY),
        *(("WAREHOUSE", None, s, f"first seen as {s}") for s in WAREHOUSE_ON_THE_WAY),
        *(("RUN", None, s, f"first seen as {s}") for s in RUN_ON_THE_WAY),
        # Seen first in any other state: no line.
        *(("CLUSTER", None, s, None) for s in CLUSTER_OTHER),
        *(("WAREHOUSE", None, s, None) for s in WAREHOUSE_OTHER),
        *(("RUN", None, s, None) for s in RUN_OTHER),
        ("CLUSTER", "PENDING", "RUNNING", "PENDING -> RUNNING"),
        ("CLUSTER", "RUNNING", "TERMINATING", "RUNNING -> TERMINATING"),
        ("CLUSTER", "TERMINATING", "TERMINATED", "TERMINATING -> TERMINATED"),
        ("WAREHOUSE", "STOPPED", "STARTING", "STOPPED -> STARTING"),
        ("RUN", "QUEUED", "RUNNING", "QUEUED -> RUNNING"),
        ("RUN", "RUNNING", "TERMINATING", "RUNNING -> TERMINATING"),
        ("RUN", "TERMINATING", "TERMINATED", "TERMINATING -> TERMINATED"),
    ],
)
def test_activity_of_a_transition(kind, prev, new, summary):
    row_kind, row, key, label = {
        "CLUSTER": (CLUSTERS, cluster_row, "0512-abc", "eng-shared"),
        "WAREHOUSE": (WAREHOUSES, warehouse_row, "3f1c9a7be2d40586", "reporting"),
        "RUN": (RUNS, run_row, "884213", "nightly-etl"),
    }[kind]
    field = "lifecycle_state" if kind == "RUN" else "state"
    differ = StateDiffer(row_kind.key, row_kind.state)
    if prev is not None:
        differ.diff([row(**{field: prev})])
    # The line carries the label of the row; the key stays the id.
    expected = [ActivityEvent(FIXED_MS, key, label, kind, summary)] if summary else []
    assert changes(row_kind, differ, [row(**{field: new})], FIXED_MS) == expected


def test_feed_line_keeps_its_colour_when_its_label_changes(monkeypatch):
    pane = ActivityPane()
    lines: list[Text] = []
    log = SimpleNamespace(write=lines.append)
    monkeypatch.setattr(pane, "query_one", lambda *_: log)
    labels = ("eng-shared", "eng-shared #1111")
    # The label gains a suffix once another cluster takes the same name.
    pane.merge(
        [
            ActivityEvent(FIXED_MS + i, "0512-aaaa1111", label, "CLUSTER", "RESIZING")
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
