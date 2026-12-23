"""Tests for the events the Clusters panel holds: when to read, what is kept."""

from __future__ import annotations

import pytest

from bricktop.services.databricks import ClusterEventRow
from bricktop.services.events import HeldEvents
from tests.helpers import FakeClock

HOLD = 60
OLD = (ClusterEventRow(1, "RESIZING", "", ""),)
NEW = (ClusterEventRow(2, "RUNNING", "", ""),)


def test_read_is_due_unless_one_is_under_way():
    held = HeldEvents(HOLD, FakeClock(1000.0))
    assert held.due("a") and held.shown("a") == "reading"
    held.begin("a")
    # Under way, for that cluster only; r reads it all the same.
    assert not held.due("a") and held.due("b") and held.due("a", force=True)


@pytest.mark.parametrize(
    ("reads", "later", "due", "shown"),
    [
        # Held for the hold, to the second; past it a read is due, and the
        # events stay on show until it lands.
        ([OLD], HOLD, False, OLD),
        ([OLD], HOLD + 1, True, OLD),
        # A failure is held the same, so it is read again once per hold.
        ([None], HOLD, False, "failed"),
        ([None], HOLD + 1, True, "failed"),
        # A failure after a result leaves the result on show.
        ([OLD, None], 0, False, OLD),
    ],
)
def test_each_read_is_held_for_the_hold_whether_it_brought_events_or_not(
    reads, later, due, shown
):
    clock = FakeClock(1000.0)
    held = HeldEvents(HOLD, clock)
    for events in reads:
        assert held.end("a", events, held.begin("a"))
    clock.now += later
    assert held.due("a") is due and held.shown("a") == shown
    # r reads at once, whatever is held.
    assert held.due("a", force=True)


def test_result_of_a_read_that_began_before_the_one_held_is_ignored():
    clock = FakeClock(1000.0)
    held = HeldEvents(HOLD, clock)
    first = held.begin("a")
    clock.now += 1
    assert held.end("a", NEW, held.begin("a"))
    assert not held.end("a", OLD, first)
    assert not held.end("a", None, first)
    assert held.shown("a") == NEW


def test_events_older_than_the_hold_go_when_others_are_stored():
    clock = FakeClock(1000.0)
    held = HeldEvents(HOLD, clock)
    held.end("a", OLD, held.begin("a"))
    clock.now += HOLD
    held.end("b", NEW, held.begin("b"))
    clock.now += 1
    held.end("c", NEW, held.begin("c"))
    assert [held.shown(cid) for cid in "abc"] == ["reading", NEW, NEW]
