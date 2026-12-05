"""Jobs tab: table of the current user's runs with a detail rail."""

from __future__ import annotations

from rich.text import Text

from bricktop.services.databricks import RunRow
from bricktop.widgets.formatting import cell, esc, fmt_duration
from bricktop.widgets.table_pane import TablePane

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


def _state_text(lifecycle: str, result: str) -> Text:
    if lifecycle in {"TERMINATED", "INTERNAL_ERROR"} and result:
        return cell(result, RESULT_STYLE.get(result, ""))
    return cell(lifecycle, LIFECYCLE_STYLE.get(lifecycle, ""))


class JobsPane(TablePane[RunRow]):
    COLUMNS = (
        "State",
        "Job / Run",
        "Run ID",
        "Duration",
        "Cluster",
        "Trigger",
        "Creator",
    )
    css_class = "jobs-pane"
    table_id = "jobs-table"
    detail_id = "jobs-detail"
    detail_content_id = "run-detail-content"
    empty_label = "Select a run"

    def row_key(self, row: RunRow) -> str:
        return str(row.run_id)

    def sort_key(self, row: RunRow) -> tuple[bool, int, int]:
        return (not row.is_active, -(row.start_time_ms or 0), row.run_id)

    def cells(self, row: RunRow) -> tuple:
        return (
            _state_text(row.lifecycle_state, row.result_state),
            cell(row.run_name or "(unnamed)"),
            str(row.run_id),
            fmt_duration(row.duration_seconds),
            cell((row.cluster_id or "")[-12:]),
            cell(row.trigger),
            cell(row.creator.split("@")[0] if row.creator else ""),
        )

    def render_detail(self, row: RunRow | None) -> str:
        if row is None:
            return f"[dim]{self.empty_label}[/dim]"
        url_line = f"\n[dim]{esc(row.run_page_url)}[/dim]" if row.run_page_url else ""
        return (
            "\n".join(
                [
                    f"[b]{esc(row.run_name or '(unnamed)')}[/b]",
                    f"run_id: [b]{esc(row.run_id)}[/b]",
                    f"job_id: {esc(row.job_id or '-')}",
                    f"lifecycle: {esc(row.lifecycle_state)}",
                    f"result: {esc(row.result_state or '-')}",
                    f"duration: {fmt_duration(row.duration_seconds)}",
                    (
                        f"setup: {row.setup_ms // 1000}s, "
                        f"exec: {row.execution_ms // 1000}s, "
                        f"cleanup: {row.cleanup_ms // 1000}s"
                    ),
                    f"cluster: {esc(row.cluster_id or '-')}",
                    f"trigger: {esc(row.trigger or '-')}",
                    f"creator: {esc(row.creator or '-')}",
                ]
            )
            + url_line
        )
