"""Clusters tab: table of all-purpose clusters with a detail rail."""

from __future__ import annotations

from rich.text import Text

from bricktop.services.databricks import ClusterRow
from bricktop.widgets.formatting import fmt_duration, fmt_workers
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

    def cells(self, row: ClusterRow) -> tuple:
        return (
            row.name,
            Text(row.state, style=STATE_STYLE.get(row.state, "")),
            fmt_workers(row),
            row.dbr,
            row.node_type,
            fmt_duration(row.uptime_seconds),
            fmt_duration(row.idle_seconds),
            row.creator,
        )

    def render_detail(self, row: ClusterRow | None) -> str:
        if row is None:
            return f"[dim]{self.empty_label}[/dim]"
        return "\n".join(
            [
                f"[b]{row.name}[/b]",
                f"id: [b]{row.cluster_id}[/b]",
                f"state: {row.state}",
                f"workers: {fmt_workers(row)}",
                f"DBR: {row.dbr}",
                f"node: {row.node_type}",
                f"creator: {row.creator}",
                f"source: {row.source}",
                f"uptime: {fmt_duration(row.uptime_seconds)}",
                f"idle: {fmt_duration(row.idle_seconds)}",
            ]
        )
