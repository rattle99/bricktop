"""What needs attention in a workspace: running, failed, long and idle work.

One pure function decides what failed, idles and is up, once for the status
command and the interface. Imports nothing from the widgets or Textual, so code
outside the interface can use it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from bricktop import links
from bricktop.services.databricks import ClusterRow, RunRow, WarehouseRow
from bricktop.services.text import fmt_duration

# How far back a failed run still counts.
FAILED_WINDOW_MS = 24 * 60 * 60 * 1000


@dataclass(frozen=True)
class Summary:
    """The rows of one scope sorted into what is running, failed, long, idle and up.

    running: active runs, newest start first. failed: runs that failed inside
    FAILED_WINDOW_MS, newest end first. long: runs running far longer than
    their job usually takes (RunRow.is_long), the most seconds over first;
    they are in running too. Only a run that carries the usual duration of its
    job can be long. idle: clusters whose idle level is alert, longest idle
    first. up: alive clusters, longest uptime first. warehouses: running
    warehouses, by name. A warehouse reports no idle time, so none is ever
    among those that need attention.
    """

    running: list[RunRow]
    failed: list[RunRow]
    long: list[RunRow]
    idle: list[ClusterRow]
    up: list[ClusterRow]
    warehouses: list[WarehouseRow]

    @property
    def compute_up(self) -> int:
        """How much compute is up: clusters and warehouses alike."""
        return len(self.up) + len(self.warehouses)


def ended_ms(row: RunRow) -> int | None:
    """When the run ended, or started when the end is unknown."""
    return row.end_time_ms or row.start_time_ms


def summarize(
    clusters: Iterable[ClusterRow],
    runs: Iterable[RunRow],
    now_ms: int,
    *,
    warehouses: Iterable[WarehouseRow] = (),
) -> Summary:
    """Sort rows that are already filtered by scope into a Summary."""
    clusters, runs = list(clusters), list(runs)
    running = sorted(
        (r for r in runs if r.is_active),
        key=lambda r: (r.start_time_ms is not None, r.start_time_ms or 0, r.run_id),
        reverse=True,
    )
    failed = sorted(
        (
            r
            for r in runs
            if r.is_failed
            and (ended := ended_ms(r)) is not None
            and now_ms - ended <= FAILED_WINDOW_MS
        ),
        key=lambda r: (ended_ms(r) or 0, r.run_id),
        reverse=True,
    )
    long = sorted(
        (r for r in running if r.is_long),
        key=lambda r: ((r.duration_seconds or 0) - (r.usual_seconds or 0), r.run_id),
        reverse=True,
    )
    idle = sorted(
        (c for c in clusters if c.idle_level == "alert"),
        key=lambda c: c.idle_seconds or 0,
        reverse=True,
    )
    up = sorted(
        (c for c in clusters if c.is_alive),
        key=lambda c: c.uptime_seconds or 0,
        reverse=True,
    )
    warehouses_up = sorted(
        (w for w in warehouses if w.is_alive),
        key=lambda w: (w.name.casefold(), w.warehouse_id),
    )
    return Summary(
        running=running,
        failed=failed,
        long=long,
        idle=idle,
        up=up,
        warehouses=warehouses_up,
    )


def one_line(summary: Summary) -> str:
    """The summary as one short line, all four counts always present."""
    return (
        f"{len(summary.running)} running, {len(summary.failed)} failed, "
        f"{len(summary.idle)} idle, {summary.compute_up} up"
    )


def _iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    moment = datetime.fromtimestamp(ms // 1000, tz=UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def auto_stop(row: ClusterRow | WarehouseRow) -> str:
    """The auto-stop setting in minutes, as the workspace has it, or "off"."""
    limit = row.auto_stop_seconds
    return "off" if limit is None else f"{limit // 60}m"


def fmt_idle(seconds: int | None) -> str:
    """An idle time as bricktop writes it everywhere, like "42m" or "3h12m"."""
    # Whole minutes below an hour: the auto-stop it is held against is in
    # minutes too.
    if seconds is None or seconds >= 3600:
        return fmt_duration(seconds)
    return f"{seconds // 60}m"


def idle_reason(row: ClusterRow) -> str:
    """How long the cluster has been idle, against its auto-stop, as a sentence."""
    return f"idle {fmt_idle(row.idle_seconds)}, auto-stop {auto_stop(row)}"


def _failed_entry(row: RunRow) -> dict[str, Any]:
    return {
        "kind": "run",
        "id": row.run_id,
        "name": row.run_name,
        "state": row.shown_state,
        "reason": row.reason,
        "message": row.termination_message or row.state_message,
        "url": links.run_url(row),
    }


def _idle_entry(row: ClusterRow, host: str) -> dict[str, Any]:
    return {
        "kind": "cluster",
        "id": row.cluster_id,
        "name": row.name,
        "state": row.state,
        "reason": idle_reason(row),
        "message": "",
        "url": links.cluster_url(row, host),
    }


def _run_entry(row: RunRow) -> dict[str, Any]:
    return {
        "id": row.run_id,
        "name": row.run_name,
        "state": row.shown_state,
        "reason": row.reason,
        "started": _iso(row.start_time_ms),
        "url": links.run_url(row),
    }


def as_json(
    summary: Summary,
    *,
    host: str,
    user: str,
    scope: str,
    truncated: bool,
    now_ms: int,
) -> dict[str, Any]:
    """The summary as a dict for json.dumps, built from named row fields only."""
    attention = [_failed_entry(r) for r in summary.failed]
    attention += [_idle_entry(c, host) for c in summary.idle]
    return {
        "at": _iso(now_ms),
        "host": host,
        "user": user,
        "scope": scope,
        "truncated": truncated,
        "running": len(summary.running),
        "failed": len(summary.failed),
        "idle": len(summary.idle),
        "clusters_up": len(summary.up),
        "warehouses_up": len(summary.warehouses),
        "attention": attention,
        "runs": [_run_entry(r) for r in summary.running],
    }
