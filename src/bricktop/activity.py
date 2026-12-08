"""Activity feed model: state transitions and the feed lines made from them.

Imports nothing from the widgets or Textual, so non-UI code can use it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Generic, TypeVar

if TYPE_CHECKING:
    from bricktop.services.databricks import ClusterRow, RunRow

R = TypeVar("R")

# A row seen for the first time is only worth a line while it is in one of these.
CLUSTER_TRANSIENT_STATES = frozenset({"PENDING", "RUNNING", "RESTARTING"})
RUN_TRANSIENT_STATES = frozenset({"PENDING", "RUNNING", "QUEUED"})


@dataclass(frozen=True)
class ActivityEvent:
    timestamp_ms: int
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

    def diff(self, rows: Iterable[R]) -> list[Transition[R]]:
        """Transitions for the new and the changed rows, in row order.

        Keys absent from rows are forgotten, so a row that comes back later
        counts as new again.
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
        return out

    def reset(self) -> None:
        self._states = {}


def _summary(transition: Transition[Any], transient: frozenset[str]) -> str | None:
    if transition.prev is None:
        if transition.new in transient:
            return f"first seen as {transition.new}"
        return None
    return f"{transition.prev} -> {transition.new}"


def cluster_activity(
    transition: Transition[ClusterRow], now_ms: int
) -> ActivityEvent | None:
    """Feed line for a cluster transition, or None when it is not worth one."""
    summary = _summary(transition, CLUSTER_TRANSIENT_STATES)
    if summary is None:
        return None
    return ActivityEvent(
        timestamp_ms=now_ms,
        entity=transition.row.cluster_id[-12:],
        kind="CLUSTER",
        summary=summary,
    )


def run_activity(transition: Transition[RunRow], now_ms: int) -> ActivityEvent | None:
    """Feed line for a run transition, or None when it is not worth one."""
    summary = _summary(transition, RUN_TRANSIENT_STATES)
    if summary is None:
        return None
    return ActivityEvent(
        timestamp_ms=now_ms,
        entity=f"run {transition.row.run_id}",
        kind="RUN",
        summary=summary,
    )
