"""Now tab: what needs attention, what is running, and the recent activity.

Three sections, one under the other, each in a border that carries its title.
The first two are tables with no detail panel and no filter. Both are filled
from a Summary, so what failed, idles and is up is decided once for the tab and
``bricktop status``, and show their rows in the order they are given.
bricktop.tcss has the heights.

The focus belongs on Needs attention when it has rows, else on Running. The
tab comes up before its first rows, so a focus the pane has placed goes on
following that rule as rows come and go. It stops once the user takes over,
by moving the focus elsewhere or the cursor of the table that has it.
"""

from __future__ import annotations

import time
from typing import Any

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import DataTable

from bricktop.services.databricks import ClusterRow, RunRow, WarehouseRow
from bricktop.summary import Summary, ended_ms, idle_reason
from bricktop.widgets.activity_pane import ActivityPane
from bricktop.widgets.formatting import (
    HINT_STYLE,
    IDLE_STYLE,
    STATE_STYLE,
    cell,
    fmt_ago,
    fmt_duration,
    fmt_run_duration,
    idle_cell,
    join_texts,
    name_cell,
    state_text,
    why,
)
from bricktop.widgets.table_pane import TablePane

Row = RunRow | ClusterRow | WarehouseRow


class NowTable(TablePane[Row]):
    """A table of runs and compute, in the order given, with no detail panel.

    Subclasses give ``run_cells`` and ``cluster_cells`` in place of ``cells``,
    and ``warehouse_cells`` when they show warehouses too. No State cell has
    the reason in it: the last column has it in full.
    """

    css_class = "now-table"
    loading_text = "Loading..."

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        # The ids of the watched runs, which the app keeps up to date.
        self.watched: frozenset[int] = frozenset()

    def row_key(self, row: Row) -> str:
        if isinstance(row, RunRow):
            return f"{row.kind}:{row.run_id}"
        if isinstance(row, WarehouseRow):
            return f"{row.kind}:{row.warehouse_id}"
        return f"{row.kind}:{row.cluster_id}"

    def cells(self, row: Row) -> tuple:
        if isinstance(row, RunRow):
            return (
                row.kind,
                name_cell(row, self.watched),
                state_text(row, with_reason=False),
                *self.run_cells(row),
            )
        state = cell(row.state, STATE_STYLE.get(row.state, ""))
        if isinstance(row, WarehouseRow):
            return (row.kind, cell(row.name), state, *self.warehouse_cells(row))
        return (row.kind, cell(row.name), state, *self.cluster_cells(row))

    def run_cells(self, row: RunRow) -> tuple:
        """Return the cells of a run that follow What, Name and State."""
        raise NotImplementedError

    def cluster_cells(self, row: ClusterRow) -> tuple:
        """Return the cells of a cluster that follow What, Name and State."""
        raise NotImplementedError

    def warehouse_cells(self, row: WarehouseRow) -> tuple:
        """Return the cells of a warehouse that follow What, Name and State."""
        raise NotImplementedError

    @property
    def has_rows(self) -> bool:
        return bool(self.query_one(DataTable).row_count)

    @property
    def keeps_placed_focus(self) -> bool:
        """Whether the table has the focus and the user has not moved its cursor."""
        # By the screen, not has_focus: that lags behind a focus just given.
        table = self.query_one(DataTable)
        return self.screen.focused is table and not self._cursor_moved


class AttentionPane(NowTable):
    """The runs that failed or run long, and the clusters flagged as idle."""

    BORDER_TITLE = "Needs attention"
    COLUMNS = ("What", "Name", "State", "Since", "Why")
    table_id = "now-attention-table"
    none_text = "Nothing needs attention"

    def run_cells(self, row: RunRow) -> tuple:
        if row.is_long:
            # A warning, not a failure: in the colour of a hint.
            running = f"running {fmt_run_duration(row)}"
            return (fmt_ago(row.start_time_ms), cell(running, HINT_STYLE))
        return (fmt_ago(ended_ms(row)), cell(why(row)))

    def cluster_cells(self, row: ClusterRow) -> tuple:
        # From the idle time, as Why is, so that the two cells always agree.
        idle = row.idle_seconds
        now_ms = int(time.time() * 1000)
        since = None if idle is None else now_ms - idle * 1000
        return (
            fmt_ago(since, now_ms),
            cell(idle_reason(row), IDLE_STYLE["alert"]),
        )


class RunningPane(NowTable):
    """The active runs, then the clusters and the warehouses that are up."""

    BORDER_TITLE = "Running"
    COLUMNS = ("What", "Name", "State", "Started", "For", "Note")
    table_id = "now-running-table"
    none_text = "Nothing is running"

    def run_cells(self, row: RunRow) -> tuple:
        waits_for = join_texts(row.queue_reason, row.state_message)
        return (
            fmt_ago(row.start_time_ms),
            fmt_duration(row.duration_seconds),
            cell(waits_for if row.is_waiting else ""),
        )

    def cluster_cells(self, row: ClusterRow) -> tuple:
        return (
            fmt_ago(row.started_ms),
            fmt_duration(row.uptime_seconds),
            idle_cell(row),
        )

    def warehouse_cells(self, row: WarehouseRow) -> tuple:
        # The workspace does not say when a warehouse started.
        return ("-", "-", idle_cell(row))


class NowPane(Vertical):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.add_class("now-pane")
        # The table the pane gave the focus to; None before it gave any.
        self._placed: NowTable | None = None

    def compose(self) -> ComposeResult:
        yield AttentionPane(id="now-attention")
        yield RunningPane(id="now-running")
        # The border title names the feed, so it needs no line of its own.
        feed = ActivityPane(id="now-activity-pane", header=False)
        feed.border_title = "Recent activity"
        yield feed

    def update_summary(self, summary: Summary, scope: str) -> None:
        """Show in both tables what the rows of scope come to."""
        attention: list[Row] = [*summary.failed, *summary.long, *summary.idle]
        self.query_one(AttentionPane).update_rows(attention, scope)
        running: list[Row] = [*summary.running, *summary.up, *summary.warehouses]
        self.query_one(RunningPane).update_rows(running, scope)
        if self._placed is not None and self._placed.keeps_placed_focus:
            self._place_focus()

    def selected_row(self) -> Row | None:
        """Return the row under the cursor of the table that has the focus.

        With the focus on neither table it is the row of Needs attention when
        that has rows, else the row of Running.
        """
        for pane in self.query(NowTable):
            if pane.has_focus_within:
                return pane.selected_row()
        return self._first_pane().selected_row()

    def focus_table(self) -> None:
        """Give the focus to Needs attention when it has rows, else to Running.

        Not when the focus is in the pane already: see TablePane.focus_table.
        """
        if not self.has_focus_within:
            self._place_focus()

    def _first_pane(self) -> NowTable:
        attention = self.query_one(AttentionPane)
        return attention if attention.has_rows else self.query_one(RunningPane)

    def _place_focus(self) -> None:
        self._placed = self._first_pane()
        self.screen.set_focus(self._placed.query_one(DataTable))
