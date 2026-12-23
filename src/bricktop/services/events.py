"""Events read for the Clusters panel, held to show again without a request.

Imports nothing from the widgets or Textual.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from bricktop.services.databricks import ClusterEventRow


class HeldEvents:
    """The last read of each cluster, and the cluster being read.

    A read is held for hold_seconds by clock, from when it began, whether it
    brought events or failed: a cluster whose reads fail is read again once
    per hold, not on every refresh. For the main thread only, so it has no
    lock.
    """

    def __init__(self, hold_seconds: float, clock: Callable[[], float]) -> None:
        self._hold_seconds = hold_seconds
        self._clock = clock
        # The last read of each cluster: when it began by the clock, and the
        # events last read, which a read that failed leaves in place; None
        # when every read so far failed. Entries older than the hold go as
        # others come.
        self._held: dict[str, tuple[float, tuple[ClusterEventRow, ...] | None]] = {}
        # The cluster whose events are being read.
        self._reading: str | None = None

    def shown(
        self, cluster_id: str
    ) -> tuple[ClusterEventRow, ...] | Literal["reading", "failed"]:
        """What to show for the cluster: the events last read, however old.

        "failed" when its reads have failed and none brought events, and
        "reading" when no read of it has ended.
        """
        held = self._held.get(cluster_id)
        if held is None:
            return "reading"
        return "failed" if held[1] is None else held[1]

    def due(self, cluster_id: str, force: bool = False) -> bool:
        """Whether to read the cluster: it is not being read, nor held recently.

        force, as r asks, reads it whatever is held or under way.
        """
        return force or (cluster_id != self._reading and not self._fresh(cluster_id))

    def _fresh(self, cluster_id: str) -> bool:
        """Whether the last read of the cluster is recent enough to stand."""
        held = self._held.get(cluster_id)
        return held is not None and self._clock() - held[0] <= self._hold_seconds

    def begin(self, cluster_id: str) -> float:
        """Note a read of the cluster as begun; returns when, by the clock."""
        self._reading = cluster_id
        return self._clock()

    def end(
        self,
        cluster_id: str,
        events: tuple[ClusterEventRow, ...] | None,
        began: float,
    ) -> bool:
        """Take the events of a read that began at began; None when it failed.

        A failure is held as a result is, with the events of an earlier read
        kept on show. False when a read of the cluster that began later is
        held already: a thread worker cannot be cancelled, so the result of
        this one is dropped.
        """
        if self._reading == cluster_id:
            self._reading = None
        held = self._held.get(cluster_id)
        if held is not None and held[0] > began:
            return False
        if events is None and held is not None:
            events = held[1]
        now = self._clock()
        self._held = {
            cid: kept
            for cid, kept in self._held.items()
            if now - kept[0] <= self._hold_seconds
        }
        self._held[cluster_id] = (began, events)
        return True
