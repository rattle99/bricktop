"""Enter on a row: the detail screen of a run, and how the app loads its detail."""

from __future__ import annotations

import dataclasses

import pytest
from textual.screen import Screen
from textual.widgets import DataTable, Static, TabbedContent, Tabs

from bricktop.app import NO_SUCH_RUN, BricktopApp
from bricktop.screens.help import HelpScreen
from bricktop.screens.run_detail import ON_SHOW, RunDetailScreen
from bricktop.services.run_detail import RunDetail, TaskRow
from bricktop.widgets.compute_pane import ComputePane
from bricktop.widgets.runs_pane import RunsPane
from tests.helpers import (
    HOST,
    HOUR_MS,
    StubClient,
    cluster_row,
    eventually,
    failed_run,
    make_app,
    now_ms,
    open_detail,
    refresh,
    run_row,
    screen_text,
    settled,
    warehouse_row,
)

RUN_ID = 7


def _task(key: str, result: str = "SUCCESS", **fields: str) -> TaskRow:
    """A notebook task that ended with result; fields set its other texts."""
    values = {"kind": "notebook", "code": "/Workspace/Shared/etl", "parameters": ""}
    return TaskRow(key, 70, "TERMINATED", result, None, None, "", **values | fields)


def _task_count(screen: Screen) -> int:
    return screen.query_one("#run-detail-tasks", DataTable).row_count


async def _close(pilot) -> None:  # noqa: ANN001
    await pilot.press("escape")
    await eventually(lambda: pilot.app.screen is pilot.app.default_screen)


@pytest.mark.asyncio
async def test_enter_on_a_failed_run_shows_its_tasks_errors_parameters_and_history():
    row = failed_run(RUN_ID, run_name="[x] nightly")
    error = "ValueError: list[0] [/]"
    trace = 'Traceback (most recent call last):\n  File "/etl[1].py", line 4\nBoom: [/]'
    newer = run_row(9, "TERMINATED", "SUCCESS", start_time_ms=now_ms() - HOUR_MS)
    client = StubClient(runs=[row])
    client.details[RUN_ID] = RunDetail(
        # The row is older than the detail, which knows why the run failed.
        run=dataclasses.replace(row, state_message="[/why] bad input"),
        tasks=[
            _task("extract", parameters="day=[mon]"),
            _task("[x] load", "FAILED", error=error, trace=trace),
        ],
        parameters=[("day", "list[0] [/]")],
        history=[newer, row, run_row(5, "TERMINATED", "SUCCESS")],
    )
    app = make_app(client)
    async with app.run_test(size=(140, 40)) as pilot:
        await settled(app)
        client.answering.clear()
        screen = await open_detail(pilot)
        await pilot.pause()
        # The header is the row's, and the rest is still to come.
        assert "[x] nightly" in screen_text(app) and "FAILED" in screen_text(app)
        assert screen.query_one("#run-detail-status").display
        assert _task_count(screen) == 0

        client.answering.set()
        await settled(app)
        await pilot.pause()
        assert _task_count(screen) == 2
        assert not screen.query_one("#run-detail-status").display
        shown = screen_text(app)
        # Square brackets show as they are, wherever they come from.
        for literal in (
            "[x] nightly",
            "[/why] bad input",
            "day=[mon]",
            "[x] load",
            error,
            *trace.splitlines(),
            "day = list[0] [/]",
        ):
            assert literal in shown, literal
        history = str(screen.query_one("#run-detail-history", Static).visual)
        marked = [line.startswith(ON_SHOW) for line in history.splitlines()[1:]]
        assert marked == [False, True, False]


@pytest.mark.asyncio
async def test_enter_on_the_now_tab_opens_a_run_and_goes_to_compute():
    now = now_ms()
    up = {"last_activity_ms": now}
    clusters = [
        cluster_row("c-1", "alpha", start_time_ms=now - HOUR_MS, **up),
        cluster_row("c-2", "zeta", start_time_ms=now - 2 * HOUR_MS, **up),
    ]
    warehouse = warehouse_row(name="beta")
    client = StubClient(clusters, [failed_run(RUN_ID)], warehouses=[warehouse])
    app = make_app(client)
    async with app.run_test(size=(140, 40)) as pilot:
        # The Now tab comes up on Needs attention, which has the failed run.
        screen = await open_detail(pilot, "1")
        assert screen.run_id == RUN_ID
        await _close(pilot)

        # Running has the cluster that is up the longest first and the
        # warehouse last, the Compute tab has them last and second.
        pane = app.query_one(ComputePane)
        for key, row in (("ctrl+home", clusters[1]), ("ctrl+end", warehouse)):
            await pilot.press("1")
            await eventually(lambda: isinstance(app.focused, DataTable))
            await pilot.press("tab", key, "enter")
            await eventually(lambda: app.focused is pane.query_one(DataTable))
            assert app.query_one(TabbedContent).active == "tab-compute"
            assert pane.selected_row() == row


@pytest.mark.asyncio
@pytest.mark.parametrize("tab", ["1", "3"])
async def test_enter_from_the_tab_bar_opens_the_run_selected_on_the_tab(tab):
    app = make_app(StubClient(runs=[failed_run(RUN_ID)]))
    async with app.run_test(size=(140, 40)) as pilot:
        await settled(app)
        # Off the tables, Enter is the app's and not a table's selection.
        await pilot.press(tab, "shift+tab")
        assert isinstance(app.focused, Tabs)
        await pilot.press("enter")
        await eventually(lambda: isinstance(app.screen, RunDetailScreen))
        assert app.screen.run_id == RUN_ID


@pytest.mark.asyncio
async def test_run_that_has_ended_is_loaded_once_and_again_only_on_r():
    client = StubClient(runs=[failed_run(RUN_ID)])
    client.details[RUN_ID] = RunDetail(client.runs[0], [_task("load")], [], [])
    app = make_app(client)
    async with app.run_test(size=(140, 40)) as pilot:
        await open_detail(pilot)
        await settled(app)
        await _close(pilot)
        # Kept from the first time, it is there at once and asks nothing.
        screen = await open_detail(pilot)
        await pilot.pause()
        assert _task_count(screen) == 1
        assert client.detail_requests == [RUN_ID]

        # The run has more tasks than the detail could hold.
        tasks = [_task(f"load-{n}") for n in range(50)]
        client.details[RUN_ID] = RunDetail(
            client.runs[0], tasks, [], [], tasks_cut=True
        )
        await refresh(pilot)
        await pilot.pause()
        assert client.detail_requests == [RUN_ID] * 2
        assert _task_count(screen) == 50
        note = screen.query_one("#run-detail-tasks-note", Static)
        assert note.display and "50" in str(note.visual)
        # More tasks than the body has lines: the table is as tall as its
        # header and all of them, and the body scrolls to the last.
        assert screen.query_one("#run-detail-tasks").size.height == 51
        # What r brought is what is kept now.
        await _close(pilot)
        assert _task_count(await open_detail(pilot)) == 50
        assert client.detail_requests == [RUN_ID] * 2


@pytest.mark.asyncio
async def test_active_run_is_loaded_with_every_refresh_while_its_screen_is_open():
    run = run_row(RUN_ID, start_time_ms=now_ms() - HOUR_MS)
    client = StubClient(runs=[run])
    client.details[RUN_ID] = RunDetail(run, [_task("load")], [], [])
    usual = run_row(6, "TERMINATED", "SUCCESS", start_time_ms=0, end_time_ms=HOUR_MS)
    client.job_runs[run.job_id] = [usual] * 5
    app = make_app(client)
    async with app.run_test(size=(140, 40)) as pilot:
        screen = await open_detail(pilot)
        await settled(app)
        # The detail loaded for the row says what is usual, as the row did.
        assert _task_count(screen) == 1
        header = screen.query_one("#run-detail-header", Static)
        assert "usually 1h00m" in str(header.visual)
        client.runs = [run, run_row(8)]
        app._tick()
        await settled(app)
        assert client.detail_requests == [RUN_ID] * 2
        # The tables underneath took the same refresh.
        assert app.query_one("#runs-table", DataTable).row_count == 2
        assert app.last_error == ""

        # A detail that comes after its screen was closed is dropped.
        client.answering.clear()
        app._tick()
        await _close(pilot)
        client.answering.set()
        await settled(app)
        assert app.is_running and app.return_code is None
        # Never kept, the run is loaded anew when it is opened again.
        await open_detail(pilot)
        await settled(app)
        assert client.detail_requests == [RUN_ID] * 4


@pytest.mark.asyncio
async def test_detail_reaches_its_screen_under_another_which_keeps_the_keys():
    run = run_row(RUN_ID, start_time_ms=now_ms() - HOUR_MS)
    client = StubClient(runs=[run])
    client.details[RUN_ID] = RunDetail(run, [_task("load")], [], [])
    app = make_app(client)
    async with app.run_test(size=(140, 40)) as pilot:
        await settled(app)
        client.answering.clear()
        screen = await open_detail(pilot)
        # As the command palette would be.
        await app.push_screen(HelpScreen())
        client.answering.set()
        await settled(app)
        assert _task_count(screen) == 1
        assert not screen.query_one("#run-detail-status").display
        # The run on show underneath is not the one a key acts on.
        await pilot.press("w")
        await pilot.pause()
        assert not app.query_one(RunsPane).watched


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "said", "late"),
    [
        (RuntimeError("no [/] route"), "no [/] route", False),
        (None, NO_SUCH_RUN, False),
        # An error without text still says why, not "loading" for good.
        (TimeoutError(), "TimeoutError", False),
        # Held back, the load fails only once the screen is up.
        (RuntimeError("no [/] route"), "no [/] route", True),
    ],
)
async def test_load_that_brings_no_detail_says_why_in_the_screen_only(
    error, said, late
):
    # Without a detail for the run, the client answers None.
    client = StubClient(runs=[failed_run(RUN_ID)])
    if error is not None:
        client.errors["fetch_run_detail"] = error
    app = make_app(client)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        if late:
            client.answering.clear()
        screen = await open_detail(pilot)
        await eventually(lambda: screen.is_mounted)
        client.answering.set()
        await settled(app)
        await pilot.pause()
        status = screen.query_one("#run-detail-status", Static)
        assert status.display and status.has_class("failed")
        assert said in str(status.visual)
        assert app.last_error == ""
        assert not [*app.query("Toast"), *screen.query("Toast")]


@pytest.mark.asyncio
async def test_keys_in_the_screen_are_its_own_and_those_of_the_app_do_nothing(
    monkeypatch,
):
    opened: list[str] = []
    monkeypatch.setattr(BricktopApp, "open_url", lambda _app, url: opened.append(url))
    app = make_app(StubClient(runs=[failed_run(RUN_ID)]))
    async with app.run_test(size=(140, 40)) as pilot:
        await open_detail(pilot)
        await pilot.press("m", "2", "o")
        assert "mine" in str(app.query_one("#header-scope", Static).visual)
        assert app.query_one(TabbedContent).active == "tab-runs"
        assert opened == [f"{HOST}/#job/42/run/{RUN_ID}"]
        await _close(pilot)
