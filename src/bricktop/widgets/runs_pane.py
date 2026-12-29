"""Runs tab: table of the runs in scope with a detail rail."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.widgets import Static

from bricktop.services.databricks import RunRow
from bricktop.services.runs import DEFAULT_RUN_WINDOW_MS
from bricktop.services.text import UNNAMED
from bricktop.widgets.formatting import (
    IDLE_STYLE,
    cell,
    esc,
    fmt_ago,
    fmt_duration,
    fmt_run_duration,
    fmt_started,
    fmt_window,
    name_cell,
    short_user,
    state_text,
    why,
)
from bricktop.widgets.table_pane import TablePane, plain_text

TRUNCATED_NOTE = "Newest runs only: the scan stopped at its limit."


def _reason_lines(row: RunRow) -> list[str]:
    """The detail line on why the run failed or is waiting; none otherwise."""
    reason = why(row)
    return [f"why: {esc(reason)}"] if reason else []


def _duration_cell(row: RunRow) -> Text | str:
    """How long the run has taken; in the colour of a hint when it runs long."""
    took = fmt_duration(row.duration_seconds)
    return cell(took, IDLE_STYLE["warn"]) if row.is_long else took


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
            _duration_cell(row),
            cell(row.trigger),
            cell(short_user(row.creator)),
        )

    def search_text(self, row: RunRow) -> str:
        # The state with its reason and the whole creator come from the row,
        # so the filter finds the same rows whatever the cells have room for.
        # No watch mark either: a watch neither adds a match nor takes one away.
        shown = plain_text(self._row_cells(row, ()))
        state = f"{row.shown_state} {row.reason}"
        ids = f"{row.run_id} {row.job_id or ''}"
        return f"{shown} {state} {row.creator} {ids}".rstrip()

    def render_detail(self, row: RunRow) -> str:
        url_line = f"\n[dim]{esc(row.run_page_url)}[/dim]" if row.run_page_url else ""
        return (
            "\n".join(
                [
                    f"[b]{esc(row.run_name or UNNAMED)}[/b]",
                    f"run_id: [b]{esc(row.run_id)}[/b]",
                    *(["watching"] if row.run_id in self.watched else []),
                    f"job_id: {esc(row.job_id or '-')}",
                    f"lifecycle: {esc(row.lifecycle_state)}",
                    f"result: {esc(row.result_state or '-')}",
                    *_reason_lines(row),
                    f"started: {fmt_started(row.start_time_ms)}",
                    f"duration: {fmt_run_duration(row)}",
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
