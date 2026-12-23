"""Runs tab: table of the runs in scope with a detail rail."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.widgets import Static

from bricktop.services.databricks import RunRow
from bricktop.services.run_detail import TaskRow
from bricktop.services.runs import DEFAULT_RUN_WINDOW_MS
from bricktop.widgets.formatting import (
    cell,
    esc,
    fmt_ago,
    fmt_duration,
    fmt_started,
    fmt_window,
    join_texts,
    short_user,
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

# Before the name of a watched run, wherever a table shows one.
WATCH_MARK = "* "


def state_text(row: RunRow | TaskRow, with_reason: bool) -> Text:
    """The shown state of a run, or of a task of one, in the style of that state."""
    shown = row.shown_state
    styles = LIFECYCLE_STYLE if shown == row.lifecycle_state else RESULT_STYLE
    return state_cell(shown, styles.get(shown, ""), row.reason if with_reason else "")


def name_cell(row: RunRow, watched: Collection[int]) -> Text:
    """The name of a run as a cell, after WATCH_MARK when its id is in watched."""
    mark = WATCH_MARK if row.run_id in watched else ""
    return cell(f"{mark}{row.run_name or '(unnamed)'}")


def why(row: RunRow) -> str:
    """Why the run failed or is waiting, in full; empty for any other run."""
    if row.is_failed:
        return join_texts(
            row.termination_code, row.termination_message, row.state_message
        )
    if row.is_waiting:
        return join_texts(row.queue_reason, row.state_message)
    return ""


def _reason_lines(row: RunRow) -> list[str]:
    """The detail line on why the run failed or is waiting; none otherwise."""
    reason = why(row)
    return [f"why: {esc(reason)}"] if reason else []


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
        # The ids of the watched runs, which the app keeps up to date.
        self.watched: frozenset[int] = frozenset()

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
        return self._row_cells(row, self.watched)

    def _row_cells(self, row: RunRow, watched: Collection[int]) -> tuple:
        return (
            # Only a roomy table has the width for the reason; the panel has it.
            state_text(row, with_reason=self.roomy),
            name_cell(row, watched),
            fmt_ago(row.start_time_ms),
            fmt_duration(row.duration_seconds),
            cell(row.trigger),
            cell(short_user(row.creator)),
        )

    def search_text(self, row: RunRow) -> str:
        # The state with its reason and the whole creator come from the row,
        # so the filter finds the same rows whatever the cells have room for.
        # No watch mark either: a watch neither adds a match nor takes one away.
        cells = self._row_cells(row, ())
        shown = " ".join(v.plain if isinstance(v, Text) else str(v) for v in cells)
        state = f"{row.shown_state} {row.reason}"
        ids = f"{row.run_id} {row.job_id or ''}"
        return f"{shown} {state} {row.creator} {ids}".rstrip()

    def render_detail(self, row: RunRow | None) -> str:
        if row is None:
            return f"[dim]{self.empty_label}[/dim]"
        url_line = f"\n[dim]{esc(row.run_page_url)}[/dim]" if row.run_page_url else ""
        return (
            "\n".join(
                [
                    f"[b]{esc(row.run_name or '(unnamed)')}[/b]",
                    f"run_id: [b]{esc(row.run_id)}[/b]",
                    *(["watching"] if row.run_id in self.watched else []),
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
