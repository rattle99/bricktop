"""What bricktop tells the user while it runs: a run failed or ended, a cluster idles.

This decides what is news and words it; showing it is up to the app. Imports
nothing from the widgets or Textual, so code outside the interface can use it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from bricktop.services.runs import MAX_LOOKUP_FAILURES
from bricktop.summary import idle_reason

if TYPE_CHECKING:
    from bricktop.services.databricks import ClusterRow, RunRow

# Every message starts with one of these, so a command that is handed it as
# an argument can never take it for an option.
RUN_FAILED = "Run failed: "
CLUSTER_IDLE = "Cluster idle: "
RUN_ENDED = "Run ended: "
WATCH_DROPPED = "Watch dropped: "

# What a watched run that the workspace no longer has is told with.
GONE = "no longer in the workspace"

# More runs than this failing in one fetch, as after a laptop wakes from
# sleep, are told in one notice.
MAX_RUN_NOTICES = 3

# The most runs watched at once.
MAX_WATCHED = 20

# What toggling the watch on a run did: it is watched now, or no longer, or
# it was refused because the run has ended or MAX_WATCHED are watched.
WatchChange = Literal["watched", "unwatched", "ended", "full"]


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


def _minutes(seconds: int) -> str:
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes}m{seconds:02d}s"


def _ended_run(row: RunRow) -> Notice:
    """The notice of a watched run that has ended: its result and how long it took."""
    text = f"{RUN_ENDED}{_run_name(row)}: {row.shown_state}"
    duration = row.duration_seconds
    if duration is not None:
        text += f" in {_minutes(duration)}"
    if row.is_failed:
        reason = row.reason
        text += f": {reason}" if reason else ""
        return Notice("error", text)
    return Notice("information", text)


def _idle_cluster(row: ClusterRow) -> Notice:
    name = _name(row.name, row.cluster_id)
    return Notice("warning", f"{CLUSTER_IDLE}{name}: {idle_reason(row)}")


class NoticeTracker:
    """Remembers what it was shown, so that only news gives a notice.

    One for the life of the app, fed every fetch of the rows to watch. What
    the first fetch of either kind holds was so before bricktop started, and
    is no news.

    It also holds the runs the user watches, by id, until each has ended and
    been told, or could not be read MAX_LOOKUP_FAILURES times in a row. Only
    in memory: a quit forgets them.
    """

    def __init__(self) -> None:
        # None until the first fetch of the kind.
        self._failed: set[int] | None = None
        self._idle: set[str] | None = None
        # The name each watched run is told by, as it was when watched.
        self._watched: dict[int, str] = {}
        # The lookups in a row that raised, per watched run.
        self._lookup_failures: dict[int, int] = {}

    @property
    def watched(self) -> frozenset[int]:
        """The ids of the runs watched now."""
        return frozenset(self._watched)

    def toggle_watch(self, row: RunRow) -> WatchChange:
        """Watch the run of row, or stop watching it; say which, or why not."""
        if row.run_id in self._watched:
            del self._watched[row.run_id]
            self._lookup_failures.pop(row.run_id, None)
            return "unwatched"
        if not row.is_active:
            return "ended"
        if len(self._watched) >= MAX_WATCHED:
            return "full"
        self._watched[row.run_id] = _run_name(row)
        return "watched"

    def for_runs(
        self,
        rows: Iterable[RunRow],
        gone: Iterable[int] = (),
        unreadable: Mapping[int, str] | None = None,
    ) -> list[Notice]:
        """A notice for each watched run that has ended, and each new failure.

        gone holds the ids of watched runs the workspace no longer has, and
        unreadable those whose lookup raised, with the reason. A
        watched run is told once, when it ends, and its watch is dropped; so
        is one whose lookup raised in MAX_LOOKUP_FAILURES calls in a row. Any
        other run gives a notice when it was not seen failed before; more
        than MAX_RUN_NOTICES of those share one. A failed run is remembered
        for good, so it is never told twice.
        """
        fetched = list(rows)
        # As before this call: a watched run that fails is told as ended only.
        watched = set(self._watched)
        ended = {
            r.run_id: r for r in fetched if r.run_id in watched and not r.is_active
        }
        told = [_ended_run(row) for row in ended.values()]
        lost = {run_id for run_id in gone if run_id in watched} - set(ended)
        told += [
            Notice("information", f"{RUN_ENDED}{self._watched[run_id]}: {GONE}")
            for run_id in sorted(lost)
        ]
        read = {r.run_id for r in fetched} | lost
        told += self._count_failures(unreadable or {}, read)
        for run_id in {*ended, *lost}:
            del self._watched[run_id]
        failed = {row.run_id: row for row in fetched if row.is_failed}
        if self._failed is None:
            # Silent for the failures only: a watch placed before this call
            # was asked for.
            self._failed = set(failed)
            return told
        new = [
            row
            for run_id, row in failed.items()
            if run_id not in self._failed and run_id not in watched
        ]
        self._failed.update(failed)
        if len(new) > MAX_RUN_NOTICES:
            names = ", ".join(_run_name(row) for row in new[:MAX_RUN_NOTICES])
            text = f"{RUN_FAILED}{len(new)} runs, among them {names}"
            return [*told, Notice("error", text)]
        return told + [_failed_run(row) for row in new]

    def _count_failures(
        self, unreadable: Mapping[int, str], read: set[int]
    ) -> list[Notice]:
        """Count the lookups that raised; give up the watches at the most.

        A watched run whose lookup did not raise in this call, as one that
        was read, starts again from none.
        """
        counts = {
            run_id: self._lookup_failures.get(run_id, 0) + 1
            for run_id in unreadable
            if run_id in self._watched and run_id not in read
        }
        given_up = sorted(r for r, n in counts.items() if n >= MAX_LOOKUP_FAILURES)
        self._lookup_failures = {
            r: n for r, n in counts.items() if n < MAX_LOOKUP_FAILURES
        }
        return [
            Notice(
                "warning",
                f"{WATCH_DROPPED}{self._watched.pop(run_id)}: "
                f"could not be read ({unreadable[run_id]})",
            )
            for run_id in given_up
        ]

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
