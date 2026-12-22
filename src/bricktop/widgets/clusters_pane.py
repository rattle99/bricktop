"""Clusters tab: table of all-purpose clusters with a detail rail."""

from __future__ import annotations

from rich.text import Text

from bricktop.services.databricks import TERMINATED_CLUSTER_STATES, ClusterRow
from bricktop.widgets.formatting import (
    cell,
    esc,
    fmt_duration,
    fmt_started,
    fmt_workers,
    join_texts,
    short_user,
    state_cell,
)
from bricktop.widgets.table_pane import TablePane

STATE_STYLE = {
    "RUNNING": "bold green",
    "PENDING": "yellow",
    "RESTARTING": "yellow",
    "RESIZING": "yellow",
    "TERMINATING": "red",
    "TERMINATED": "dim",
    "ERROR": "bold red",
    "UNKNOWN": "dim",
}

IDLE_STYLE = {"warn": "yellow", "alert": "bold red"}


def _reason_lines(row: ClusterRow) -> list[str]:
    """The detail line on why the cluster is in its state; none for most."""
    if row.is_unhealthy:
        why = join_texts(row.termination_code, row.state_message)
    else:
        # Nothing to add here: this reason is a state message, all of it.
        why = row.reason
    if why:
        return [f"why: {esc(why)}"]
    if row.termination_code and row.state in TERMINATED_CLUSTER_STATES:
        # A normal end, such as INACTIVITY, is worth a line but is no problem.
        return [f"terminated: {esc(row.termination_code)}"]
    return []


def _started_lines(row: ClusterRow) -> list[str]:
    """The detail line on when the cluster started; none unless it is alive."""
    return [f"started: {fmt_started(row.started_ms)}"] if row.is_alive else []


def _auto_stop(row: ClusterRow) -> str:
    """The auto-stop setting in minutes, as the workspace has it, or "off"."""
    limit = row.auto_stop_seconds
    return "off" if limit is None else f"{limit // 60}m"


def _idle_cell(row: ClusterRow) -> Text:
    """Idle time against the auto-stop setting; "-" for a cluster not alive."""
    if not row.is_alive:
        return cell("-")
    idle = row.idle_seconds
    # Whole minutes below an hour: the setting next to it is in minutes too.
    shown = fmt_duration(idle) if idle is None or idle >= 3600 else f"{idle // 60}m"
    return cell(f"{shown} / {_auto_stop(row)}", IDLE_STYLE.get(row.idle_level, ""))


def _idle_lines(row: ClusterRow) -> list[str]:
    """The detail lines on idle time and auto-stop; the first coloured as the cell."""
    idle = f"idle: {fmt_duration(row.idle_seconds if row.is_alive else None)}"
    style = IDLE_STYLE.get(row.idle_level)
    if style:
        idle = f"[{style}]{idle}[/]"
    return [idle, f"auto-stop: {_auto_stop(row)}"]


class ClustersPane(TablePane[ClusterRow]):
    COLUMNS = ("Name", "State", "Workers", "Uptime", "Idle", "Creator")
    css_class = "clusters-pane"
    table_id = "clusters-table"
    detail_id = "clusters-detail"
    detail_content_id = "cluster-detail-content"
    empty_label = "Select a cluster"
    rows_label = "clusters"

    def row_key(self, row: ClusterRow) -> str:
        return row.cluster_id

    def sort_key(self, row: ClusterRow) -> tuple[bool, str, str]:
        return (not row.is_alive, row.name.casefold(), row.cluster_id)

    def cells(self, row: ClusterRow) -> tuple:
        # Only a roomy table has the width for the reason; the panel has it.
        reason = row.reason if self.roomy else ""
        return (
            cell(row.name),
            state_cell(row.state, STATE_STYLE.get(row.state, ""), reason),
            fmt_workers(row),
            fmt_duration(row.uptime_seconds),
            _idle_cell(row),
            cell(short_user(row.creator)),
        )

    def search_text(self, row: ClusterRow) -> str:
        # The state with its reason and the whole creator come from the row,
        # so the filter finds the same rows whatever the cells have room for.
        shown = super().search_text(row)
        state = f"{row.state} {row.reason}"
        return f"{shown} {state} {row.creator} {row.cluster_id}"

    def render_detail(self, row: ClusterRow | None) -> str:
        if row is None:
            return f"[dim]{self.empty_label}[/dim]"
        return "\n".join(
            [
                f"[b]{esc(row.name)}[/b]",
                f"id: [b]{esc(row.cluster_id)}[/b]",
                f"state: {esc(row.state)}",
                *_reason_lines(row),
                f"workers: {fmt_workers(row)}",
                f"DBR: {esc(row.dbr)}",
                f"node: {esc(row.node_type)}",
                f"creator: {esc(row.creator)}",
                f"source: {esc(row.source)}",
                *_started_lines(row),
                f"uptime: {fmt_duration(row.uptime_seconds)}",
                *_idle_lines(row),
            ]
        )
