"""Clusters tab — DataTable on the left, always-on detail rail on the right.

Diff-update protocol: row keys are cluster_ids, so updates never reset the
cursor. New clusters are added, missing ones are removed, changed cells are
updated in place.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import DataTable, Static

from bricktop.services.databricks import ClusterRow

if TYPE_CHECKING:
    pass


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


def _fmt_duration(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{seconds}s"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m}m{s:02d}s"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}h{m:02d}m"
    d, h = divmod(h, 24)
    return f"{d}d{h:02d}h"


def _state_text(state: str) -> Text:
    return Text(state, style=STATE_STYLE.get(state, ""))


def _workers_text(row: ClusterRow) -> str:
    if row.min_workers is not None and row.max_workers is not None:
        return f"{row.workers} ({row.min_workers}-{row.max_workers})"
    return str(row.workers)


class ClustersPane(Horizontal):
    """70% DataTable / 30% detail rail."""

    BINDINGS = []
    COLUMNS = ("Name", "State", "Workers", "DBR", "Node", "Uptime", "Idle", "Creator")

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.add_class("clusters-pane")
        self._rows: dict[str, ClusterRow] = {}

    def compose(self) -> ComposeResult:
        with Vertical(id="clusters-table-wrap"):
            table = DataTable(
                id="clusters-table", zebra_stripes=True, cursor_type="row"
            )
            for label in self.COLUMNS:
                table.add_column(label, key=label)
            yield table
        with VerticalScroll(id="clusters-detail"):
            yield Static("Select a cluster", id="cluster-detail-content", markup=True)

    def on_mount(self) -> None:
        # initial empty detail
        self._render_detail(None)

    def update_rows(self, rows: list[ClusterRow]) -> None:
        table = self.query_one("#clusters-table", DataTable)
        new_keys = {r.cluster_id for r in rows}
        old_keys = set(self._rows.keys())

        # remove gone
        for gone in old_keys - new_keys:
            try:
                table.remove_row(gone)
            except Exception:  # noqa: BLE001
                pass

        # add or update
        for r in rows:
            cells = self._cells(r)
            if r.cluster_id in old_keys:
                for col_idx, value in enumerate(cells):
                    table.update_cell(r.cluster_id, self.COLUMNS[col_idx], value)
            else:
                table.add_row(*cells, key=r.cluster_id)
            self._rows[r.cluster_id] = r

        # drop stale entries from our shadow store
        for gone in old_keys - new_keys:
            self._rows.pop(gone, None)

        # refresh detail in case the highlighted row was updated
        self._refresh_selected_detail()

    def _cells(self, r: ClusterRow) -> tuple:
        return (
            r.name,
            _state_text(r.state),
            _workers_text(r),
            r.dbr,
            r.node_type,
            _fmt_duration(r.uptime_seconds),
            _fmt_duration(r.idle_seconds),
            r.creator,
        )

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        key = event.row_key.value if event.row_key else None
        row = self._rows.get(key) if key else None
        self._render_detail(row)

    def _refresh_selected_detail(self) -> None:
        table = self.query_one("#clusters-table", DataTable)
        try:
            key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        except Exception:  # noqa: BLE001
            key = None
        self._render_detail(self._rows.get(key) if key else None)

    def _render_detail(self, row: ClusterRow | None) -> None:
        target = self.query_one("#cluster-detail-content", Static)
        if row is None:
            target.update("[dim]No selection[/dim]")
            return
        lines = [
            f"[b]{row.name}[/b]",
            f"id: [b]{row.cluster_id}[/b]",
            f"state: {row.state}",
            f"workers: {_workers_text(row)}",
            f"DBR: {row.dbr}",
            f"node: {row.node_type}",
            f"creator: {row.creator}",
            f"source: {row.source}",
            f"uptime: {_fmt_duration(row.uptime_seconds)}",
            f"idle: {_fmt_duration(row.idle_seconds)}",
        ]
        target.update("\n".join(lines))
