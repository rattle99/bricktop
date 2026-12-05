"""TablePane keeps the cursor on a row key through refreshes, order and filter."""

from __future__ import annotations

import dataclasses
import time
from pathlib import Path

import pytest
from rich.text import Text
from textual.app import App, ComposeResult
from textual.widget import Widget
from textual.widgets import DataTable, Input, Static, TabbedContent, TabPane
from textual.widgets.data_table import ColumnKey

import bricktop.app
from bricktop.services.databricks import ClusterRow, RunRow
from bricktop.widgets.clusters_pane import ClustersPane
from bricktop.widgets.dashboard import DashboardPane
from bricktop.widgets.formatting import cell
from bricktop.widgets.runs_pane import RunsPane
from bricktop.widgets.table_pane import TablePane

T0_MS = 1_700_000_000_000
MINUTE_MS = 60_000
DAY_MS = 24 * 60 * MINUTE_MS


def _cluster(cluster_id: str, name: str, state: str = "RUNNING") -> ClusterRow:
    return ClusterRow(
        cluster_id=cluster_id,
        name=name,
        state=state,
        workers=2,
        min_workers=None,
        max_workers=None,
        dbr="14.3.x-scala2.12",
        node_type="i3.xlarge",
        creator="me@example.com",
        start_time_ms=None,
        last_restarted_ms=None,
        last_activity_ms=None,
        source="UI",
        raw=None,
    )


def _run(
    run_id: int, lifecycle_state: str = "RUNNING", start_time_ms: int | None = T0_MS
) -> RunRow:
    active = lifecycle_state != "TERMINATED"
    return RunRow(
        run_id=run_id,
        job_id=42,
        run_name=f"run-{run_id}",
        job_name=f"run-{run_id}",
        lifecycle_state=lifecycle_state,
        result_state="" if active else "SUCCESS",
        start_time_ms=start_time_ms,
        end_time_ms=None if active or start_time_ms is None else start_time_ms + 1000,
        setup_ms=0,
        execution_ms=0,
        cleanup_ms=0,
        cluster_id="0512-abc",
        trigger="PERIODIC",
        run_page_url="https://dbc.example/#job/42/run/1",
        creator="me@example.com",
        raw=None,
    )


ALPHA = _cluster("c-1", "alpha")
BETA = _cluster("c-2", "beta")
GAMMA = _cluster("c-3", "gamma")
DELTA = _cluster("c-4", "delta", state="TERMINATED")


def _many_clusters(count: int) -> list[ClusterRow]:
    return [_cluster(f"c-{i:03d}", f"cluster-{i:03d}") for i in range(count)]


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


def _row(pane: TablePane, key: str) -> list[str]:
    return [str(value) for value in _table(pane).get_row(key)]


def _detail(pane: TablePane) -> list[str]:
    content = pane.query_one(f"#{pane.detail_content_id}", Static)
    return str(content.visual).split("\n")


def _utc(ms: int, layout: str) -> str:
    return time.strftime(layout, time.gmtime(ms / 1000))


def _shown(table: DataTable) -> str:
    return "\n".join(table.render_line(y).text for y in range(table.size.height))


def _last_visible_row(table: DataTable) -> int:
    header = table.header_height
    return table.scroll_offset.y + table.scrollable_content_region.height - header - 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cursor_row", [1, 2])
async def test_removing_a_row_above_keeps_the_cursor_on_its_row(cursor_row: int):
    pane = ClustersPane()
    selected = [ALPHA, BETA, GAMMA][cursor_row]
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows([ALPHA, BETA, GAMMA])
        await _settle(pilot)
        _table(pane).move_cursor(row=cursor_row)
        await _settle(pilot)
        assert _cursor_key(pane) == selected.cluster_id
        assert _detail(pane)[0] == selected.name

        pane.update_rows([BETA, GAMMA])
        await _settle(pilot)
        assert _keys(pane) == ["c-2", "c-3"]
        assert _cursor_key(pane) == selected.cluster_id
        assert _table(pane).cursor_row == cursor_row - 1
        assert _detail(pane)[0] == selected.name
        assert pane.selected_row() == selected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("keys", "selected"),
    [
        # Not moved yet: the cursor stays on the first row, whichever it is.
        ((), ALPHA),
        (("down",), GAMMA),
        # Moved, if only back to the first row: the cursor is on that row.
        (("down", "up"), BETA),
    ],
)
async def test_new_first_row_takes_the_cursor_only_until_the_user_has_moved_it(
    keys: tuple[str, ...], selected: ClusterRow
):
    pane = ClustersPane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows([BETA, GAMMA])
        _table(pane).focus()
        await pilot.press(*keys)
        await _settle(pilot)

        pane.update_rows([BETA, GAMMA, ALPHA])
        await _settle(pilot)
        assert _keys(pane) == ["c-1", "c-2", "c-3"]
        assert _cursor_key(pane) == selected.cluster_id
        assert _detail(pane)[0] == selected.name


@pytest.mark.asyncio
async def test_state_change_that_reorders_keeps_the_cursor_on_its_row():
    pane = ClustersPane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows([ALPHA, BETA, GAMMA])
        await _settle(pilot)
        _table(pane).move_cursor(row=1)
        await _settle(pilot)
        assert _cursor_key(pane) == "c-2"

        terminated = dataclasses.replace(BETA, state="TERMINATED")
        pane.update_rows([ALPHA, terminated, GAMMA])
        await _settle(pilot)
        assert _keys(pane) == ["c-1", "c-3", "c-2"]
        assert _cursor_key(pane) == "c-2"
        assert "state: TERMINATED" in _detail(pane)


@pytest.mark.asyncio
async def test_update_in_place_refreshes_cells_and_detail():
    pane = ClustersPane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows([ALPHA, BETA, GAMMA])
        await _settle(pilot)
        _table(pane).move_cursor(row=1)
        await _settle(pilot)

        resizing = dataclasses.replace(BETA, state="RESIZING")
        pane.update_rows([ALPHA, resizing, GAMMA])
        await _settle(pilot)
        assert _keys(pane) == ["c-1", "c-2", "c-3"]
        assert _table(pane).get_cell("c-2", "State").plain == "RESIZING"
        assert _cursor_key(pane) == "c-2"
        assert "state: RESIZING" in _detail(pane)
        assert pane.selected_row() == resizing


@pytest.mark.asyncio
async def test_cursor_keeps_its_index_when_its_row_disappears():
    pane = ClustersPane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows([ALPHA, BETA, GAMMA])
        await _settle(pilot)
        _table(pane).move_cursor(row=1)
        await _settle(pilot)
        assert _cursor_key(pane) == "c-2"

        pane.update_rows([ALPHA, GAMMA])
        await _settle(pilot)
        assert _table(pane).cursor_row == 1
        assert _cursor_key(pane) == "c-3"
        assert _detail(pane)[0] == "gamma"

        # The last row goes: the index is clamped to the shorter table.
        pane.update_rows([ALPHA])
        await _settle(pilot)
        assert _table(pane).cursor_row == 0
        assert _cursor_key(pane) == "c-1"
        assert _detail(pane)[0] == "alpha"

        pane.update_rows([])
        await _settle(pilot)
        assert _table(pane).row_count == 0
        assert pane.selected_row() is None
        assert _detail(pane) == ["Select a cluster"]


@pytest.mark.asyncio
async def test_filter_hides_rows_and_keeps_the_cursor_on_its_row():
    pane = ClustersPane()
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
        pane.update_rows([DELTA, GAMMA, BETA, ALPHA, _cluster("c-5", "beta-2")])
        await _settle(pilot)
        assert _keys(pane) == ["c-1", "c-5", "c-3", "c-4"]
        assert _cursor_key(pane) == "c-3"

        # The row under the cursor is filtered out: same index, clamped.
        pane.set_filter(lambda row: row.state == "TERMINATED")
        await _settle(pilot)
        assert _keys(pane) == ["c-4"]
        assert _cursor_key(pane) == "c-4"
        assert _detail(pane)[0] == "delta"

        pane.set_filter(None)
        await _settle(pilot)
        assert _keys(pane) == ["c-1", "c-2", "c-5", "c-3", "c-4"]
        assert _cursor_key(pane) == "c-4"

        pane.set_filter(lambda row: False)
        await _settle(pilot)
        assert _keys(pane) == []
        assert pane.selected_row() is None
        assert _detail(pane) == ["Select a cluster"]


@pytest.mark.asyncio
@pytest.mark.parametrize("escape_from", ["input", "table"])
async def test_typed_filter_holds_through_a_refresh_until_esc(escape_from: str):
    pane = ClustersPane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        box = pane.query_one(Input)
        pane.update_rows([ALPHA, BETA, GAMMA])
        pane.open_filter()
        await pilot.press("E", "t")
        await _settle(pilot)
        assert pilot.app.focused is box
        assert _keys(pane) == ["c-2"]

        pane.update_rows([ALPHA, BETA, GAMMA, _cluster("c-5", "beta-2")])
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
    ("pane_type", "row", "missing"),
    [
        (ClustersPane, ALPHA, "clusters"),
        (RunsPane, _run(1), "runs in the last 24 hours"),
    ],
)
async def test_table_without_rows_says_why_and_which_key_helps(
    pane_type: type[TablePane], row: ClusterRow | RunRow, missing: str
):
    pane = pane_type()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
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


def test_run_search_text_has_the_run_id_and_the_job_id():
    run = dataclasses.replace(_run(884213), job_id=5150, run_name="nightly")
    assert {"884213", "5150"} <= set(RunsPane().search_text(run).split())


@pytest.mark.asyncio
async def test_selected_row_follows_the_cursor():
    pane = ClustersPane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        await _settle(pilot)
        assert pane.selected_row() is None
        assert _detail(pane) == ["Select a cluster"]

        pane.update_rows([ALPHA, BETA, GAMMA])
        await _settle(pilot)
        assert pane.selected_row() == ALPHA
        assert _detail(pane)[0] == "alpha"

        _table(pane).focus()
        await pilot.press("down")
        await _settle(pilot)
        assert pane.selected_row() == BETA
        assert _detail(pane)[0] == "beta"


@pytest.mark.asyncio
async def test_clusters_show_alive_first_then_by_name_then_by_id():
    pane = ClustersPane()
    rows = [
        _cluster("c-5", "Zeta"),
        _cluster("c-4", "alpha", state="TERMINATED"),
        _cluster("c-3", "beta", state="RESIZING"),
        _cluster("c-2", "Beta"),
        _cluster("c-1", "gamma", state="PENDING"),
        _cluster("c-6", "eta", state="RESTARTING"),
    ]
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows(rows)
        await _settle(pilot)
        assert _keys(pane) == ["c-2", "c-3", "c-6", "c-5", "c-4", "c-1"]


@pytest.mark.asyncio
async def test_runs_show_active_first_then_newest_start_then_by_run_id():
    pane = RunsPane()
    rows = [
        _run(1, "TERMINATED", T0_MS - 10 * MINUTE_MS),
        _run(2, "RUNNING", T0_MS - 30 * MINUTE_MS),
        _run(5, "RUNNING", T0_MS - 5 * MINUTE_MS),
        _run(4, "QUEUED", None),
        _run(3, "PENDING", T0_MS - 5 * MINUTE_MS),
        _run(6, "TERMINATED", T0_MS - MINUTE_MS),
    ]
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows(rows)
        await _settle(pilot)
        assert _keys(pane) == ["3", "5", "2", "4", "6", "1"]
        assert pane.selected_row() == rows[4]
        assert _detail(pane)[0] == "run-3"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("pane_type", "columns"),
    [
        (ClustersPane, ("Name", "State", "Workers", "Uptime", "Idle", "Creator")),
        (RunsPane, ("State", "Run", "Started", "Duration", "Trigger", "Creator")),
    ],
)
async def test_table_has_exactly_its_six_columns(
    pane_type: type[TablePane], columns: tuple[str, ...]
):
    assert pane_type.COLUMNS == columns
    pane = pane_type()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        await _settle(pilot)
        shown = tuple(column.label.plain for column in _table(pane).ordered_columns)
        assert shown == columns


@pytest.mark.asyncio
@pytest.mark.parametrize("pane_type", [ClustersPane, RunsPane])
async def test_stylesheet_gives_the_table_more_room_than_the_panel(
    pane_type: type[TablePane],
):
    pane = pane_type()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        await _settle(pilot)
        table_side = pane.query_one(f"#{pane.table_id}-wrap")
        panel = pane.query_one(f"#{pane.detail_id}")
        # A pane the stylesheet does not select splits its width in half.
        assert table_side.outer_size.width > 2 * panel.outer_size.width


@pytest.mark.asyncio
async def test_cluster_runtime_and_node_type_are_shown_in_the_panel_only():
    pane = ClustersPane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows([ALPHA])
        await _settle(pilot)
        cells = _row(pane, "c-1")
        assert cells == ["alpha", "RUNNING", "2", "-", "- / off", "me@example.com"]
        assert "DBR: 14.3.x-scala2.12" in _detail(pane)
        assert "node: i3.xlarge" in _detail(pane)


@pytest.mark.asyncio
async def test_run_start_is_relative_in_the_table_and_has_the_clock_in_the_panel(
    set_zone,
):
    set_zone("UTC0")
    now_ms = int(time.time() * 1000)
    recent = _run(1, "TERMINATED", now_ms - 12 * MINUTE_MS)
    old = _run(2, "RUNNING", now_ms - 2 * DAY_MS - 60 * MINUTE_MS)
    unknown = _run(3, "QUEUED", None)
    started = {
        "1": f"12m ago ({_utc(recent.start_time_ms, '%H:%M:%S')})",
        "2": f"2d ago ({_utc(old.start_time_ms, '%Y-%m-%d %H:%M')})",
        "3": "-",
    }
    pane = RunsPane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows([recent, old, unknown])
        await _settle(pilot)
        table = _table(pane)
        cells = _row(pane, "1")
        assert cells == ["SUCCESS", "run-1", "12m ago", "1s", "PERIODIC", "me"]
        assert table.get_cell("2", "Started") == "2d ago"
        assert table.get_cell("3", "Started") == "-"

        for key, shown in started.items():
            table.move_cursor(row=table.get_row_index(key))
            await _settle(pilot)
            detail = _detail(pane)
            assert detail[0] == f"run-{key}"
            assert f"started: {shown}" in detail
            assert f"run_id: {key}" in detail
            assert "cluster: 0512-abc" in detail


def test_cluster_panel_says_when_an_alive_cluster_started(set_zone):
    set_zone("UTC0")
    now_ms = int(time.time() * 1000)
    restarted_ms = now_ms - 12 * MINUTE_MS
    alive = dataclasses.replace(
        ALPHA, start_time_ms=now_ms - 2 * DAY_MS, last_restarted_ms=restarted_ms
    )
    ended = dataclasses.replace(alive, state="TERMINATED")
    pane = ClustersPane()

    started = f"started: 12m ago ({_utc(restarted_ms, '%H:%M:%S')})"
    assert started in pane.render_detail(alive).split("\n")
    assert "started:" not in pane.render_detail(ended)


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
async def test_rebuild_keeps_the_scroll_offset():
    pane = ClustersPane()
    rows = _many_clusters(60)
    async with HostApp(pane).run_test(size=(120, 24)) as pilot:
        table = _table(pane)
        pane.update_rows(rows)
        await _settle(pilot)
        table.move_cursor(row=40)
        await _settle(pilot)
        offset = table.scroll_offset
        assert offset.y > 0
        assert _last_visible_row(table) == 40

        # The cursor row moves up one line and stays inside the viewport.
        pane.update_rows(rows[1:])
        await _settle(pilot)
        assert _cursor_key(pane) == "c-040"
        assert table.cursor_row == 39
        assert table.scroll_offset == offset

        # The cursor row moves below the viewport: the table follows it.
        table.move_cursor(row=_last_visible_row(table))
        await _settle(pilot)
        assert table.scroll_offset == offset
        pane.update_rows([_cluster("c-0", "a-new-cluster"), *rows[1:]])
        await _settle(pilot)
        assert _cursor_key(pane) == "c-041"
        assert table.scroll_offset == offset + (0, 1)
        assert _last_visible_row(table) == table.cursor_row


@pytest.mark.asyncio
async def test_rebuild_does_not_scroll_back_to_a_cursor_left_out_of_view():
    pane = ClustersPane()
    rows = _many_clusters(60)
    async with HostApp(pane).run_test(size=(120, 24)) as pilot:
        table = _table(pane)
        pane.update_rows(rows)
        await _settle(pilot)
        table.move_cursor(row=2)
        await _settle(pilot)
        table.scroll_to(y=30, animate=False)
        await _settle(pilot)
        assert table.scroll_offset.y == 30

        pane.update_rows(rows[1:])
        await _settle(pilot)
        assert _cursor_key(pane) == "c-002"
        assert table.cursor_row == 1
        assert table.scroll_offset.y == 30


@pytest.mark.asyncio
async def test_rebuild_in_a_hidden_tab_keeps_cursor_and_scroll_offset():
    pane = ClustersPane()
    rows = _many_clusters(60)
    app = TabbedHostApp(pane)
    async with app.run_test(size=(120, 24)) as pilot:
        table = _table(pane)
        tabs = app.query_one(TabbedContent)
        pane.update_rows(rows)
        await _settle(pilot)
        tabs.active = "tab-pane"
        await _settle(pilot)
        assert _cursor_key(pane) == "c-000"
        table.move_cursor(row=40)
        await _settle(pilot)
        offset = table.scroll_offset
        assert offset.y > 0

        tabs.active = "tab-other"
        await _settle(pilot)
        pane.update_rows(rows[1:])
        await _settle(pilot)
        tabs.active = "tab-pane"
        await _settle(pilot)
        assert _cursor_key(pane) == "c-040"
        assert table.cursor_row == 39
        assert table.scroll_offset == offset


@pytest.mark.asyncio
async def test_scroll_offset_is_clamped_when_the_table_gets_shorter():
    pane = ClustersPane()
    rows = _many_clusters(60)
    async with HostApp(pane).run_test(size=(120, 24)) as pilot:
        table = _table(pane)
        pane.update_rows(rows)
        await _settle(pilot)
        table.move_cursor(row=50)
        await _settle(pilot)
        assert table.scroll_offset.y > 0

        pane.update_rows(rows[:10])
        await _settle(pilot)
        assert table.scroll_offset.y == 0
        assert table.cursor_row == 9
        assert _cursor_key(pane) == "c-009"


@pytest.mark.asyncio
async def test_longer_value_widens_its_column_in_place():
    pane = ClustersPane()
    long_name = "beta with a much longer name than any other cluster"
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        table = _table(pane)
        pane.update_rows([ALPHA, BETA, GAMMA])
        await _settle(pilot)
        assert long_name not in _shown(table)

        renamed = dataclasses.replace(BETA, name=long_name)
        pane.update_rows([ALPHA, renamed, GAMMA])
        await _settle(pilot)
        assert _keys(pane) == ["c-1", "c-2", "c-3"]
        assert long_name in _shown(table)
        assert "RUNNING" in _shown(table)


@pytest.mark.asyncio
async def test_in_place_update_asks_for_a_width_update_only_when_needed(monkeypatch):
    pane = ClustersPane()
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

        renamed = dataclasses.replace(BETA, name=long_name)
        pane.update_rows([ALPHA, renamed, GAMMA])
        await _settle(pilot)
        assert widened == [("c-2", "Name")]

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


@pytest.mark.asyncio
async def test_workspace_text_cells_do_not_wrap():
    cluster = ALPHA
    run = _run(7)
    # Name, state, idle and creator of a cluster; state, name, trigger and
    # creator of a run.
    for pane, row, text_cells in ((ClustersPane(), cluster, 4), (RunsPane(), run, 4)):
        async with HostApp(pane).run_test(size=(140, 40)) as pilot:
            pane.update_rows([row])
            await _settle(pilot)
            texts = [c for c in _table(pane).get_row_at(0) if isinstance(c, Text)]
            assert len(texts) == text_cells
            assert all(text.no_wrap for text in texts)

    dashboard = DashboardPane()
    async with HostApp(dashboard).run_test(size=(140, 40)) as pilot:
        dashboard.update_clusters([cluster])
        dashboard.update_runs([run])
        await _settle(pilot)
        for table_id in ("#dash-clusters-table", "#dash-runs-table"):
            row = dashboard.query_one(table_id, DataTable).get_row_at(0)
            texts = [c for c in row if isinstance(c, Text)]
            assert len(texts) == 2
            assert all(text.no_wrap for text in texts)


FINDING = "Finding instances for new nodes, acquiring more instances if necessary"
QUEUED = "Queued due to reaching maximum concurrent runs of 1."
WORKLOAD_FAILED = "Workload failed, see run output for details"
BRACKETED = "[Errno 61] Connection refused [/b]"


def _parts(text: Text) -> list[tuple[str, str]]:
    """The styled parts of a cell, each as its text and its style."""
    return [(text.plain[s.start : s.end], str(s.style)) for s in text.spans]


@pytest.mark.parametrize(
    ("row", "shown", "style"),
    [
        (ALPHA, "RUNNING", "bold green"),
        (dataclasses.replace(ALPHA, state_message="Started"), "RUNNING", "bold green"),
        (DELTA, "TERMINATED", "dim"),
        (
            dataclasses.replace(
                DELTA, termination_type="SUCCESS", termination_code="INACTIVITY"
            ),
            "TERMINATED",
            "dim",
        ),
    ],
)
def test_cluster_state_cell_without_a_reason_is_the_state_alone(row, shown, style):
    state = ClustersPane().cells(row)[1]

    assert (state.plain, state.style, state.spans) == (shown, style, [])


@pytest.mark.parametrize(
    ("row", "state", "style", "reason"),
    [
        (
            dataclasses.replace(
                ALPHA, state="PENDING", state_message="Finding instances"
            ),
            "PENDING",
            "yellow",
            "Finding instances",
        ),
        (
            dataclasses.replace(ALPHA, state="RESIZING", state_message=FINDING),
            "RESIZING",
            "yellow",
            "Finding instances for new...",
        ),
        (
            dataclasses.replace(
                DELTA,
                termination_type="CLOUD_FAILURE",
                termination_code="DRIVER_UNREACHABLE",
                state_message=FINDING,
            ),
            "TERMINATED",
            "dim",
            "DRIVER_UNREACHABLE",
        ),
        (
            dataclasses.replace(ALPHA, state="ERROR", state_message=BRACKETED),
            "ERROR",
            "bold red",
            "[Errno 61] Connection ref...",
        ),
    ],
)
def test_cluster_state_cell_shows_the_reason_dimmed_after_the_state(
    row, state, style, reason
):
    made = ClustersPane().cells(row)[1]

    assert made.plain == f"{state} {reason}"
    assert _parts(made) == [(state, style), (f" {reason}", "dim")]
    assert (made.style, made.no_wrap) == ("", True)


def _run_with(lifecycle_state: str, result_state: str = "", **fields: str) -> RunRow:
    row = _run(7, lifecycle_state)
    return dataclasses.replace(row, result_state=result_state, **fields)


@pytest.mark.parametrize(
    ("row", "shown", "style"),
    [
        (_run_with("RUNNING", state_message="In run"), "RUNNING", "bold green"),
        (
            _run_with("TERMINATED", "SUCCESS", termination_code="SUCCESS"),
            "SUCCESS",
            "green",
        ),
        (
            _run_with("TERMINATED", "CANCELED", state_message="Run cancelled."),
            "CANCELED",
            "dim",
        ),
        (_run_with("TERMINATED", "FAILED"), "FAILED", "bold red"),
        (_run_with("QUEUED"), "QUEUED", "yellow"),
        # A reason that only repeats the state is not shown twice.
        (
            _run_with("INTERNAL_ERROR", termination_code="INTERNAL_ERROR"),
            "INTERNAL_ERROR",
            "bold red",
        ),
    ],
)
def test_run_state_cell_without_a_reason_is_the_state_alone(row, shown, style):
    state = RunsPane().cells(row)[0]

    assert (state.plain, state.style, state.spans) == (shown, style, [])


@pytest.mark.parametrize(
    ("row", "state", "style", "reason"),
    [
        (
            _run_with(
                "TERMINATED",
                "FAILED",
                termination_code="RUN_EXECUTION_ERROR",
                termination_message=BRACKETED,
                state_message=WORKLOAD_FAILED,
            ),
            "FAILED",
            "bold red",
            "RUN_EXECUTION_ERROR",
        ),
        (
            _run_with("TERMINATED", "TIMEDOUT", state_message=WORKLOAD_FAILED),
            "TIMEDOUT",
            "red",
            "Workload failed, see run ...",
        ),
        (
            _run_with("INTERNAL_ERROR", termination_code="CLUSTER_ERROR"),
            "INTERNAL_ERROR",
            "bold red",
            "CLUSTER_ERROR",
        ),
        (
            _run_with("QUEUED", queue_reason=QUEUED),
            "QUEUED",
            "yellow",
            "Queued due to reaching ma...",
        ),
        (
            _run_with("PENDING", state_message="Waiting for cluster"),
            "PENDING",
            "yellow",
            "Waiting for cluster",
        ),
        (
            _run_with("BLOCKED", state_message=BRACKETED),
            "BLOCKED",
            "yellow",
            "[Errno 61] Connection ref...",
        ),
    ],
)
def test_run_state_cell_shows_the_reason_dimmed_after_the_state(
    row, state, style, reason
):
    made = RunsPane().cells(row)[0]

    assert made.plain == f"{state} {reason}"
    assert _parts(made) == [(state, style), (f" {reason}", "dim")]
    assert (made.style, made.no_wrap) == ("", True)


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
    cluster = dataclasses.replace(ALPHA, state="PENDING", state_message=reason)
    run = _run_with("QUEUED", queue_reason=reason)

    assert ClustersPane().cells(cluster)[1].plain == f"PENDING {shown}"
    assert RunsPane().cells(run)[0].plain == f"QUEUED {shown}"
    assert len(shown) <= 28
    # Only the cell is cut; the row keeps the whole reason.
    assert (cluster.reason, run.reason) == (reason, reason)


def _lines_after(detail: list[str], label: str) -> list[str]:
    """The why and terminated lines of a panel, which follow the label line."""
    start = next(i for i, line in enumerate(detail) if line.startswith(label)) + 1
    told = [line for line in detail if line.startswith(("why:", "terminated:"))]
    assert detail[start : start + len(told)] == told
    return told


@pytest.mark.asyncio
async def test_cluster_panel_says_why_and_a_normal_end_is_not_a_problem():
    failed = dataclasses.replace(
        _cluster("c-failed", "failed", "TERMINATED"),
        termination_type="CLOUD_FAILURE",
        termination_code="DRIVER_UNREACHABLE",
        state_message=f"Driver is down:\n\n  {BRACKETED}",
    )
    error = dataclasses.replace(
        _cluster("c-error", "error", "ERROR"), state_message=BRACKETED
    )
    pending = dataclasses.replace(
        _cluster("c-pending", "pending", "PENDING"), state_message=FINDING
    )
    idle = dataclasses.replace(
        _cluster("c-idle", "idle", "TERMINATED"),
        termination_type="SUCCESS",
        termination_code="INACTIVITY",
        state_message="Inactive cluster terminated (inactive for 120 minutes).",
    )
    stopping = dataclasses.replace(
        _cluster("c-stopping", "stopping", "TERMINATING"),
        termination_type="SUCCESS",
        termination_code="USER_REQUEST",
    )
    rows = [
        (failed, [f"why: DRIVER_UNREACHABLE - Driver is down: {BRACKETED}"]),
        (error, [f"why: {BRACKETED}"]),
        (pending, [f"why: {FINDING}"]),
        (idle, ["terminated: INACTIVITY"]),
        (stopping, ["terminated: USER_REQUEST"]),
        (_cluster("c-off", "off", "TERMINATED"), []),
        (dataclasses.replace(ALPHA, state_message="Started"), []),
        # Only an ended cluster is told by its termination code.
        (dataclasses.replace(BETA, termination_code="INACTIVITY"), []),
    ]
    pane = ClustersPane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows([row for row, _ in rows])
        await _settle(pilot)
        table = _table(pane)
        assert _row(pane, "c-failed")[1] == "TERMINATED DRIVER_UNREACHABLE"
        assert _row(pane, "c-pending")[1] == "PENDING Finding instances for new..."
        assert _row(pane, "c-idle")[1] == "TERMINATED"
        assert "TERMINATED DRIVER_UNREACHABLE" in _shown(table)
        assert "ERROR [Errno 61] Connection ref..." in _shown(table)

        for row, told in rows:
            table.move_cursor(row=table.get_row_index(row.cluster_id))
            await _settle(pilot)
            detail = _detail(pane)
            assert detail[0] == row.name
            assert _lines_after(detail, "state:") == told


@pytest.mark.asyncio
async def test_cluster_idle_cell_and_panel_line_take_the_colour_of_the_idle_level():
    now_ms = int(time.time() * 1000)
    forgotten = dataclasses.replace(
        _cluster("c-forgotten", "forgotten"), last_activity_ms=now_ms - 45 * MINUTE_MS
    )
    timed = dataclasses.replace(
        _cluster("c-timed", "timed"),
        last_activity_ms=now_ms - 12 * MINUTE_MS,
        autotermination_minutes=60,
    )
    ended = dataclasses.replace(
        _cluster("c-ended", "ended", "TERMINATED"),
        last_activity_ms=now_ms - 45 * MINUTE_MS,
    )
    unknown = _cluster("c-unknown", "unknown")
    # Each with its cell, the style of cell and idle line, and both panel lines.
    rows = [
        (forgotten, "45m / off", "bold red", "idle: 45m", "auto-stop: off"),
        (timed, "12m / 60m", "", "idle: 12m", "auto-stop: 60m"),
        (unknown, "- / off", "yellow", "idle: -", "auto-stop: off"),
        (ended, "-", "", "idle: -", "auto-stop: off"),
    ]
    pane = ClustersPane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows([row for row, *_ in rows])
        await _settle(pilot)
        table = _table(pane)
        panel = pane.query_one(f"#{pane.detail_content_id}", Static)

        for row, shown, style, idle, auto_stop in rows:
            made = table.get_cell(row.cluster_id, "Idle")
            assert (made.plain, made.style) == (shown, style)
            assert f" {shown} " in _shown(table)

            table.move_cursor(row=table.get_row_index(row.cluster_id))
            await _settle(pilot)
            idle_line, auto_stop_line = panel.visual.split("\n")[-2:]
            assert idle_line.plain.startswith(idle)
            styles = [str(span.style) for span in idle_line.spans]
            assert styles == ([style] if style else [])
            assert (auto_stop_line.plain, auto_stop_line.spans) == (auto_stop, [])


@pytest.mark.asyncio
async def test_run_panel_says_why_a_run_failed_or_is_waiting():
    failed = _run_with(
        "TERMINATED",
        "FAILED",
        termination_code="RUN_EXECUTION_ERROR",
        termination_message=f"Task etl failed:\n  {BRACKETED}",
        state_message=WORKLOAD_FAILED,
    )
    # The status and the state of a run can carry the same message.
    repeated = _run_with(
        "INTERNAL_ERROR",
        "FAILED",
        termination_code="CLUSTER_ERROR",
        termination_message=WORKLOAD_FAILED,
        state_message=WORKLOAD_FAILED,
    )
    timed_out = _run_with("TERMINATED", "TIMEDOUT", termination_message=BRACKETED)
    queued = _run_with("QUEUED", queue_reason=QUEUED, state_message="Waiting")
    running = _run_with("RUNNING", state_message="In run", queue_reason=QUEUED)
    told_by_run = [
        (
            failed,
            [
                f"why: RUN_EXECUTION_ERROR - Task etl failed: {BRACKETED}"
                f" - {WORKLOAD_FAILED}"
            ],
        ),
        (repeated, [f"why: CLUSTER_ERROR - {WORKLOAD_FAILED}"]),
        (timed_out, [f"why: {BRACKETED}"]),
        (queued, [f"why: {QUEUED} - Waiting"]),
        (_run_with("PENDING", state_message=BRACKETED), [f"why: {BRACKETED}"]),
        (_run_with("TERMINATED", "FAILED"), []),
        (_run_with("BLOCKED"), []),
        (running, []),
        (_run_with("TERMINATED", "SUCCESS", termination_code="SUCCESS"), []),
        (_run_with("TERMINATED", "CANCELED", state_message="Run cancelled."), []),
    ]
    rows = [
        (dataclasses.replace(row, run_id=run_id), told)
        for run_id, (row, told) in enumerate(told_by_run, start=1)
    ]
    pane = RunsPane()
    async with HostApp(pane).run_test(size=(140, 40)) as pilot:
        pane.update_rows([row for row, _ in rows])
        await _settle(pilot)
        table = _table(pane)
        assert _row(pane, "1")[0] == "FAILED RUN_EXECUTION_ERROR"
        assert _row(pane, "4")[0] == "QUEUED Queued due to reaching ma..."
        assert _row(pane, "9")[0] == "SUCCESS"
        assert "FAILED RUN_EXECUTION_ERROR" in _shown(table)
        assert "PENDING [Errno 61] Connection ref..." in _shown(table)

        for row, told in rows:
            table.move_cursor(row=table.get_row_index(str(row.run_id)))
            await _settle(pilot)
            detail = _detail(pane)
            assert f"run_id: {row.run_id}" in detail
            assert _lines_after(detail, "result:") == told
