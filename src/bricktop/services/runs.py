"""The runs fetch shared by the SDK and CLI transports.

The Jobs API cannot filter runs by user, so a client reads two bounded lists,
the active runs and the runs started inside a time window, whoever created
them, each as a RunsResult. Finished runs do not change, so the caller scans
the window less often than it reads the active runs, and WindowScan holds the
scan in between. combine_runs joins the scan held with a newer list of the
active runs, and the caller keeps the rows it wants to show.

A run that started before the window is in neither list once it finishes, and
a run that finished after the scan is left out of the combined rows.
RunTracker asks for such a run by id, so what it returns contains:

- the rows it was given,
- the runs an earlier call had as active that finished since and were not
  listed again, until one window after their end.

Each list stops at MAX_RUNS_SCANNED, and a RunsResult says when one did. A run
past that cap is shown only while the tracker follows it, which starts when a
list shows it as active.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bricktop.services.text import short_error

if TYPE_CHECKING:
    from bricktop.services.databricks import RunRow

log = logging.getLogger(__name__)

# The window of the default config, for a caller without a setting of its own.
DEFAULT_RUN_WINDOW_MS = 72 * 60 * 60 * 1000

# How long a scan of the run window is held. Finished runs do not change, so
# only the active runs are read on every tick. Known and accepted: a run that
# starts and finishes between two ticks is on no list until the next scan, so
# it shows up to this much later.
WINDOW_RESCAN_SECONDS = 60

# Per query. A busy workspace can start more runs than this inside the window,
# and reading them all on a refresh tick is what the cap is there to stop.
MAX_RUNS_SCANNED = 500

# Per settle. Each lookup is a request of its own on the refresh tick.
MAX_RUN_LOOKUPS = 20

# In a row, for one run. A lookup that keeps failing, as for a run the user
# may no longer read, would otherwise be repeated on every tick.
MAX_LOOKUP_FAILURES = 3

# The states the active-only listing holds; a run in any other is never on it.
ACTIVE_ONLY_STATES = frozenset({"QUEUED", "PENDING", "RUNNING", "TERMINATING"})


@dataclass(frozen=True)
class RunsResult:
    """The runs one fetch listed, of any creator.

    truncated says that a list stopped at MAX_RUNS_SCANNED, so the workspace
    may hold runs that rows lacks.
    """

    rows: list[RunRow]
    truncated: bool = False


def merge_runs(window: Iterable[RunRow], active: Iterable[RunRow]) -> list[RunRow]:
    """One row per run_id, the active copy winning, newest start first.

    Runs without a start time come last. Equal start times go by run_id,
    highest first.
    """
    by_id = {r.run_id: r for r in window}
    by_id.update((r.run_id, r) for r in active)
    return sorted(
        by_id.values(),
        key=lambda r: (r.start_time_ms is not None, r.start_time_ms or 0, r.run_id),
        reverse=True,
    )


def combine_runs(window: RunsResult, active: RunsResult) -> RunsResult:
    """A scan of the window joined with a list of the active runs read after it.

    A run the scan has in one of ACTIVE_ONLY_STATES that the list lacks has
    left them since, so the row of the scan is stale and left out; RunTracker
    looks such a run up. A list that was cut off proves no such thing, so
    every row is kept then.
    """
    rows = window.rows
    if not active.truncated:
        listed = {r.run_id for r in active.rows}
        rows = [
            r
            for r in rows
            if r.lifecycle_state not in ACTIVE_ONLY_STATES or r.run_id in listed
        ]
    truncated = window.truncated or active.truncated
    return RunsResult(merge_runs(rows, active.rows), truncated)


class WindowScan:
    """The latest scan of the run window, shared by the workers that fetch runs.

    A scan is held for hold_seconds by clock, from when it began.
    """

    def __init__(self, hold_seconds: float, clock: Callable[[], float]) -> None:
        self._hold_seconds = hold_seconds
        self._clock = clock
        # The latest scan, None before the first, when by the clock it began,
        # and how many scans are in flight. The runs workers share the three
        # and can overlap, hence the lock.
        self._scan: RunsResult | None = None
        self._at = 0.0
        self._scans = 0
        self._lock = threading.Lock()

    def get(self, scan: Callable[[], RunsResult], rescan: bool) -> RunsResult | None:
        """The scan that is held, or a new one from scan when it is due.

        For worker threads. A scan is due when none is held or the one held is
        older than hold_seconds, and starts unless another is in flight;
        rescan starts one regardless. None means that no scan is held yet and
        the one in flight is another worker's.
        """
        began = self._clock()
        with self._lock:
            held = self._scan
            due = held is None or began - self._at > self._hold_seconds
            if not rescan and (self._scans or not due):
                return held
            self._scans += 1
        try:
            result = scan()
        except BaseException:
            with self._lock:
                self._scans -= 1
            raise
        with self._lock:
            self._scans -= 1
            # A thread worker cannot be cancelled, so one that began later
            # may have stored its scan by now. The later scan is kept.
            if self._scan is None or self._at <= began:
                self._scan, self._at = result, began
        return result


@dataclass(frozen=True)
class RunLookups:
    """What looking runs up by id brought.

    found holds the rows read, gone the ids of the runs the workspace no
    longer has, and unreadable the ids of those whose lookup raised, each
    with the reason, trimmed by short_error.
    """

    found: list[RunRow]
    gone: list[int]
    unreadable: dict[int, str]


def look_up_runs(
    run_ids: Iterable[int], fetch_one: Callable[[int], RunRow | None]
) -> RunLookups:
    """Ask fetch_one for each of run_ids in turn; a lookup that raises is noted."""
    found: list[RunRow] = []
    gone: list[int] = []
    unreadable: dict[int, str] = {}
    for run_id in run_ids:
        try:
            row = fetch_one(run_id)
        except Exception as exc:  # noqa: BLE001
            unreadable[run_id] = short_error(exc)
            continue
        if row is None:
            gone.append(run_id)
        else:
            found.append(row)
    return RunLookups(found, gone, unreadable)


class RunTracker:
    """Follows the runs that drop out of the lists.

    One tracker serves one view of the runs: whoever changes which rows are
    passed to settle starts a new one. Between calls it carries the active
    runs of the previous result and the finished rows it looked up.
    window_ms is the window the runs are fetched with.
    """

    def __init__(self, window_ms: int) -> None:
        self._window_ms = window_ms
        # Thread workers cannot be cancelled, so an old fetch can still be
        # running when the next one starts.
        self._lock = threading.Lock()
        # In lookup order: a run that had to wait is asked for first. Each
        # with the number of its lookups that failed in a row.
        self._active: dict[int, int] = {}
        # Each finished row with the time after which it is dropped.
        self._finished: dict[int, tuple[RunRow, int]] = {}

    def settle(
        self,
        rows: Iterable[RunRow],
        fetch_one: Callable[[int], RunRow | None],
        now_ms: int,
    ) -> list[RunRow]:
        """rows, plus the runs the previous result had as active that rows lack.

        fetch_one is asked for each of those, MAX_RUN_LOOKUPS at most per
        call. A run it returns finished is kept and returned until one window
        after its end, or after now_ms when it has no end time.
        A run it returns still active is returned and asked for again next
        time, and None forgets the run. A lookup that raises, or that did not
        fit in this call, is made on the next one, but a run is forgotten
        once MAX_LOOKUP_FAILURES of its lookups in a row have raised.
        """
        rows = list(rows)
        seen = {r.run_id for r in rows}
        with self._lock:
            missing = [run_id for run_id in self._active if run_id not in seen]
        asked = missing[:MAX_RUN_LOOKUPS]
        found: list[RunRow] = []
        failed: list[int] = []
        # Outside the lock, so a slow lookup does not hold up another worker.
        for run_id in asked:
            try:
                row = fetch_one(run_id)
            except Exception as exc:  # noqa: BLE001
                log.debug("lookup of run %d failed: %s", run_id, exc)
                failed.append(run_id)
                continue
            if row is not None:
                found.append(row)
        with self._lock:
            for run_id in seen:
                self._finished.pop(run_id, None)
            for row in found:
                if not row.is_active:
                    ended_ms = row.end_time_ms or now_ms
                    self._finished[row.run_id] = (row, ended_ms + self._window_ms)
            self._finished = {
                run_id: kept
                for run_id, kept in self._finished.items()
                if now_ms <= kept[1]
            }
            kept_rows = [row for row, _ in self._finished.values()]
            # found goes in too: a run that ended longer ago than the window
            # is not kept, but this result still reports how it ended.
            result = merge_runs([*found, *kept_rows], rows)
            failures = {run_id: self._active.get(run_id, 0) + 1 for run_id in failed}
            for run_id in (*seen, *asked):
                self._active.pop(run_id, None)
            # Re-added at the end, behind the runs that are still waiting.
            for run_id, count in failures.items():
                if count < MAX_LOOKUP_FAILURES:
                    self._active[run_id] = count
            for row in result:
                if row.is_active:
                    self._active[row.run_id] = 0
        return result
