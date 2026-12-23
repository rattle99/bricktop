"""Tests for the events the Clusters panel holds: when to read, what is kept."""

from __future__ import annotations

from bricktop.services.databricks import ClusterEventRow
from bricktop.services.events import HeldEvents
from tests.helpers import FakeClock

HOLD = 60
OLD = (ClusterEventRow(1, "RESIZING", "", ""),)
NEW = (ClusterEventRow(2, "RUNNING", "", ""),)


def test_read_is_due_unless_one_is_under_way_or_held_within_the_hold():
    clock = FakeClock(1000.0)
    held = HeldEvents(HOLD, clock)
    assert held.due("a")
    began = held.begin("a")
    # Under way, for that cluster only.
    assert not held.due("a") and held.due("b")
    # A read that failed holds nothing, so the next is due at once.
    assert held.end("a", None, began)
    assert held.due("a") and held.held("a") is None
    held.end("a", OLD, held.begin("a"))
    clock.now += HOLD
    assert not held.due("a")
    # Held longer than that, a read is due, and the events stay until it lands.
    clock.now += 1
    assert held.due("a") and held.held("a") == OLD


def test_result_of_a_read_that_began_before_the_one_held_is_ignored():
    clock = FakeClock(1000.0)
    held = HeldEvents(HOLD, clock)
    first = held.begin("a")
    clock.now += 1
    assert held.end("a", NEW, held.begin("a"))
    assert not held.end("a", OLD, first)
    assert not held.end("a", None, first)
    assert held.held("a") == NEW


def test_events_older_than_the_hold_go_when_others_are_stored():
    clock = FakeClock(1000.0)
    held = HeldEvents(HOLD, clock)
    held.end("a", OLD, held.begin("a"))
    clock.now += HOLD
    held.end("b", NEW, held.begin("b"))
    clock.now += 1
    held.end("c", NEW, held.begin("c"))
    assert [held.held(cid) for cid in "abc"] == [None, NEW, NEW]
