"""What bricktop tells the user while it runs: a run failed, a cluster sits idle.

This decides what is news and words it; showing it is up to the app. Imports
nothing from the widgets or Textual, so code outside the interface can use it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from bricktop.summary import idle_reason

if TYPE_CHECKING:
    from bricktop.services.databricks import ClusterRow, RunRow

# Every message starts with one of these, so a command that is handed it as
# an argument can never take it for an option.
RUN_FAILED = "Run failed: "
CLUSTER_IDLE = "Cluster idle: "

# More runs than this failing in one fetch, as after a laptop wakes from
# sleep, are told in one notice.
MAX_RUN_NOTICES = 3


@dataclass(frozen=True)
class Notice:
    """One thing to tell the user: how much it matters, and a line of text."""

    severity: Literal["information", "warning", "error"]
    message: str


def _name(name: str, fallback: str) -> str:
    """name on one line, single-spaced; fallback when that leaves nothing."""
    return " ".join(name.split()) or fallback


def _run_name(row: RunRow) -> str:
    return _name(row.run_name, f"run {row.run_id}")


def _failed_run(row: RunRow) -> Notice:
    reason = row.reason
    text = f"{_run_name(row)}: {reason}" if reason else _run_name(row)
    return Notice("error", RUN_FAILED + text)


def _idle_cluster(row: ClusterRow) -> Notice:
    name = _name(row.name, row.cluster_id)
    return Notice("warning", f"{CLUSTER_IDLE}{name}: {idle_reason(row)}")


class NoticeTracker:
    """Remembers what it was shown, so that only news gives a notice.

    One for the life of the app, fed every fetch of the rows to watch. What
    the first fetch of either kind holds was so before bricktop started, and
    is no news.
    """

    def __init__(self) -> None:
        # None until the first fetch of the kind.
        self._failed: set[int] | None = None
        self._idle: set[str] | None = None

    def for_runs(self, rows: Iterable[RunRow]) -> list[Notice]:
        """A notice for each run of a fetch that was not seen failed before.

        More than MAX_RUN_NOTICES of them share one notice. A failed run is
        remembered for good, so it is never told twice.
        """
        failed = {row.run_id: row for row in rows if row.is_failed}
        if self._failed is None:
            self._failed = set(failed)
            return []
        new = [row for run_id, row in failed.items() if run_id not in self._failed]
        self._failed.update(failed)
        if len(new) > MAX_RUN_NOTICES:
            names = ", ".join(_run_name(row) for row in new[:MAX_RUN_NOTICES])
            text = f"{RUN_FAILED}{len(new)} runs, among them {names}"
            return [Notice("error", text)]
        return [_failed_run(row) for row in new]

    def for_clusters(self, rows: Iterable[ClusterRow]) -> list[Notice]:
        """A notice for each cluster of a fetch that has reached the idle alert.

        A cluster that has left that level, used again or stopped, is
        forgotten, so its next idle spell is news again.
        """
        idle = {row.cluster_id: row for row in rows if row.idle_level == "alert"}
        before, self._idle = self._idle, set(idle)
        if before is None:
            return []
        return [
            _idle_cluster(row)
            for cluster_id, row in idle.items()
            if cluster_id not in before
        ]
