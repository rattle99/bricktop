"""Run detail: what one run did, on a card over the whole window.

The header is drawn at once, from the row the screen was opened on. The rest
comes with the RunDetail the app hands over, and anew with every later one:
the tasks, the error and trace of those that failed, the parameters of the
run and the last runs of its job, in one body that scrolls.

Nearly all of it is workspace text. It goes to the screen as rich Text or as
a plain string in a Static that parses no markup, never as a markup string.
"""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import DataTable, Static

from bricktop.services.databricks import RunRow
from bricktop.services.run_detail import RunDetail, TaskRow
from bricktop.services.text import UNNAMED
from bricktop.widgets.formatting import (
    RESULT_STYLE,
    cell,
    fmt_duration,
    fmt_run_duration,
    fmt_started,
    state_text,
    why,
)

COLUMNS = ("Task", "State", "Time", "Runs", "Parameters")

KEYS = "Esc or q close  o open in the browser  y copy link  r load again  w watch"

# Leads the line of the run on show among the last runs of its job.
ON_SHOW = ">"


def _lines(*lines: Text | str) -> Text:
    return Text("\n").join(
        Text(line) if isinstance(line, str) else line for line in lines
    )


def _header(run: RunRow, watching: bool) -> Text:
    """The run as the panel of the Runs tab tells it, on a few lines."""
    reason = why(run)
    name = Text(run.run_name or UNNAMED, "bold")
    return _lines(
        Text.assemble(name, "  ", state_text(run, with_reason=False)),
        *([f"why: {reason}"] if reason else []),
        (
            f"started: {fmt_started(run.start_time_ms)}   "
            f"duration: {fmt_run_duration(run)}   "
            f"trigger: {run.trigger or '-'}   creator: {run.creator or '-'}"
        ),
        f"run_id: {run.run_id}   job_id: {run.job_id or '-'}"
        + ("   watching" if watching else ""),
        *([Text(run.run_page_url, "dim")] if run.run_page_url else []),
    )


def _task_cells(task: TaskRow) -> tuple:
    return (
        cell(task.task_key),
        state_text(task, with_reason=False),
        fmt_duration(task.duration_seconds),
        cell(f"{task.kind} {task.code}".strip()),
        cell(task.parameters),
    )


def _errors(tasks: list[TaskRow]) -> Text:
    """The error and the trace of each task that has one, under its key."""
    blocks = [
        _lines(
            Text(task.task_key, "bold"),
            *([Text(task.error, RESULT_STYLE["FAILED"])] if task.error else []),
            *([task.trace.rstrip()] if task.trace else []),
        )
        for task in tasks
        if task.error or task.trace
    ]
    return Text("\n\n").join(blocks)


def _parameters(pairs: list[tuple[str, str]]) -> Text:
    """The parameters of the run, one to a line; nothing without any."""
    if not pairs:
        return Text()
    lines = (f"{name} = {value}" for name, value in pairs)
    return _lines(Text("Parameters", "bold"), *lines)


def _history(runs: list[RunRow], on_show: int) -> Text:
    """A line per run: its state, when it started and how long it took.

    The line of the run with the id on_show is marked. Nothing without runs.
    """
    if not runs:
        return Text()
    starts = [fmt_started(run.start_time_ms) for run in runs]
    state_width = max(len(run.shown_state) for run in runs)
    start_width = max(len(start) for start in starts)
    lines = []
    for run, start in zip(runs, starts):
        mark = ON_SHOW if run.run_id == on_show else " " * len(ON_SHOW)
        gap = " " * (state_width - len(run.shown_state) + 2)
        took = fmt_duration(run.duration_seconds)
        lines.append(
            Text.assemble(
                f"{mark} ",
                state_text(run, with_reason=False),
                f"{gap}{start:<{start_width}}  {took}",
            )
        )
    return _lines(Text("Last runs of the job", "bold"), *lines)


class RunDetailScreen(ModalScreen[None]):
    """One run, opened on its row; the app loads the detail and hands it over.

    A modal, so the keys of the app do nothing while it is open. o, y, r
    and w are bound to actions of the app, which act on the run on show here.
    """

    BINDINGS = [
        ("escape,q", "dismiss", "Close"),
        ("o", "app.open_selected", "Open"),
        ("y", "app.copy_link", "Copy link"),
        ("r", "app.reload_detail", "Load again"),
        ("w", "app.watch", "Watch"),
    ]

    def __init__(
        self, row: RunRow, detail: RunDetail | None = None, watching: bool = False
    ) -> None:
        super().__init__()
        self.run_id = row.run_id
        self._row = row
        self._detail = detail
        # Whether the user watches the run; the app says so on every change.
        self._watching = watching
        # Why the last load brought no detail; empty when it brought one.
        self._failure = ""

    @property
    def run(self) -> RunRow:
        """The run on show: as the latest detail has it, else as its row had it."""
        return self._row if self._detail is None else self._detail.run

    def compose(self) -> ComposeResult:
        with Vertical(id="run-detail-card"):
            yield Static(id="run-detail-header", markup=False)
            yield Static(id="run-detail-status", markup=False)
            with VerticalScroll(id="run-detail-body"):
                table = DataTable(
                    id="run-detail-tasks", zebra_stripes=True, cursor_type="none"
                )
                # It has nothing to select, so the focus stays on the body
                # and the keys scroll that.
                table.can_focus = False
                table.display = False
                yield table
                yield Static(id="run-detail-tasks-note", markup=False)
                yield Static(id="run-detail-errors", markup=False)
                yield Static(id="run-detail-parameters", markup=False)
                yield Static(id="run-detail-history", markup=False)
            yield Static(KEYS, id="run-detail-keys", markup=False)

    def on_mount(self) -> None:
        self._draw()

    def show_detail(self, detail: RunDetail) -> None:
        """Show detail in place of what is shown, the header included."""
        self._detail = detail
        self._failure = ""
        # A detail can arrive before the screen has its widgets; on_mount
        # draws that one.
        if self.is_mounted:
            self._draw()

    def show_watching(self, watching: bool) -> None:
        """Say in the header whether the run is watched."""
        self._watching = watching
        if self.is_mounted:
            self._draw_header()

    def show_failure(self, reason: str) -> None:
        """Say why the load brought no detail; one shown before stays."""
        self._failure = reason
        if self.is_mounted:
            self._draw()

    def _draw(self) -> None:
        detail = self._detail
        self._draw_header()
        status = self.query_one("#run-detail-status", Static)
        failure = self._failure
        status.update(
            f"Could not load the run: {failure}" if failure else "Loading the tasks..."
        )
        status.set_class(bool(failure), "failed")
        status.display = bool(failure) or detail is None
        if detail is None:
            return
        tasks = detail.tasks
        table = self.query_one("#run-detail-tasks", DataTable)
        # The columns go as well: a column only grows with its rows.
        table.clear(columns=True)
        for label in COLUMNS:
            table.add_column(label)
        for task in tasks:
            table.add_row(*_task_cells(task))
        table.display = bool(tasks)
        if detail.tasks_cut:
            note = f"Only the first {len(tasks)} tasks: the run has more."
        else:
            note = "" if tasks else "This run has no tasks."
        self._fill("#run-detail-tasks-note", note)
        self._fill("#run-detail-errors", _errors(tasks))
        self._fill("#run-detail-parameters", _parameters(detail.parameters))
        self._fill("#run-detail-history", _history(detail.history, self.run_id))

    def _draw_header(self) -> None:
        header = _header(self.run, self._watching)
        self.query_one("#run-detail-header", Static).update(header)

    def _fill(self, selector: str, content: Text | str) -> None:
        """Show content in the Static at selector; hide that when there is none."""
        section = self.query_one(selector, Static)
        section.update(content)
        section.display = bool(content)
