"""Dashboard tab — 2x2 grid: clusters top-left, runs top-right, activity below."""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Grid, Vertical
from textual.widgets import DataTable, Static

from bricktop.services.databricks import ClusterRow, RunRow
from bricktop.widgets.activity_pane import ActivityEvent, ActivityPane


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


class DashboardPane(Grid):
    TOP_CLUSTER_LIMIT = 5
    TOP_RUN_LIMIT = 5

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.add_class("dashboard-pane")

    def compose(self) -> ComposeResult:
        with Vertical(id="dash-clusters"):
            yield Static("[b]Longest-running clusters[/b]", classes="panel-title")
            t = DataTable(
                id="dash-clusters-table", zebra_stripes=False, cursor_type="row"
            )
            t.add_columns("Name", "State", "Uptime", "Workers")
            yield t
        with Vertical(id="dash-runs"):
            yield Static("[b]Active runs[/b]", classes="panel-title")
            t = DataTable(id="dash-runs-table", zebra_stripes=False, cursor_type="row")
            t.add_columns("Run", "Job", "State", "Duration")
            yield t
        with Vertical(id="dash-activity"):
            yield Static("[b]Recent activity[/b]", classes="panel-title")
            yield ActivityPane(id="dash-activity-pane")

    def update_clusters(self, rows: list[ClusterRow]) -> None:
        alive = [r for r in rows if r.is_alive]
        alive.sort(key=lambda r: r.uptime_seconds or 0, reverse=True)
        table = self.query_one("#dash-clusters-table", DataTable)
        table.clear()
        for r in alive[: self.TOP_CLUSTER_LIMIT]:
            style = "bold green" if r.state == "RUNNING" else "yellow"
            table.add_row(
                r.name,
                Text(r.state, style=style),
                _fmt_duration(r.uptime_seconds),
                str(r.workers),
            )

    def update_runs(self, rows: list[RunRow]) -> None:
        active = [r for r in rows if r.is_active]
        active.sort(key=lambda r: r.duration_seconds or 0, reverse=True)
        table = self.query_one("#dash-runs-table", DataTable)
        table.clear()
        for r in active[: self.TOP_RUN_LIMIT]:
            table.add_row(
                str(r.run_id),
                (r.run_name or "(unnamed)")[:32],
                Text(r.lifecycle_state, style="bold green"),
                _fmt_duration(r.duration_seconds),
            )

    def merge_activity(self, events: list[ActivityEvent]) -> None:
        self.query_one("#dash-activity-pane", ActivityPane).merge(events)
