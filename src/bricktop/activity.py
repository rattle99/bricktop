"""Activity feed model: state transitions and the feed lines made from them.

Imports nothing from the widgets or Textual, so non-UI code can use it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from bricktop.services.text import UNNAMED

if TYPE_CHECKING:
    from bricktop.services.databricks import ClusterRow, RunRow, WarehouseRow

R = TypeVar("R")

# A row seen for the first time is only worth a line while it is in one of these.
CLUSTER_TRANSIENT_STATES = frozenset({"PENDING", "RUNNING", "RESTARTING"})
WAREHOUSE_TRANSIENT_STATES = frozenset({"STARTING", "RUNNING", "STOPPING"})
RUN_TRANSIENT_STATES = frozenset({"PENDING", "RUNNING", "QUEUED"})


@dataclass(frozen=True)
class ActivityEvent:
    timestamp_ms: int
    # The id of what the line is about. entity is its label, and that changes
    # when another row takes the same name, so lines are told apart by key.
    key: str
    entity: str
    kind: str
    summary: str


@dataclass(frozen=True)
class Transition(Generic[R]):
    """A row that is new (prev is None) or whose state changed."""

    key: str
    prev: str | None
    new: str
    row: R


class StateDiffer(Generic[R]):
    """Remembers the state of each row between calls and reports the changes."""

    def __init__(self, key: Callable[[R], str], state: Callable[[R], str]) -> None:
        self._key = key
        self._state = state
        self._states: dict[str, str] = {}
        self._quiet = False

    def diff(self, rows: Iterable[R]) -> list[Transition[R]]:
        """Transitions for the new and the changed rows, in row order.

        Keys absent from rows are forgotten, so a row that comes back later
        counts as new again. The first call after reset(quiet=True) remembers
        rows and returns nothing.
        """
        # A key repeated in rows counts once, with its last row.
        latest = {self._key(row): row for row in rows}
        states = {key: self._state(row) for key, row in latest.items()}
        out = [
            Transition(key=key, prev=self._states.get(key), new=new, row=latest[key])
            for key, new in states.items()
            if self._states.get(key) != new
        ]
        self._states = states
        if self._quiet:
            self._quiet = False
            return []
        return out

    def reset(self, quiet: bool = False) -> None:
        """Forget every row. With quiet, the next diff reports none of its rows."""
        self._states = {}
        self._quiet = quiet


def _summary(transition: Transition[Any], transient: frozenset[str]) -> str | None:
    if transition.prev is None:
        if transition.new in transient:
            return f"first seen as {transition.new}"
        return None
    return f"{transition.prev} -> {transition.new}"


def entity_labels(
    rows: Iterable[R],
    key: Callable[[R], str],
    name: Callable[[R], str],
    fallback: Callable[[str], str],
) -> dict[str, str]:
    """The feed label of every row, by key: its name, or fallback(key) without one.

    A name that two or more rows share gets the last 4 characters of the key
    added, as in "nightly-etl #4213".
    """
    # A key repeated in rows counts once, with its last row, as in StateDiffer.
    # Whitespace is collapsed because a label is part of a one-line entry.
    names = {key(row): " ".join(name(row).split()) for row in rows}
    shared = {text for text, count in Counter(names.values()).items() if count > 1}
    labels: dict[str, str] = {}
    for row_key, text in names.items():
        if not text or text == UNNAMED:
            labels[row_key] = fallback(row_key)
        elif text in shared:
            labels[row_key] = f"{text} #{row_key[-4:]}"
        else:
            labels[row_key] = text
    return labels


def cluster_labels(rows: Iterable[ClusterRow]) -> dict[str, str]:
    """Feed labels by cluster id; a cluster without a name gets the id's end."""
    return entity_labels(
        rows,
        key=lambda row: row.cluster_id,
        name=lambda row: row.name,
        fallback=lambda cluster_id: cluster_id[-12:],
    )


def warehouse_labels(rows: Iterable[WarehouseRow]) -> dict[str, str]:
    """Feed labels by warehouse id; a warehouse without a name gets its id."""
    return entity_labels(
        rows,
        key=lambda row: row.warehouse_id,
        name=lambda row: row.name,
        fallback=lambda warehouse_id: f"warehouse {warehouse_id}",
    )


def run_labels(rows: Iterable[RunRow]) -> dict[str, str]:
    """Feed labels by run id as text; a run without a name gets "run <id>"."""
    return entity_labels(
        rows,
        key=lambda row: str(row.run_id),
        name=lambda row: row.run_name,
        fallback=lambda run_id: f"run {run_id}",
    )


def cluster_activity(
    transition: Transition[ClusterRow], label: str, now_ms: int
) -> ActivityEvent | None:
    """Feed line for a cluster transition, or None when it is not worth one."""
    summary = _summary(transition, CLUSTER_TRANSIENT_STATES)
    if summary is None:
        return None
    return ActivityEvent(
        timestamp_ms=now_ms,
        key=transition.key,
        entity=label,
        kind="CLUSTER",
        summary=summary,
    )


def warehouse_activity(
    transition: Transition[WarehouseRow], label: str, now_ms: int
) -> ActivityEvent | None:
    """Feed line for a warehouse transition, or None when it is not worth one."""
    summary = _summary(transition, WAREHOUSE_TRANSIENT_STATES)
    if summary is None:
        return None
    return ActivityEvent(
        timestamp_ms=now_ms,
        key=transition.key,
        entity=label,
        kind="WAREHOUSE",
        summary=summary,
    )


def run_activity(
    transition: Transition[RunRow], label: str, now_ms: int
) -> ActivityEvent | None:
    """Feed line for a run transition, or None when it is not worth one."""
    summary = _summary(transition, RUN_TRANSIENT_STATES)
    if summary is None:
        return None
    return ActivityEvent(
        timestamp_ms=now_ms,
        key=transition.key,
        entity=label,
        kind="RUN",
        summary=summary,
    )
