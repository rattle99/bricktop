"""TablePane keeps the cursor on a row key through refreshes, order and filter."""

from __future__ import annotations

import dataclasses
import functools
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll
from textual.widget import Widget
from textual.widgets import DataTable, Input, Static, TabbedContent, TabPane
from textual.widgets.data_table import ColumnKey

import bricktop.app
from bricktop.screens.run_detail import _header
from bricktop.services.databricks import ClusterEventRow, ClusterRow, RunRow
from bricktop.widgets.compute_pane import ComputePane
from bricktop.widgets.formatting import cell
from bricktop.widgets.runs_pane import RunsPane
from bricktop.widgets.table_pane import TablePane
from tests.helpers import (
    DAY_MS,
    FIXED_MS,
    HOUR_MS,
    MINUTE_MS,
    OTHER,
    cluster_row,
    now_ms,
    panel,
    run_row,
    table_text,
    warehouse_row,
)


def _run(
    run_id: int, lifecycle_state: str = "RUNNING", start_time_ms: int | None = FIXED_MS
) -> RunRow:
    """A run called run-<id>; one that is TERMINATED took a second and succeeded."""
    ended = lifecycle_state == "TERMINATED" and start_time_ms is not None
    return run_row(
        run_id,
        lifecycle_state,
        "SUCCESS" if lifecycle_state == "TERMINATED" else "",
        run_name=f"run-{run_id}",
        start_time_ms=start_time_ms,
        end_time_ms=start_time_ms + 1000 if ended else None,
    )


ALPHA = cluster_row("c-1", "alpha")
BETA = cluster_row("c-2", "beta")
GAMMA = cluster_row("c-3", "gamma")
DELTA = cluster_row("c-4", "delta", "TERMINATED")


def _many_clusters(count: int) -> list[ClusterRow]:
    return [cluster_row(f"c-{i:03d}", f"cluster-{i:03d}") for i in range(count)]


class PlainPane(TablePane[tuple[str, str]]):
    """The smallest pane: no order of its own."""

    COLUMNS = ("Key", "Value")
    table_id = "plain-table"
    detail_id = "plain-detail"
    detail_content_id = "plain-detail-content"

    def row_key(self, row: tuple[str, str]) -> str:
        return row[0]

    def cells(self, row: tuple[str, str]) -> tuple:
        return (cell(row[0]), cell(row[1]))

    def render_detail(self, row: tuple[str, str] | None) -> str:
        return "" if row is None else f"{row[0]}={row[1]}"


class BarePane(PlainPane):
    """A pane that goes without the detail panel."""

    detail_id = ""


class HostApp(App):
    """Hosts one widget under the app stylesheet, with no client and no workers."""

    CSS_PATH = Path(bricktop.app.__file__).with_name("bricktop.tcss")

    def __init__(self, widget: Widget) -> None:
        super().__init__()
        self._widget = widget

    def compose(self) -> ComposeResult:
        yield self._widget


class TabbedHostApp(HostApp):
    """Hosts the widget in the second tab, so that it starts out hidden."""

    def compose(self) -> ComposeResult:
        with TabbedContent(initial="tab-other"):
            with TabPane("Other", id="tab-other"):
                yield Static("")
            with TabPane("Pane", id="tab-pane"):
                yield self._widget


async def _settle(pilot) -> None:  # noqa: ANN001
    """Let the table measure its rows, then run what it deferred to a refresh."""
    await pilot.pause()
    await pilot.pause()


def _table(pane: TablePane) -> DataTable:
    return pane.query_one(DataTable)


def _keys(pane: TablePane) -> list[str | None]:
    return [row.key.value for row in _table(pane).ordered_rows]


def _cursor_key(pane: TablePane) -> str | None:
    table = _table(pane)
    if not table.row_count:
        return None
    return table.ordered_rows[table.cursor_row].key.value


def _width(pane: TablePane, column: str) -> int:
    """The width the table has measured for column: its label and its cells."""
    return _table(pane).columns[ColumnKey(column)].content_width


def _detail(pane: TablePane) -> list[str]:
    content = pane.query_one(f"#{pane.detail_content_id}", Static)
    return str(content.visual).split("\n")


def _utc(ms: int, layout: str) -> str:
    return time.strftime(layout, time.gmtime(ms / 1000))


def _last_visible_row(table: DataTable) -> int:
    header = table.header_height
    return table.scroll_offset.y + table.scrollable_content_region.height - header - 1


@pytest.mark.asyncio
async def test_cursor_stays_on_its_row_through_refreshes():
    pane = ComputePane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        table = _table(pane)

        async def refresh(*rows: ClusterRow) -> None:
            pane.update_rows(list(rows))
            await _settle(pilot)

        await refresh(ALPHA, BETA, GAMMA)
        table.move_cursor(row=1)
        await _settle(pilot)

        # A change that keeps the order is made in place, cell and panel.
        resizing = dataclasses.replace(BETA, state="RESIZING")
        await refresh(ALPHA, resizing, GAMMA)
        assert _keys(pane) == ["c-1", "c-2", "c-3"]
        assert table.get_cell("c-2", "State").plain == "RESIZING"
        assert pane.selected_row() == resizing
        assert "RESIZING" in "\n".join(_detail(pane))

        # One that moves the row: the cursor goes with it.
        terminated = dataclasses.replace(BETA, state="TERMINATED")
        await refresh(ALPHA, terminated, GAMMA)
        assert _keys(pane) == ["c-1", "c-3", "c-2"]
        assert _cursor_key(pane) == "c-2"

        # A row above goes: the cursor stays on its row, one line up.
        await refresh(terminated, GAMMA)
        assert _keys(pane) == ["c-3", "c-2"]
        assert (table.cursor_row, _cursor_key(pane)) == (1, "c-2")
        assert _detail(pane)[0] == "beta"

        # Its own row goes: the cursor keeps its index, clamped to the table.
        await refresh(ALPHA, GAMMA)
        assert (table.cursor_row, _cursor_key(pane)) == (1, "c-3")
        assert _detail(pane)[0] == "gamma"
        await refresh(ALPHA)
        assert (table.cursor_row, _cursor_key(pane)) == (0, "c-1")
        assert _detail(pane)[0] == "alpha"
        await refresh()
        assert table.row_count == 0
        assert pane.selected_row() is None
        assert _detail(pane) == [pane.empty_label]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("keys", "sent_to", "selected"),
    [
        # Not moved yet: the cursor stays on the first row, whichever it is.
        ((), None, ALPHA),
        (("down",), None, GAMMA),
        # Moved, if only back to the first row: the cursor is on that row.
        (("down", "up"), None, BETA),
        # Sent to a row by the app, if only to the one it is on, counts as moved.
        ((), "c-3", GAMMA),
        ((), "c-2", BETA),
        # A row that is not shown takes no cursor.
        ((), "c-1", ALPHA),
    ],
)
async def test_new_first_row_takes_the_cursor_only_until_the_user_has_moved_it(
    keys: tuple[str, ...], sent_to: str | None, selected: ClusterRow
):
    pane = ComputePane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        assert pane.selected_row() is None
        assert _detail(pane) == [pane.empty_label]
        pane.update_rows([BETA, GAMMA])
        _table(pane).focus()
        await pilot.press(*keys)
        if sent_to is not None:
            pane.move_cursor_to(sent_to)
        await _settle(pilot)

        pane.update_rows([BETA, GAMMA, ALPHA])
        await _settle(pilot)
        assert _keys(pane) == ["c-1", "c-2", "c-3"]
        assert _cursor_key(pane) == selected.cluster_id
        assert _detail(pane)[0] == selected.name


@pytest.mark.asyncio
async def test_filter_hides_rows_and_keeps_the_cursor_on_its_row():
    pane = ComputePane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows([DELTA, GAMMA, BETA, ALPHA])
        await _settle(pilot)
        assert _keys(pane) == ["c-1", "c-2", "c-3", "c-4"]
        _table(pane).move_cursor(row=2)
        await _settle(pilot)
        assert _cursor_key(pane) == "c-3"

        pane.set_filter(lambda row: row.name != "beta")
        await _settle(pilot)
        assert _keys(pane) == ["c-1", "c-3", "c-4"]
        assert _cursor_key(pane) == "c-3"
        assert _detail(pane)[0] == "gamma"

        # The filter stays in force for the rows of the next refresh.
        pane.update_rows([DELTA, GAMMA, BETA, ALPHA, cluster_row("c-5", "beta-2")])
        await _settle(pilot)
        assert _keys(pane) == ["c-1", "c-5", "c-3", "c-4"]
        assert _cursor_key(pane) == "c-3"
        assert _width(pane, "Name") == len("beta-2")

        # The row under the cursor is filtered out: same index, clamped.
        pane.set_filter(lambda row: row.state == "TERMINATED")
        await _settle(pilot)
        assert _keys(pane) == ["c-4"]
        assert _cursor_key(pane) == "c-4"
        assert _detail(pane)[0] == "delta"
        # The widest name went too: the column is as wide as the row left needs.
        assert _width(pane, "Name") == len("delta")

        pane.set_filter(None)
        await _settle(pilot)
        assert _keys(pane) == ["c-1", "c-2", "c-5", "c-3", "c-4"]
        assert _cursor_key(pane) == "c-4"

        pane.set_filter(lambda row: False)
        await _settle(pilot)
        assert _keys(pane) == []
        assert pane.selected_row() is None
        assert _detail(pane) == [pane.empty_label]


@pytest.mark.asyncio
@pytest.mark.parametrize("escape_from", ["input", "table"])
async def test_typed_filter_holds_through_a_refresh_until_esc(escape_from: str):
    pane = ComputePane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        box = pane.query_one(Input)
        pane.update_rows([ALPHA, BETA, GAMMA])
        pane.open_filter()
        await pilot.press("E", "t")
        await _settle(pilot)
        assert pilot.app.focused is box
        assert _keys(pane) == ["c-2"]

        pane.update_rows([ALPHA, BETA, GAMMA, cluster_row("c-5", "beta-2")])
        await _settle(pilot)
        assert _keys(pane) == ["c-2", "c-5"]

        await pilot.press("enter")
        await _settle(pilot)
        assert pilot.app.focused is _table(pane)
        assert box.display and box.value == "Et"
        assert _keys(pane) == ["c-2", "c-5"]

        # The id is in no column.
        pane.open_filter()
        await pilot.press("backspace", "backspace", "c", "-", "3")
        await _settle(pilot)
        assert pilot.app.focused is box
        assert _keys(pane) == ["c-3"]

        if escape_from == "table":
            await pilot.press("enter")
        await pilot.press("escape")
        await _settle(pilot)
        assert pilot.app.focused is _table(pane)
        assert not box.display and box.value == ""
        assert _keys(pane) == ["c-1", "c-2", "c-5", "c-3"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("make_pane", "row", "missing", "columns"),
    [
        (
            ComputePane,
            ALPHA,
            "clusters",
            ("Type", "Name", "State", "Size", "Uptime", "Idle"),
        ),
        (
            functools.partial(RunsPane, window_ms=24 * HOUR_MS),
            _run(1),
            "runs in the last 24 hours",
            ("State", "Run", "Started", "Duration", "Trigger", "Creator"),
        ),
        (
            functools.partial(RunsPane, window_ms=72 * HOUR_MS),
            _run(1),
            "runs in the last 3 days",
            ("State", "Run", "Started", "Duration", "Trigger", "Creator"),
        ),
    ],
)
async def test_table_has_its_columns_and_says_why_it_has_no_rows(
    make_pane: Callable[[], TablePane],
    row: ClusterRow | RunRow,
    missing: str,
    columns: tuple[str, ...],
):
    pane = make_pane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        shown = tuple(column.label.plain for column in _table(pane).ordered_columns)
        assert shown == columns
        line = pane.query_one(".empty-state", Static)
        assert line.display and "Loading" in str(line.visual)

        # No scope is wider than everyone, so there m is no help.
        for scope, widens in [("mine", True), ("tagged", True), ("everyone", False)]:
            pane.update_rows([], scope)
            said = str(line.visual)
            assert line.display and missing in said and scope in said
            assert (" m " in said) is widens

        pane.update_rows([row], "mine")
        assert not line.display

        pane.open_filter()
        await pilot.press("z", "z")
        await _settle(pilot)
        said = str(line.visual)
        assert line.display and "zz" in said and "Esc" in said


@pytest.mark.parametrize(
    ("pane_type", "row", "found"),
    [
        (
            ComputePane,
            cluster_row("c-9", state="PENDING", state_message="Finding", creator=OTHER),
            ["PENDING Finding", OTHER],
        ),
        (
            ComputePane,
            warehouse_row("w-9", health="FAILED", health_message="Lost", creator=OTHER),
            ["w-9", "RUNNING Lost", OTHER],
        ),
        (
            RunsPane,
            run_row(884213, "QUEUED", job_id=5150, queue_reason="Limit", creator=OTHER),
            ["884213", "5150", "QUEUED Limit", OTHER],
        ),
    ],
)
def test_search_text_has_what_the_cells_of_a_narrow_table_lack(pane_type, row, found):
    pane = pane_type()
    shown = " ".join(map(str, pane.cells(row)))
    text = pane.search_text(row)
    # The ids, the reason and the domain of the creator are in no cell.
    assert [value for value in found if value in shown or value not in text] == []
    # What the cells hold, the type of a row on the Compute tab, is found too.
    assert shown in text


@pytest.mark.parametrize(
    ("pane_type", "rows", "order"),
    [
        # Alive first, then by name whatever its case, then by key, clusters
        # and warehouses alike.
        (
            ComputePane,
            [
                cluster_row("c-5", "Zeta"),
                cluster_row("c-4", "alpha", "TERMINATED"),
                warehouse_row("w-1", "BETA"),
                cluster_row("c-3", "beta", "RESIZING"),
                cluster_row("c-2", "Beta"),
                warehouse_row("w-2", "delta", "STARTING"),
                cluster_row("c-1", "gamma", "PENDING"),
                cluster_row("c-6", "eta", "RESTARTING"),
            ],
            [
                "c-2",
                "c-3",
                "warehouse:w-1",
                "c-6",
                "c-5",
                "c-4",
                "warehouse:w-2",
                "c-1",
            ],
        ),
        # Active first, then the newest start, then by run id.
        (
            RunsPane,
            [
                _run(1, "TERMINATED", FIXED_MS - 10 * MINUTE_MS),
                _run(2, "RUNNING", FIXED_MS - 30 * MINUTE_MS),
                _run(5, "RUNNING", FIXED_MS - 5 * MINUTE_MS),
                _run(4, "QUEUED", None),
                _run(3, "PENDING", FIXED_MS - 5 * MINUTE_MS),
                _run(6, "TERMINATED", FIXED_MS - MINUTE_MS),
            ],
            ["3", "5", "2", "4", "6", "1"],
        ),
    ],
)
def test_rows_are_ordered_by_the_sort_key_of_the_pane(pane_type, rows, order):
    pane = pane_type()
    assert [pane.row_key(r) for r in sorted(rows, key=pane.sort_key)] == order


def _texts(cells: tuple) -> list[Text]:
    """The cells that hold workspace text, which must never wrap."""
    texts = [c for c in cells if isinstance(c, Text)]
    assert all(text.no_wrap for text in texts)
    return texts


def test_cluster_cells_and_panel(set_zone):
    set_zone("UTC0")
    now = now_ms()
    pane = ComputePane()
    cells = pane.cells(ALPHA)
    # Runtime, node type and the address of the creator are in the panel only.
    text = "\n".join(str(line) for line in panel(pane, ALPHA))
    for value in (ALPHA.dbr, ALPHA.node_type, ALPHA.creator):
        assert value in text and value not in map(str, cells)

    # An alive cluster says when it last started, its restart included.
    restarted_ms = now - 12 * MINUTE_MS
    alive = dataclasses.replace(
        ALPHA, start_time_ms=now - 2 * DAY_MS, last_restarted_ms=restarted_ms
    )
    started = f"started: 12m ago ({_utc(restarted_ms, '%H:%M:%S')})"
    assert started in map(str, panel(pane, alive))
    ended = dataclasses.replace(alive, state="TERMINATED")
    assert not any(str(line).startswith("started:") for line in panel(pane, ended))

    # Tags in key order on one line, and none without tags.
    assert not any(str(line).startswith("tags:") for line in panel(pane, ALPHA))
    tagged = dataclasses.replace(ALPHA, custom_tags=(("env", "dev"), ("team", "[/x]")))
    assert "tags: env=dev, team=[/x]" in map(str, panel(pane, tagged))


@pytest.mark.parametrize(
    ("row", "roomy", "shown", "idle_style"),
    [
        (ALPHA, False, ["cluster", "alpha", "RUNNING", "2", "-", "- / off"], "yellow"),
        (
            ALPHA,
            True,
            ["cluster", "alpha", "RUNNING", "2", "-", "- / off", "me"],
            "yellow",
        ),
        # A warehouse reports no start and no activity: no uptime, no idle time.
        (
            warehouse_row(),
            False,
            ["warehouse", "reporting", "RUNNING", "Small 1/2", "-", "- / 10m"],
            "",
        ),
        (
            warehouse_row(auto_stop_minutes=0),
            False,
            ["warehouse", "reporting", "RUNNING", "Small 1/2", "-", "- / off"],
            "yellow",
        ),
        (
            warehouse_row(state="STOPPED", clusters=0),
            False,
            ["warehouse", "reporting", "STOPPED", "Small", "-", "-"],
            "",
        ),
        (
            warehouse_row(health="DEGRADED", health_message="Lost", clusters=2),
            True,
            ["warehouse", "reporting", "RUNNING Lost", "Small 2/2"]
            + ["-", "- / 10m", "me"],
            "",
        ),
    ],
)
def test_compute_cells_are_one_for_each_column_roomy_or_not(
    row, roomy, shown, idle_style
):
    pane = ComputePane()
    pane.roomy = roomy
    columns = pane.columns()
    cells = pane.cells(row)

    # Only a roomy table has a column for the creator.
    creator = ("Creator",) if roomy else ()
    assert columns == ("Type", "Name", "State", "Size", "Uptime", "Idle", *creator)
    assert len(cells) == len(columns)
    assert [str(c) for c in cells] == shown
    assert cells[columns.index("Idle")].style == idle_style
    # Only the type and the uptime are bricktop's own text.
    assert len(_texts(cells)) == len(cells) - 2


@pytest.mark.parametrize(
    ("row", "labels", "values"),
    [
        (
            warehouse_row(
                name="[b]bi [/x]",
                health="FAILED",
                health_message="[/why] no capacity",
                sessions=3,
                creator="x[/]y@example.com",
                custom_tags=(("team", "[/t]"),),
            ),
            ["id", "type", "state", "why", "size", "clusters"]
            + ["sessions", "auto-stop", "creator", "tags"],
            ["3f1c9a7be2d40586", "PRO, serverless", "[/why] no capacity"]
            + ["x[/]y@example.com", "team=[/t]"],
        ),
        (
            warehouse_row(state="STOPPED", warehouse_type="CLASSIC", serverless=False),
            ["id", "type", "state", "size", "clusters", "auto-stop", "creator"],
            ["CLASSIC, not serverless", "STOPPED", "Small", "1 (1-2)", "10m"],
        ),
    ],
)
def test_warehouse_panel_has_its_lines_and_shows_brackets_literally(
    row, labels, values
):
    name, *lines = [str(line) for line in panel(ComputePane(), row)]

    assert name == row.name
    assert [line.split(":")[0] for line in lines] == labels
    text = "\n".join(lines)
    assert [value for value in values if value not in text] == []


@pytest.mark.parametrize(
    ("of", "events", "shown"),
    [
        ("c-1", "reading", 1),
        ("c-1", "failed", 1),
        ("c-1", 0, ["no recent events"]),
        ("c-1", 6, [f"{n}m ago TYPE{n} [/d{n}]" for n in range(1, 6)]),
        # An event without details ends with its type. An hour old, so the
        # line still reads the same when the case runs well after collection.
        (
            "c-1",
            (ClusterEventRow(now_ms() - HOUR_MS, "RUNNING", "", "c-1"),),
            ["1h ago RUNNING"],
        ),
        # Events of another cluster are no part of this one's panel.
        ("c-2", 0, None),
    ],
)
def test_cluster_panel_ends_with_its_latest_events_or_how_their_read_went(
    of, events, shown
):
    if isinstance(events, int):
        # Newest first, as the clients give them.
        events = tuple(
            ClusterEventRow(now_ms() - n * MINUTE_MS, f"TYPE{n}", f"[/d{n}]", of)
            for n in range(1, events + 1)
        )
    pane = ComputePane()
    pane.show_events(of, events)

    lines = [str(line) for line in panel(pane, ALPHA)]

    if shown is None:
        assert "recent events" not in lines
        return
    tail = lines[lines.index("recent events") + 1 :]
    assert tail == shown if isinstance(shown, list) else len(tail) == shown


def test_run_start_is_relative_in_the_table_and_has_the_clock_in_the_panel(
    set_zone,
):
    set_zone("UTC0")
    now = now_ms()
    recent = _run(1, "TERMINATED", now - 12 * MINUTE_MS)
    old = _run(2, "RUNNING", now - 2 * DAY_MS - HOUR_MS)
    pane = RunsPane()
    # State, name, trigger and creator are workspace text.
    cells = pane.cells(recent)
    assert len(_texts(cells)) == 4
    assert [str(c) for c in cells] == [
        "SUCCESS",
        "run-1",
        "12m ago",
        "1s",
        "PERIODIC",
        "me",
    ]
    for row, shown, clock in [
        (recent, "12m ago", f" ({_utc(recent.start_time_ms, '%H:%M:%S')})"),
        (old, "2d ago", f" ({_utc(old.start_time_ms, '%Y-%m-%d %H:%M')})"),
        (_run(3, "QUEUED", None), "-", ""),
    ]:
        assert pane.cells(row)[2] == shown
        assert f"started: {shown}{clock}" in map(str, panel(pane, row))


@pytest.mark.usefixtures("clock_stands_still")
@pytest.mark.parametrize(
    ("usual", "style", "told"),
    [
        # Far longer than usual: the cell is in the colour of a hint.
        # What is usual has no seconds once it is a minute or more.
        (30, "yellow", "duration: 2h10m, usually 30s"),
        (59, "yellow", "duration: 2h10m, usually 59s"),
        (60, "yellow", "duration: 2h10m, usually 1m"),
        (44 * 60 + 30, "yellow", "duration: 2h10m, usually 44m"),
        # Not by far: what is usual is told all the same.
        (65 * 60, "", "duration: 2h10m, usually 1h05m"),
        (None, "", "duration: 2h10m"),
    ],
)
def test_duration_of_a_long_run_is_coloured_and_what_is_usual_is_told(
    usual, style, told
):
    row = run_row(start_time_ms=FIXED_MS - 130 * MINUTE_MS, usual_seconds=usual)
    pane = RunsPane()

    made = pane.cells(row)[pane.COLUMNS.index("Duration")]

    assert (str(made), getattr(made, "style", "")) == ("2h10m", style)
    assert told in map(str, panel(pane, row))
    # The header of the detail of the run says the same.
    assert told in str(_header(row, watching=False)).split("   ")


@pytest.mark.asyncio
async def test_pane_without_a_sort_key_keeps_arrival_order():
    pane = PlainPane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows([("b", "1"), ("a", "2"), ("c", "3")])
        await _settle(pilot)
        assert _keys(pane) == ["b", "a", "c"]
        _table(pane).move_cursor(row=1)
        await _settle(pilot)

        pane.update_rows([("c", "3"), ("d", "4"), ("a", "5")])
        await _settle(pilot)
        assert _keys(pane) == ["c", "d", "a"]
        assert _cursor_key(pane) == "a"
        assert pane.selected_row() == ("a", "5")
        assert _detail(pane) == ["a=5"]


@pytest.mark.asyncio
async def test_pane_with_an_empty_detail_id_is_a_table_over_its_whole_width():
    pane = BarePane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows([("a", "1"), ("b", "2")])
        await _settle(pilot)
        assert _table(pane).size.width == 140
        assert not pane.query(VerticalScroll)
        assert pane.selected_row() == ("a", "1")


@pytest.mark.asyncio
async def test_rebuild_keeps_the_scroll_offset_in_a_tab_shown_or_hidden():
    pane = ComputePane()
    rows = _many_clusters(60)
    app = TabbedHostApp(pane)
    async with app.run_test(size=(120, 24)) as pilot:
        table = _table(pane)
        tabs = app.query_one(TabbedContent)

        async def show(shown: list[ClusterRow]) -> None:
            pane.update_rows(shown)
            await _settle(pilot)

        async def switch_to(tab: str) -> None:
            tabs.active = tab
            await _settle(pilot)

        # The first rows arrive while the tab is hidden.
        await show(rows)
        await switch_to("tab-pane")
        assert _cursor_key(pane) == "c-000"
        table.move_cursor(row=40)
        await _settle(pilot)
        offset = table.scroll_offset
        assert offset.y > 0
        assert _last_visible_row(table) == 40

        # The cursor row moves up one line and stays inside the viewport,
        # whether the tab shows or not.
        await show(rows[1:])
        assert (table.cursor_row, _cursor_key(pane)) == (39, "c-040")
        assert table.scroll_offset == offset
        await switch_to("tab-other")
        await show(rows[2:])
        await switch_to("tab-pane")
        assert (table.cursor_row, _cursor_key(pane)) == (38, "c-040")
        assert table.scroll_offset == offset

        # The cursor row moves below the viewport: the table follows it.
        table.move_cursor(row=_last_visible_row(table))
        await _settle(pilot)
        assert table.scroll_offset == offset
        key = _cursor_key(pane)
        await show([cluster_row("c-0", "a-new-cluster"), *rows[2:]])
        assert _cursor_key(pane) == key
        assert table.scroll_offset == offset + (0, 1)
        assert _last_visible_row(table) == table.cursor_row

        # A cursor the user scrolled away from is not scrolled back to.
        table.move_cursor(row=2)
        await _settle(pilot)
        table.scroll_to(y=30, animate=False)
        await _settle(pilot)
        assert table.scroll_offset.y == 30
        await show(rows[2:])
        assert (table.cursor_row, _cursor_key(pane)) == (1, "c-003")
        assert table.scroll_offset.y == 30

        # The table gets shorter than the offset: it is clamped.
        table.move_cursor(row=50)
        await _settle(pilot)
        assert table.scroll_offset.y > 0
        await show(rows[:10])
        assert table.scroll_offset.y == 0
        assert (table.cursor_row, _cursor_key(pane)) == (9, "c-009")


@pytest.mark.asyncio
async def test_in_place_update_widens_a_column_only_when_needed(monkeypatch):
    pane = ComputePane()
    long_name = "beta with a much longer name than any other cluster"
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        table = _table(pane)
        update_cell = table.update_cell
        widened: list[tuple[str, str]] = []

        def spy(
            row_key: str, column_key: ColumnKey, value: object, *, update_width: bool
        ) -> None:
            if update_width:
                widened.append((row_key, str(column_key.value)))
            update_cell(row_key, column_key, value, update_width=update_width)

        monkeypatch.setattr(table, "update_cell", spy)

        # The second call updates in place before the table measured the rows.
        pane.update_rows([ALPHA, BETA, GAMMA])
        pane.update_rows([ALPHA, BETA, GAMMA])
        await _settle(pilot)
        pane.update_rows([ALPHA, BETA, GAMMA])
        await _settle(pilot)
        assert widened == []
        assert long_name not in table_text(table)

        renamed = dataclasses.replace(BETA, name=long_name)
        pane.update_rows([ALPHA, renamed, GAMMA])
        await _settle(pilot)
        assert widened == [("c-2", "Name")]
        assert _keys(pane) == ["c-1", "c-2", "c-3"]
        assert long_name in table_text(table)
        assert "RUNNING" in table_text(table)

        # Longer than before, but the column is already wide enough.
        widened.clear()
        pane.update_rows([dataclasses.replace(ALPHA, name="alpha-2"), renamed, GAMMA])
        await _settle(pilot)
        assert table.get_cell("c-1", "Name").plain == "alpha-2"
        assert widened == []


def test_cell_is_literal_text_that_never_wraps():
    made = cell("[b]etl [/prod]", "bold green")
    assert isinstance(made, Text)
    assert made.plain == "[b]etl [/prod]"
    assert made.style == "bold green"
    assert made.no_wrap is True
    assert cell("x").style == ""


FINDING = "Finding instances for new nodes, acquiring more instances if necessary"
QUEUED = "Queued due to reaching maximum concurrent runs of 1."
WORKLOAD_FAILED = "Workload failed, see run output for details"
BRACKETED = "[Errno 61] Connection refused [/b]"


def _cluster_with(state: str, **fields: str) -> ClusterRow:
    return cluster_row("c-1", "alpha", state, **fields)


def _run_with(lifecycle_state: str, result_state: str = "", **fields: str) -> RunRow:
    return run_row(7, lifecycle_state, result_state, **fields)


def _parts(text: Text) -> list[tuple[str, str]]:
    """The styled parts of a cell; the whole cell for a cell of one style."""
    if not text.spans:
        return [(text.plain, str(text.style))]
    # A style on the cell as a whole would colour the reason too.
    assert text.style == ""
    return [(text.plain[s.start : s.end], str(s.style)) for s in text.spans]


def _says_why(pane: TablePane, row: ClusterRow | RunRow, label: str) -> list[str]:
    """The why and terminated lines of the panel, which follow the label line."""
    detail = [str(line) for line in panel(pane, row)]
    start = next(i for i, line in enumerate(detail) if line.startswith(label)) + 1
    told = [line for line in detail if line.startswith(("why:", "terminated:"))]
    assert detail[start : start + len(told)] == told
    return told


@pytest.mark.parametrize(
    ("row", "parts", "told"),
    [
        (_cluster_with("RUNNING"), [("RUNNING", "bold green")], []),
        (
            _cluster_with("RUNNING", state_message="Started"),
            [("RUNNING", "bold green")],
            [],
        ),
        # Only an ended cluster is told by its termination code.
        (
            _cluster_with("RUNNING", termination_code="INACTIVITY"),
            [("RUNNING", "bold green")],
            [],
        ),
        (_cluster_with("TERMINATED"), [("TERMINATED", "dim")], []),
        # A normal end is worth a line, but it is no problem.
        (
            _cluster_with(
                "TERMINATED",
                termination_type="SUCCESS",
                termination_code="INACTIVITY",
                state_message="Inactive cluster terminated (inactive for 120 minutes).",
            ),
            [("TERMINATED", "dim")],
            ["terminated: INACTIVITY"],
        ),
        (
            _cluster_with(
                "TERMINATING",
                termination_type="SUCCESS",
                termination_code="USER_REQUEST",
            ),
            [("TERMINATING", "red")],
            ["terminated: USER_REQUEST"],
        ),
        (
            _cluster_with("PENDING", state_message="Finding instances"),
            [("PENDING", "yellow"), (" Finding instances", "dim")],
            ["why: Finding instances"],
        ),
        (
            _cluster_with("RESIZING", state_message=FINDING),
            [("RESIZING", "yellow"), (" Finding instances for new...", "dim")],
            [f"why: {FINDING}"],
        ),
        # The cell has the code only, the panel the message as well.
        (
            _cluster_with(
                "TERMINATED",
                termination_type="CLOUD_FAILURE",
                termination_code="DRIVER_UNREACHABLE",
                state_message=f"Driver is down:\n\n  {BRACKETED}",
            ),
            [("TERMINATED", "dim"), (" DRIVER_UNREACHABLE", "dim")],
            [f"why: DRIVER_UNREACHABLE - Driver is down: {BRACKETED}"],
        ),
        (
            _cluster_with("ERROR", state_message=BRACKETED),
            [("ERROR", "bold red"), (" [Errno 61] Connection ref...", "dim")],
            [f"why: {BRACKETED}"],
        ),
        (
            _run_with("RUNNING", state_message="In run", queue_reason=QUEUED),
            [("RUNNING", "bold green")],
            [],
        ),
        (
            _run_with("TERMINATED", "SUCCESS", termination_code="SUCCESS"),
            [("SUCCESS", "green")],
            [],
        ),
        (
            _run_with("TERMINATED", "CANCELED", state_message="Run cancelled."),
            [("CANCELED", "dim")],
            [],
        ),
        (_run_with("TERMINATED", "FAILED"), [("FAILED", "bold red")], []),
        (_run_with("QUEUED"), [("QUEUED", "yellow")], []),
        (_run_with("BLOCKED"), [("BLOCKED", "yellow")], []),
        # A reason that only repeats the state is not shown twice.
        (
            _run_with("INTERNAL_ERROR", termination_code="INTERNAL_ERROR"),
            [("INTERNAL_ERROR", "bold red")],
            ["why: INTERNAL_ERROR"],
        ),
        (
            _run_with("INTERNAL_ERROR", termination_code="CLUSTER_ERROR"),
            [("INTERNAL_ERROR", "bold red"), (" CLUSTER_ERROR", "dim")],
            ["why: CLUSTER_ERROR"],
        ),
        (
            _run_with(
                "TERMINATED",
                "FAILED",
                termination_code="RUN_EXECUTION_ERROR",
                termination_message=f"Task etl failed:\n  {BRACKETED}",
                state_message=WORKLOAD_FAILED,
            ),
            [("FAILED", "bold red"), (" RUN_EXECUTION_ERROR", "dim")],
            [
                f"why: RUN_EXECUTION_ERROR - Task etl failed: {BRACKETED}"
                f" - {WORKLOAD_FAILED}"
            ],
        ),
        # The status and the state of a run can carry the same message.
        (
            _run_with(
                "INTERNAL_ERROR",
                "FAILED",
                termination_code="CLUSTER_ERROR",
                termination_message=WORKLOAD_FAILED,
                state_message=WORKLOAD_FAILED,
            ),
            [("FAILED", "bold red"), (" CLUSTER_ERROR", "dim")],
            [f"why: CLUSTER_ERROR - {WORKLOAD_FAILED}"],
        ),
        (
            _run_with(
                "TERMINATED",
                "TIMEDOUT",
                termination_message=BRACKETED,
                state_message=WORKLOAD_FAILED,
            ),
            [("TIMEDOUT", "red"), (" Workload failed, see run ...", "dim")],
            [f"why: {BRACKETED} - {WORKLOAD_FAILED}"],
        ),
        (
            _run_with("QUEUED", queue_reason=QUEUED, state_message="Waiting"),
            [("QUEUED", "yellow"), (" Queued due to reaching ma...", "dim")],
            [f"why: {QUEUED} - Waiting"],
        ),
        (
            _run_with("PENDING", state_message="Waiting for cluster"),
            [("PENDING", "yellow"), (" Waiting for cluster", "dim")],
            ["why: Waiting for cluster"],
        ),
        (
            _run_with("BLOCKED", state_message=BRACKETED),
            [("BLOCKED", "yellow"), (" [Errno 61] Connection ref...", "dim")],
            [f"why: {BRACKETED}"],
        ),
    ],
)
def test_state_cell_and_panel_say_why(row, parts, told):
    is_cluster = isinstance(row, ClusterRow)
    pane = ComputePane() if is_cluster else RunsPane()
    state = pane.COLUMNS.index("State")
    # Without the room the cell is the state alone; the panel says why anyway.
    assert _parts(pane.cells(row)[state]) == parts[:1]
    pane.roomy = True
    made = pane.cells(row)[state]

    assert _parts(made) == parts
    assert made.no_wrap is True
    assert _says_why(pane, row, "state:" if is_cluster else "result:") == told


@pytest.mark.asyncio
async def test_reason_is_in_the_state_cell_only_while_the_table_is_roomy():
    pane = ComputePane()
    waiting = _cluster_with("PENDING", state_message="Finding instances")
    async with HostApp(pane).run_test(size=(130, 36)) as pilot:
        pane.update_rows([waiting, BETA])
        for width, roomy in [(130, False), (200, True), (130, False)]:
            await pilot.resize_terminal(width, 36)
            await _settle(pilot)
            shown = _table(pane).get_cell("c-1", "State").plain
            assert (waiting.reason in shown) is roomy, width
            # The columns are measured again: as wide as the cells are now.
            assert _width(pane, "State") == len(shown), width
            # And drawn that wide: the cell is whole on the screen.
            assert shown in table_text(_table(pane)), width


@pytest.mark.parametrize(
    ("reason", "shown"),
    [
        ("x" * 27, "x" * 27),
        ("x" * 28, "x" * 28),
        ("x" * 29, "x" * 25 + "..."),
        ("x" * 300, "x" * 25 + "..."),
    ],
)
def test_state_cell_cuts_a_reason_longer_than_28_characters(reason, shown):
    cluster = _cluster_with("PENDING", state_message=reason)
    run = _run_with("QUEUED", queue_reason=reason)
    clusters, runs = ComputePane(), RunsPane()
    clusters.roomy = runs.roomy = True

    assert clusters.cells(cluster)[2].plain == f"PENDING {shown}"
    assert runs.cells(run)[0].plain == f"QUEUED {shown}"
    assert len(shown) <= 28
