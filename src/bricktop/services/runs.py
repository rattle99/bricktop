"""The runs fetch shared by the SDK and CLI transports.

The Jobs API cannot filter runs by user, so a refresh reads two bounded
lists, the active runs and the runs started inside a time window, and keeps
the current user's rows from each. merge_runs joins the two.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bricktop.services.databricks import RunRow

RUN_WINDOW_MS = 24 * 60 * 60 * 1000

# Per query. A busy workspace can start more runs than this inside the window,
# and reading them all on every refresh tick is what the cap is there to stop.
MAX_RUNS_SCANNED = 500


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
