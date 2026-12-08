"""Clusters tab: table of all-purpose clusters with a detail rail."""

from __future__ import annotations

from bricktop.services.databricks import ClusterRow
from bricktop.widgets.formatting import cell, esc, fmt_duration, fmt_workers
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


class ClustersPane(TablePane[ClusterRow]):
    COLUMNS = ("Name", "State", "Workers", "DBR", "Node", "Uptime", "Idle", "Creator")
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
            cell(row.state, STATE_STYLE.get(row.state, "")),
            fmt_workers(row),
            cell(row.dbr),
            cell(row.node_type),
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
                f"workers: {fmt_workers(row)}",
                f"DBR: {esc(row.dbr)}",
                f"node: {esc(row.node_type)}",
                f"creator: {esc(row.creator)}",
                f"source: {esc(row.source)}",
                f"uptime: {fmt_duration(row.uptime_seconds)}",
                f"idle: {fmt_duration(row.idle_seconds)}",
            ]
        )
