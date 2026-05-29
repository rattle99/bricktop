"""Jobs tab — DataTable on the left, run detail on the right."""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import DataTable, Static

from bricktop.services.databricks import RunRow

LIFECYCLE_STYLE = {
    "RUNNING": "bold green",
    "PENDING": "yellow",
    "QUEUED": "yellow",
    "BLOCKED": "yellow",
    "WAITING_FOR_RETRY": "yellow",
    "TERMINATING": "red",
    "TERMINATED": "dim",
    "INTERNAL_ERROR": "bold red",
    "SKIPPED": "dim",
}

RESULT_STYLE = {
    "SUCCESS": "green",
    "FAILED": "bold red",
    "TIMEDOUT": "red",
    "CANCELED": "dim",
    "SUCCESS_WITH_FAILURES": "yellow",
    "UPSTREAM_FAILED": "red",
    "UPSTREAM_CANCELED": "dim",
    "EXCLUDED": "dim",
    "MAXIMUM_CONCURRENT_RUNS_REACHED": "yellow",
    "DISABLED": "dim",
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


def _state_text(lifecycle: str, result: str) -> Text:
    if lifecycle in {"TERMINATED", "INTERNAL_ERROR"} and result:
        return Text(result, style=RESULT_STYLE.get(result, ""))
    return Text(lifecycle, style=LIFECYCLE_STYLE.get(lifecycle, ""))


class JobsPane(Horizontal):
    COLUMNS = (
        "State",
        "Job / Run",
        "Run ID",
        "Duration",
        "Cluster",
        "Trigger",
        "Creator",
    )

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.add_class("jobs-pane")
        self._rows: dict[int, RunRow] = {}

    def compose(self) -> ComposeResult:
        with Vertical(id="jobs-table-wrap"):
            table = DataTable(id="jobs-table", zebra_stripes=True, cursor_type="row")
            for label in self.COLUMNS:
                table.add_column(label, key=label)
            yield table
        with VerticalScroll(id="jobs-detail"):
            yield Static("Select a run", id="run-detail-content", markup=True)

    def on_mount(self) -> None:
        self._render_detail(None)

    def update_rows(self, rows: list[RunRow]) -> None:
        table = self.query_one("#jobs-table", DataTable)
        new_keys = {r.run_id for r in rows}
        old_keys = set(self._rows.keys())

        for gone in old_keys - new_keys:
            try:
                table.remove_row(str(gone))
            except Exception:  # noqa: BLE001
                pass

        for r in rows:
            cells = self._cells(r)
            key = str(r.run_id)
            if r.run_id in old_keys:
                for col_idx, value in enumerate(cells):
                    table.update_cell(key, self.COLUMNS[col_idx], value)
            else:
                table.add_row(*cells, key=key)
            self._rows[r.run_id] = r

        for gone in old_keys - new_keys:
            self._rows.pop(gone, None)

        self._refresh_selected_detail()

    def _cells(self, r: RunRow) -> tuple:
        return (
            _state_text(r.lifecycle_state, r.result_state),
            r.run_name or "(unnamed)",
            str(r.run_id),
            _fmt_duration(r.duration_seconds),
            (r.cluster_id or "")[-12:],
            r.trigger,
            r.creator.split("@")[0] if r.creator else "",
        )

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        key = event.row_key.value if event.row_key else None
        row = self._rows.get(int(key)) if key else None
        self._render_detail(row)

    def _refresh_selected_detail(self) -> None:
        table = self.query_one("#jobs-table", DataTable)
        try:
            key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        except Exception:  # noqa: BLE001
            key = None
        row = self._rows.get(int(key)) if key else None
        self._render_detail(row)

    def _render_detail(self, row: RunRow | None) -> None:
        target = self.query_one("#run-detail-content", Static)
        if row is None:
            target.update("[dim]No selection[/dim]")
            return
        lines = [
            f"[b]{row.run_name or '(unnamed)'}[/b]",
            f"run_id: [b]{row.run_id}[/b]",
            f"job_id: {row.job_id or '—'}",
            f"lifecycle: {row.lifecycle_state}",
            f"result: {row.result_state or '—'}",
            f"duration: {_fmt_duration(row.duration_seconds)}",
            f"setup: {row.setup_ms // 1000}s · exec: {row.execution_ms // 1000}s"
            f" · cleanup: {row.cleanup_ms // 1000}s",
            f"cluster: {row.cluster_id or '—'}",
            f"trigger: {row.trigger or '—'}",
            f"creator: {row.creator or '—'}",
            "",
            f"[dim]{row.run_page_url}[/dim]" if row.run_page_url else "",
        ]
        target.update("\n".join(lines))
