"""Runs tab: table of the runs in scope with a detail rail."""

from __future__ import annotations

from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.widgets import Static

from bricktop.services.databricks import RunRow
from bricktop.services.runs import DEFAULT_RUN_WINDOW_MS
from bricktop.widgets.formatting import (
    cell,
    esc,
    fmt_ago,
    fmt_duration,
    fmt_started,
    fmt_window,
    join_texts,
    state_cell,
)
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

TRUNCATED_NOTE = "Newest runs only: the scan stopped at its limit."


def _state_text(row: RunRow) -> Text:
    lifecycle, result = row.lifecycle_state, row.result_state
    if lifecycle in {"TERMINATED", "INTERNAL_ERROR"} and result:
        return state_cell(result, RESULT_STYLE.get(result, ""), row.reason)
    return state_cell(lifecycle, LIFECYCLE_STYLE.get(lifecycle, ""), row.reason)


def _reason_lines(row: RunRow) -> list[str]:
    """The detail line on why the run failed or is waiting; none otherwise."""
    if row.is_failed:
        why = join_texts(
            row.termination_code, row.termination_message, row.state_message
        )
    elif row.is_waiting:
        why = join_texts(row.queue_reason, row.state_message)
    else:
        why = ""
    return [f"why: {esc(why)}"] if why else []


class RunsPane(TablePane[RunRow]):
    COLUMNS = ("State", "Run", "Started", "Duration", "Trigger", "Creator")
    css_class = "runs-pane"
    table_id = "runs-table"
    detail_id = "runs-detail"
    detail_content_id = "run-detail-content"
    empty_label = "Select a run"

    def __init__(
        self, *, window_ms: int = DEFAULT_RUN_WINDOW_MS, **kwargs: Any
    ) -> None:
        super().__init__(**kwargs)
        self.rows_label = f"runs in the last {fmt_window(window_ms)}"

    def above_table(self) -> ComposeResult:
        note = Static(f"[dim]{TRUNCATED_NOTE}[/dim]", id="runs-truncated", markup=True)
        note.display = False
        yield note

    def show_truncated(self, truncated: bool) -> None:
        """Show the note that the runs scan was cut off, or hide it."""
        self.query_one("#runs-truncated", Static).display = truncated

    def row_key(self, row: RunRow) -> str:
        return str(row.run_id)

    def sort_key(self, row: RunRow) -> tuple[bool, int, int]:
        return (not row.is_active, -(row.start_time_ms or 0), row.run_id)

    def cells(self, row: RunRow) -> tuple:
        return (
            _state_text(row),
            cell(row.run_name or "(unnamed)"),
            fmt_ago(row.start_time_ms),
            fmt_duration(row.duration_seconds),
            cell(row.trigger),
            cell(row.creator.split("@")[0] if row.creator else ""),
        )

    def search_text(self, row: RunRow) -> str:
        return f"{super().search_text(row)} {row.run_id} {row.job_id or ''}".rstrip()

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
                    *_reason_lines(row),
                    f"started: {fmt_started(row.start_time_ms)}",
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
