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
from bricktop.widgets.activity_pane import ActivityPane, _entity_color
from tests.helpers import cluster_row, run_row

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
    ("rows", "labels"),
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
def test_entity_labels(rows: list[Row], labels: dict[str, str]):
    assert (
        entity_labels(
            rows,
            key=lambda row: row[0],
            name=lambda row: row[1],
            fallback=lambda key: f"<{key}>",
        )
        == labels
    )


@pytest.mark.parametrize(
    ("labels", "rows", "expected"),
    [
        (
            cluster_labels,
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
            run_labels,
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
    ],
)
def test_cluster_and_run_labels_go_by_id_and_name(labels, rows, expected):
    assert labels(rows) == expected


CLUSTER_ON_THE_WAY = ("PENDING", "RUNNING", "RESTARTING")
CLUSTER_OTHER = (
    "TERMINATED", "TERMINATING", "RESIZING", "ERROR", "UNKNOWN", "QUEUED", ""
)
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
        *(("RUN", None, s, f"first seen as {s}") for s in RUN_ON_THE_WAY),
        # Seen first in any other state: no line.
        *(("CLUSTER", None, s, None) for s in CLUSTER_OTHER),
        *(("RUN", None, s, None) for s in RUN_OTHER),
        ("CLUSTER", "PENDING", "RUNNING", "PENDING -> RUNNING"),
        ("CLUSTER", "RUNNING", "TERMINATING", "RUNNING -> TERMINATING"),
        ("CLUSTER", "TERMINATING", "TERMINATED", "TERMINATING -> TERMINATED"),
        ("RUN", "QUEUED", "RUNNING", "QUEUED -> RUNNING"),
        ("RUN", "RUNNING", "TERMINATING", "RUNNING -> TERMINATING"),
        ("RUN", "TERMINATING", "TERMINATED", "TERMINATING -> TERMINATED"),
    ],
)
def test_activity_of_a_transition(kind, prev, new, summary):
    if kind == "CLUSTER":
        key, activity, row = "0512-abc", cluster_activity, cluster_row(state=new)
    else:
        key, activity, row = "884213", run_activity, run_row(884213, new)
    transition = Transition(key=key, prev=prev, new=new, row=row)
    # The line carries the label it is given; the key stays the id.
    expected = ActivityEvent(NOW_MS, key, "a label", kind, summary)
    assert activity(transition, "a label", NOW_MS) == (expected if summary else None)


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


@pytest.mark.parametrize(
    "module",
    [
        "bricktop.activity",
        "bricktop.summary",
        "bricktop.notices",
        "bricktop.services.run_detail",
    ],
)
def test_module_imports_neither_the_widgets_nor_textual(module):
    # Other tests have already imported both, so ask a fresh interpreter.
    code = (
        "import sys\n"
        f"import {module}\n"
        "print(sorted(m for m in sys.modules"
        " if m.split('.')[0] == 'textual' or m.startswith('bricktop.widgets')))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"
