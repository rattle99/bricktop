"""Compute tab: all-purpose clusters and SQL warehouses, a table with a detail rail."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from textual.message import Message

from bricktop.services.databricks import (
    TERMINATED_CLUSTER_STATES,
    ClusterEventRow,
    ClusterRow,
    WarehouseRow,
)
from bricktop.summary import auto_stop
from bricktop.widgets.formatting import (
    IDLE_STYLE,
    STATE_STYLE,
    cell,
    esc,
    fmt_ago,
    fmt_duration,
    fmt_size,
    fmt_started,
    fmt_workers,
    idle_cell,
    join_texts,
    short_user,
    state_cell,
)
from bricktop.widgets.table_pane import TablePane

# How many of a cluster's latest events the panel shows.
RECENT_EVENTS = 5

# The events of a cluster as the panel knows them: read, or the state of the read.
Events = Sequence[ClusterEventRow] | Literal["reading", "failed"]

Compute = ClusterRow | WarehouseRow

# Before the id in the key of a warehouse: no cluster id has a colon, so the
# key of a warehouse is never that of a cluster.
WAREHOUSE_KEY = "warehouse:"


def _reason_lines(row: ClusterRow) -> list[str]:
    """The detail line on why the cluster is in its state; none for most."""
    if row.is_unhealthy:
        why = join_texts(row.termination_code, row.state_message)
    else:
        # Nothing to add here: this reason is a state message, all of it.
        why = row.reason
    if why:
        return [f"why: {esc(why)}"]
    if row.termination_code and row.state in TERMINATED_CLUSTER_STATES:
        # A normal end, such as INACTIVITY, is worth a line but is no problem.
        return [f"terminated: {esc(row.termination_code)}"]
    return []


def _tag_lines(row: Compute) -> list[str]:
    """The detail line with the custom tags of the row; none without tags."""
    if not row.custom_tags:
        return []
    return ["tags: " + ", ".join(f"{esc(k)}={esc(v)}" for k, v in row.custom_tags)]


def _event_lines(events: Events) -> list[str]:
    """The section on the latest events of a cluster, newest first."""
    if events == "reading":
        shown = ["[dim]reading...[/dim]"]
    elif events == "failed":
        shown = ["[dim]the events could not be read[/dim]"]
    elif not events:
        shown = ["[dim]no recent events[/dim]"]
    else:
        shown = [
            f"[dim]{fmt_ago(e.timestamp_ms)}[/dim] {esc(e.line)}"
            for e in events[:RECENT_EVENTS]
        ]
    return ["", "[b]recent events[/b]", *shown]


def _started_lines(row: ClusterRow) -> list[str]:
    """The detail line on when the cluster started; none unless it is alive."""
    return [f"started: {fmt_started(row.started_ms)}"] if row.is_alive else []


def _idle_lines(row: ClusterRow) -> list[str]:
    """The detail lines on idle time and auto-stop; the first coloured as the cell."""
    idle = f"idle: {fmt_duration(row.idle_seconds if row.is_alive else None)}"
    style = IDLE_STYLE.get(row.idle_level)
    if style:
        idle = f"[{style}]{idle}[/]"
    return [idle, f"auto-stop: {auto_stop(row)}"]


def _warehouse_lines(row: WarehouseRow) -> list[str]:
    """The detail panel of a warehouse, line by line."""
    serverless = "serverless" if row.serverless else "not serverless"
    kind = ", ".join(part for part in (row.warehouse_type, serverless) if part)
    clusters = str(row.clusters)
    if row.min_clusters is not None and row.max_clusters is not None:
        clusters += f" ({row.min_clusters}-{row.max_clusters})"
    return [
        f"[b]{esc(row.name)}[/b]",
        f"id: [b]{esc(row.warehouse_id)}[/b]",
        f"type: {esc(kind)}",
        f"state: {esc(row.state)}",
        *([f"why: {esc(row.reason)}"] if row.reason else []),
        f"size: {esc(row.size)}",
        f"clusters: {clusters}",
        *([] if row.sessions is None else [f"sessions: {row.sessions}"]),
        f"auto-stop: {auto_stop(row)}",
        f"creator: {esc(row.creator)}",
        *_tag_lines(row),
    ]


class ComputePane(TablePane[Compute]):
    COLUMNS = ("Type", "Name", "State", "Size", "Uptime", "Idle")
    css_class = "compute-pane"
    table_id = "compute-table"
    detail_id = "compute-detail"
    detail_content_id = "compute-detail-content"
    empty_label = "Select a cluster or a warehouse"
    rows_label = "clusters and warehouses"
    none_text = "No clusters or warehouses"

    class ClusterSelected(Message):
        """Another cluster, or none, is under the cursor now.

        Posted by the pane itself: a RowHighlighted posted by a rebuild that
        the pane began in a handler of its own stops at the pane.
        """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        # The one cluster whose events the panel knows, and those events.
        self._events_of: str | None = None
        self._events: Events = ()
        # The cluster last told to be under the cursor.
        self._told: str | None = None

    def show_events(self, cluster_id: str, events: Events) -> None:
        """Keep events as those of the cluster, in place of any kept before."""
        self._events_of, self._events = cluster_id, events
        if self.is_mounted:
            self._refresh_selected_detail()

    def selected_cluster(self) -> ClusterRow | None:
        """Return the cluster under the cursor; None on a warehouse or no row."""
        row = self.selected_row()
        return row if isinstance(row, ClusterRow) else None

    def _refresh_selected_detail(self) -> None:
        super()._refresh_selected_detail()
        row = self.selected_cluster()
        key = row.cluster_id if row is not None else None
        if key != self._told:
            self._told = key
            self.post_message(self.ClusterSelected())

    def columns(self) -> tuple[str, ...]:
        # Only a roomy table has the width for the creator; the panel has it.
        return (*self.COLUMNS, "Creator") if self.roomy else self.COLUMNS

    def row_key(self, row: Compute) -> str:
        if isinstance(row, WarehouseRow):
            return f"{WAREHOUSE_KEY}{row.warehouse_id}"
        # The id alone: Enter on a cluster of the Now tab moves the cursor to
        # it, and the events of the panel go by it.
        return row.cluster_id

    def sort_key(self, row: Compute) -> tuple[bool, str, str]:
        return (not row.is_alive, row.name.casefold(), self.row_key(row))

    def cells(self, row: Compute) -> tuple:
        # Only a roomy table has the width for the reason; the panel has it.
        reason = row.reason if self.roomy else ""
        shown = (
            "warehouse" if isinstance(row, WarehouseRow) else "cluster",
            cell(row.name),
            state_cell(row.state, STATE_STYLE.get(row.state, ""), reason),
            cell(fmt_size(row)),
            fmt_duration(row.uptime_seconds),
            idle_cell(row),
        )
        return (*shown, cell(short_user(row.creator))) if self.roomy else shown

    def search_text(self, row: Compute) -> str:
        # The state with its reason and the whole creator come from the row,
        # so the filter finds the same rows whatever the cells have room for.
        # The key holds the id.
        shown = super().search_text(row)
        state = f"{row.state} {row.reason}"
        return f"{shown} {state} {row.creator} {self.row_key(row)}"

    def render_detail(self, row: Compute) -> str:
        if isinstance(row, WarehouseRow):
            return "\n".join(_warehouse_lines(row))
        return "\n".join(
            [
                f"[b]{esc(row.name)}[/b]",
                f"id: [b]{esc(row.cluster_id)}[/b]",
                f"state: {esc(row.state)}",
                *_reason_lines(row),
                f"workers: {fmt_workers(row)}",
                f"DBR: {esc(row.dbr)}",
                f"node: {esc(row.node_type)}",
                f"creator: {esc(row.creator)}",
                f"source: {esc(row.source)}",
                *_tag_lines(row),
                *_started_lines(row),
                f"uptime: {fmt_duration(row.uptime_seconds)}",
                *_idle_lines(row),
                *(
                    _event_lines(self._events)
                    if row.cluster_id == self._events_of
                    else []
                ),
            ]
        )
