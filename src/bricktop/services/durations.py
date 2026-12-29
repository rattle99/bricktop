"""How long the runs of a job usually take, read from its history and held per job.

Imports nothing from the widgets or Textual.
"""

from __future__ import annotations

import dataclasses
import itertools
import statistics
import threading
from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bricktop.services.databricks import RunLike, RunRow

# The history read asks for this many completed runs, so that USUAL_RUNS
# successful ones are found among the failures and cancellations.
HISTORY_READ_RUNS = 25

# The successful runs, newest first, whose median is the usual duration.
USUAL_RUNS = 10

# Fewer successful runs than this say too little to judge a run of the job by.
MIN_USUAL_RUNS = 5

# How long a read of a job's history stands: what is usual changes slowly.
USUAL_HOLD_SECONDS = 30 * 60

# A read that failed is held only this long, so the job is read again soon.
FAILED_HOLD_SECONDS = 5 * 60

# Per refresh. Each read is a request of its own, of about half a second.
MAX_READS_PER_REFRESH = 5

# A busy workspace can run more jobs than this within one hold.
MAX_JOBS_HELD = 500


def usual_seconds(runs: Iterable[RunLike]) -> int | None:
    """The median duration of the first USUAL_RUNS successful runs of runs.

    runs are a job's completed runs, newest first. None when fewer than
    MIN_USUAL_RUNS of them succeeded. The median of an even count is the mean
    of the two middle durations, rounded down.
    """
    durations = (
        r.duration_seconds
        for r in runs
        if r.result_state == "SUCCESS" and r.duration_seconds is not None
    )
    latest = list(itertools.islice(durations, USUAL_RUNS))
    if len(latest) < MIN_USUAL_RUNS:
        return None
    return int(statistics.median(latest))


class UsualDurations:
    """What is usual for each job read, and the jobs being read.

    A read is held from when it began by clock: one that brought runs for
    USUAL_HOLD_SECONDS, one that failed for FAILED_HOLD_SECONDS only, so that
    the job is read again soon. A failed read keeps the usual seconds an
    earlier read of the job found, however old, so that one error does not
    take the flag off a long run; without one the job stays unknown. The
    worker that reads the histories ends its reads here while the main thread
    begins them and reads what is usual, so it takes a lock.
    """

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        # The last read of each job: when it began by the clock, how long it
        # is held, and the usual seconds known (None when unknown). Entries
        # stay past their hold, since a job waiting for its turn to be read
        # again still shows what it knows; MAX_JOBS_HELD bounds them.
        self._held: dict[int, tuple[float, float, int | None]] = {}
        # The jobs whose history is being read.
        self._reading: set[int] = set()

    def begin_due(self, job_ids: Iterable[int]) -> list[tuple[int, float]]:
        """Begin a read of each job due; returns each with when its read began.

        Due are those among job_ids neither being read nor held recently, in
        the order given, at most MAX_READS_PER_REFRESH.
        """
        with self._lock:
            now = self._clock()
            due = (
                job_id
                for job_id in dict.fromkeys(job_ids)
                if job_id not in self._reading and not self._fresh(job_id, now)
            )
            begun = list(itertools.islice(due, MAX_READS_PER_REFRESH))
            self._reading.update(begun)
            return [(job_id, now) for job_id in begun]

    def _fresh(self, job_id: int, now: float) -> bool:
        """Whether the last read of the job is recent enough to stand."""
        held = self._held.get(job_id)
        return held is not None and now - held[0] <= held[1]

    def end(self, job_id: int, runs: Sequence[RunLike] | None, began: float) -> None:
        """Take the runs of a read that began at began; None when it failed.

        No later read of the job is held: begin_due leaves out a job that is
        being read, so two reads of one job never overlap.
        """
        with self._lock:
            self._reading.discard(job_id)
            if runs is None:
                held = self._held.get(job_id)
                earlier = None if held is None else held[2]
                self._held[job_id] = (began, FAILED_HOLD_SECONDS, earlier)
            else:
                usual = usual_seconds(runs)
                self._held[job_id] = (began, USUAL_HOLD_SECONDS, usual)
            while len(self._held) > MAX_JOBS_HELD:
                oldest = min(self._held, key=lambda jid: self._held[jid][0])
                del self._held[oldest]

    def with_usual(self, row: RunRow) -> RunRow:
        """row with the usual seconds held for its job, however old, when active.

        A run that is not active, or has no job history, has none:
        RunRow.is_long relies on that.
        """
        usual = None
        if row.is_active and row.has_history:
            with self._lock:
                held = self._held.get(row.job_id)
            usual = None if held is None else held[2]
        if usual == row.usual_seconds:
            return row
        return dataclasses.replace(row, usual_seconds=usual)
