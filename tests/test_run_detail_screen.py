"""Enter on a row: the detail screen of a run, and how the app loads its detail."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from textual.screen import Screen
from textual.widgets import DataTable, Static, TabbedContent

from bricktop.app import NO_SUCH_RUN, BricktopApp
from bricktop.screens.run_detail import ON_SHOW, RunDetailScreen
from bricktop.services.databricks import RunRow
from bricktop.services.run_detail import RunDetail, TaskRow
from bricktop.widgets.clusters_pane import ClustersPane
from tests.helpers import (
    HOST,
    HOUR_MS,
    StubClient,
    cluster_row,
    eventually,
    make_app,
    now_ms,
    run_row,
    settled,
)

RUN_ID = 7


def _failed(**fields: Any) -> RunRow:
    """A run that failed some minutes ago."""
    ended = now_ms() - 600_000
    return run_row(RUN_ID, "TERMINATED", "FAILED", end_time_ms=ended, **fields)


def _task(key: str, result: str = "SUCCESS", **fields: str) -> TaskRow:
    """A notebook task that ended with result; fields set its other texts."""
    values = {"kind": "notebook", "code": "/Workspace/Shared/etl", "parameters": ""}
    return TaskRow(key, 70, "TERMINATED", result, None, None, "", **values | fields)


def _text(screen: Screen) -> str:
    """What screen shows, line by line."""
    return "\n".join(strip.text for strip in screen._compositor.render_strips())


def _task_count(screen: Screen) -> int:
    return screen.query_one("#run-detail-tasks", DataTable).row_count


async def _open(pilot, tab: str = "3") -> RunDetailScreen:  # noqa: ANN001
    """Press Enter on the row the tab of that key comes up on; its detail screen."""
    app = pilot.app
    await settled(app)
    await pilot.press(tab)
    await eventually(lambda: isinstance(app.focused, DataTable))
    await pilot.press("enter")
    await eventually(lambda: isinstance(app.screen, RunDetailScreen))
    return app.screen


async def _close(pilot) -> None:  # noqa: ANN001
    await pilot.press("escape")
    await eventually(lambda: pilot.app.screen is pilot.app.default_screen)


@pytest.mark.asyncio
async def test_enter_on_a_failed_run_shows_its_tasks_errors_parameters_and_history():
    row = _failed(run_name="[x] nightly")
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
        screen = await _open(pilot)
        await pilot.pause()
        # The header is the row's, and the rest is still to come.
        assert "[x] nightly" in _text(screen) and "FAILED" in _text(screen)
        assert screen.query_one("#run-detail-status").display
        assert _task_count(screen) == 0

        client.answering.set()
        await settled(app)
        await pilot.pause()
        assert _task_count(screen) == 2
        assert not screen.query_one("#run-detail-status").display
        shown = _text(screen)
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
async def test_enter_on_the_now_tab_opens_a_run_and_goes_to_a_cluster():
    now = now_ms()
    up = {"last_activity_ms": now}
    clusters = [
        cluster_row("c-1", "alpha", start_time_ms=now - HOUR_MS, **up),
        cluster_row("c-2", "zeta", start_time_ms=now - 2 * HOUR_MS, **up),
    ]
    app = make_app(StubClient(clusters, [_failed()]))
    async with app.run_test(size=(140, 40)) as pilot:
        # The Now tab comes up on Needs attention, which has the failed run.
        screen = await _open(pilot, tab="1")
        assert screen.run_id == RUN_ID
        await _close(pilot)

        # Running has the cluster that is up the longest first, the Clusters
        # tab has it last.
        await pilot.press("tab", "enter")
        pane = app.query_one(ClustersPane)
        await eventually(lambda: app.focused is pane.query_one(DataTable))
        assert app.query_one(TabbedContent).active == "tab-clusters"
        assert pane.selected_row() == clusters[1]


@pytest.mark.asyncio
async def test_run_that_has_ended_is_loaded_once_and_again_only_on_r():
    client = StubClient(runs=[_failed()])
    client.details[RUN_ID] = RunDetail(client.runs[0], [_task("load")], [], [])
    app = make_app(client)
    async with app.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await settled(app)
        await _close(pilot)
        # Kept from the first time, it is there at once and asks nothing.
        screen = await _open(pilot)
        await pilot.pause()
        assert _task_count(screen) == 1
        assert client.detail_requests == [RUN_ID]

        tasks = [_task(f"load-{n}") for n in range(50)]
        client.details[RUN_ID] = RunDetail(client.runs[0], tasks, [], [])
        await pilot.press("r")
        await settled(app)
        await pilot.pause()
        assert client.detail_requests == [RUN_ID] * 2
        assert _task_count(screen) == 50
        # More tasks than the body has lines: the table is as tall as its
        # header and all of them, and the body scrolls to the last.
        assert screen.query_one("#run-detail-tasks").size.height == 51
        # What r brought is what is kept now.
        await _close(pilot)
        assert _task_count(await _open(pilot)) == 50
        assert client.detail_requests == [RUN_ID] * 2


@pytest.mark.asyncio
async def test_active_run_is_loaded_with_every_refresh_while_its_screen_is_open():
    run = run_row(RUN_ID, start_time_ms=now_ms() - HOUR_MS)
    client = StubClient(runs=[run])
    client.details[RUN_ID] = RunDetail(run, [_task("load")], [], [])
    app = make_app(client)
    async with app.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await settled(app)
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
        await _open(pilot)
        await settled(app)
        assert client.detail_requests == [RUN_ID] * 4


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "said"),
    [(RuntimeError("no [/] route"), "no [/] route"), (None, NO_SUCH_RUN)],
)
async def test_load_that_brings_no_detail_says_why_in_the_screen_only(error, said):
    # Without a detail for the run, the client answers None.
    client = StubClient(runs=[_failed()])
    if error is not None:
        client.errors["fetch_run_detail"] = error
    app = make_app(client)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        screen = await _open(pilot)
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
    app = make_app(StubClient(runs=[_failed()]))
    async with app.run_test(size=(140, 40)) as pilot:
        await _open(pilot)
        await pilot.press("m", "2", "o")
        assert "mine" in str(app.query_one("#header-scope", Static).visual)
        assert app.query_one(TabbedContent).active == "tab-runs"
        assert opened == [f"{HOST}/#job/42/run/{RUN_ID}"]
        await _close(pilot)
