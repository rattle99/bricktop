"""Clusters tab: table of all-purpose clusters with a detail rail."""

from __future__ import annotations

from bricktop.services.databricks import TERMINATED_CLUSTER_STATES, ClusterRow
from bricktop.widgets.formatting import (
    cell,
    esc,
    fmt_duration,
    fmt_workers,
    join_texts,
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


class ClustersPane(TablePane[ClusterRow]):
    COLUMNS = ("Name", "State", "Workers", "Uptime", "Idle", "Creator")
    css_class = "clusters-pane"
    table_id = "clusters-table"
    detail_id = "clusters-detail"
    detail_content_id = "cluster-detail-content"
    empty_label = "Select a cluster"

    def row_key(self, row: ClusterRow) -> str:
        return row.cluster_id

    def sort_key(self, row: ClusterRow) -> tuple[bool, str, str]:
        return (not row.is_alive, row.name.casefold(), row.cluster_id)

    def cells(self, row: ClusterRow) -> tuple:
        return (
            cell(row.name),
            state_cell(row.state, STATE_STYLE.get(row.state, ""), row.reason),
            fmt_workers(row),
            fmt_duration(row.uptime_seconds),
            fmt_duration(row.idle_seconds),
            cell(row.creator),
        )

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
                f"uptime: {fmt_duration(row.uptime_seconds)}",
                f"idle: {fmt_duration(row.idle_seconds)}",
            ]
        )
