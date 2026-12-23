"""Events read for the Clusters panel, held to show again without a request.

Imports nothing from the widgets or Textual.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bricktop.services.databricks import ClusterEventRow


class HeldEvents:
    """The events last read for each cluster, and the cluster being read.

    A read is held for hold_seconds by clock, from when it began. For the
    main thread only, so it has no lock.
    """

    def __init__(self, hold_seconds: float, clock: Callable[[], float]) -> None:
        self._hold_seconds = hold_seconds
        self._clock = clock
        # The events last read for each cluster, with when by the clock that
        # read began; entries older than the hold go as others come.
        self._held: dict[str, tuple[float, tuple[ClusterEventRow, ...]]] = {}
        # The cluster whose events are being read.
        self._reading: str | None = None

    def held(self, cluster_id: str) -> tuple[ClusterEventRow, ...] | None:
        """The events held for the cluster, however old; None when none are."""
        held = self._held.get(cluster_id)
        return None if held is None else held[1]

    def due(self, cluster_id: str) -> bool:
        """Whether to read the cluster: it is not being read, nor held recently."""
        return cluster_id != self._reading and not self._fresh(cluster_id)

    def _fresh(self, cluster_id: str) -> bool:
        """Whether the events held for the cluster are recent enough to show."""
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

        False when a read of the cluster that began later is held already:
        a thread worker cannot be cancelled, so the result of this one is
        dropped.
        """
        if self._reading == cluster_id:
            self._reading = None
        held = self._held.get(cluster_id)
        if held is not None and held[0] > began:
            return False
        if events is not None:
            now = self._clock()
            self._held = {
                cid: kept
                for cid, kept in self._held.items()
                if now - kept[0] <= self._hold_seconds
            }
            self._held[cluster_id] = (began, events)
        return True
