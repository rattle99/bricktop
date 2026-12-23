"""Notices in the app: whose work is told, how, and the user's own command."""

from __future__ import annotations

import contextlib
import dataclasses
import subprocess
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import DataTable

from bricktop import app as app_module
from bricktop.app import BricktopApp
from bricktop.screens.run_detail import RunDetailScreen
from bricktop.services.databricks import RunRow
from bricktop.widgets.now_pane import RunningPane
from bricktop.widgets.runs_pane import RunsPane
from tests.helpers import (
    HOUR_MS,
    MINUTE_MS,
    OTHER,
    TOKEN,
    StubClient,
    cluster_row,
    eventually,
    make_app,
    now_ms,
    run_row,
    sample_clusters,
    settled,
    table_text,
    toasts,
)


@pytest.fixture
def bells(monkeypatch) -> list[None]:
    """One entry per ring of the terminal bell, which a headless app leaves out."""
    rung: list[None] = []
    monkeypatch.setattr(BricktopApp, "bell", lambda _app: rung.append(None))
    return rung


class FakeRun:
    """Stands in for subprocess.run where the app module calls it, nowhere else.

    Each call is kept. outcome is the exit code of the command, or the
    exception that running it raises.
    """

    def __init__(self, monkeypatch) -> None:
        self.outcome: int | Exception = 0
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        names = {**vars(subprocess), "run": self}
        monkeypatch.setattr(app_module, "subprocess", SimpleNamespace(**names))

    def __call__(self, argv: list[str], **options: Any) -> subprocess.CompletedProcess:
        self.calls.append((argv, options))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return subprocess.CompletedProcess(argv, self.outcome)


@pytest.fixture
def commands(monkeypatch) -> FakeRun:
    return FakeRun(monkeypatch)


def _failed(run: RunRow) -> RunRow:
    return dataclasses.replace(run, lifecycle_state="TERMINATED", result_state="FAILED")


@contextlib.asynccontextmanager
async def _second_refresh(
    app: BricktopApp, client: StubClient, **changed: Any
) -> AsyncIterator[Pilot]:
    """The app after its first refresh and a second that finds client changed."""
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        vars(client).update(changed)
        await pilot.press("r")
        await settled(app)
        await pilot.pause()
        yield pilot


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("run", "scope", "listed", "told"),
    [
        # Mine, and a long run: once it ends only the tracker's lookup has it.
        (run_row(1), "mine", False, 1),
        # Of another user, although scope everyone has it on screen.
        (run_row(1, creator=OTHER), "everyone", True, 0),
        # Tagged by its name, although scope mine keeps it off the screen.
        (run_row(1, creator=OTHER, run_name="ci-nightly"), "mine", True, 1),
    ],
)
async def test_run_that_fails_is_told_when_it_is_mine_or_tagged(
    bells, run, scope, listed, told
):
    client = StubClient([], [run])
    client.finished[run.run_id] = _failed(run)
    app = make_app(client, scope=scope, tag_prefix="ci-")
    runs = [_failed(run)] if listed else []
    async with _second_refresh(app, client, runs=runs) as pilot:
        assert len(app.query("Toast.-error")) == len(bells) == told
        # What a change of scope brings into view, or takes out of it, is no news.
        await pilot.press("m")
        await settled(app)
        await pilot.pause()
        assert len(app.query("Toast")) == len(bells) == told


@pytest.mark.asyncio
async def test_cluster_that_reaches_the_idle_alert_is_told_as_a_warning(bells):
    now = now_ms()
    busy = cluster_row(
        start_time_ms=now - 5 * HOUR_MS, last_activity_ms=now - MINUTE_MS
    )
    idle = dataclasses.replace(busy, last_activity_ms=now - HOUR_MS)
    client = StubClient([busy], [])
    app = make_app(client)
    async with _second_refresh(app, client, clusters=[idle]):
        assert len(app.query("Toast.-warning")) == len(bells) == 1


@pytest.mark.asyncio
async def test_notify_command_gets_the_message_as_its_last_argument_and_no_shell(
    monkeypatch, commands
):
    monkeypatch.setenv("DATABRICKS_TOKEN", TOKEN)
    # Plain text to the command and to the toast alike.
    name = '$(reboot); "x" [/]'
    run = run_row(1, run_name=name)
    client = StubClient([], [run])
    app = make_app(client, notify_command="notify-send -a 'brick top'")
    async with _second_refresh(app, client, runs=[_failed(run)]):
        assert any(name in toast for toast in toasts(app))

    ((argv, options),) = commands.calls
    assert argv[:-1] == ["notify-send", "-a", "brick top"]
    assert argv[-1].startswith("Run failed: ") and name in argv[-1]
    assert not options.get("shell")
    env = options["env"]
    assert env and not any(key.startswith("DATABRICKS_") for key in env)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "outcome", "started"),
    [
        ("notify-send", FileNotFoundError(2, "No such file or directory"), 2),
        ("notify-send", subprocess.TimeoutExpired("notify-send", 10), 2),
        ("notify-send", 3, 2),
        # An unclosed quote: said when the app starts, and nothing is run.
        ("notify-send 'bricktop", 0, 0),
    ],
)
async def test_notify_command_that_fails_is_said_once_and_the_app_goes_on(
    bells, commands, command, outcome, started
):
    commands.outcome = outcome
    runs = [run_row(1), run_row(2)]
    client = StubClient([], runs)
    app = make_app(client, notify_command=command)
    async with _second_refresh(app, client, runs=[_failed(r) for r in runs]):
        # Two notices of one fetch: a command each, and one bell for both.
        assert len(commands.calls) == started and len(bells) == 1
        assert sum("notify_command" in toast for toast in toasts(app)) == 1
        assert app.return_code is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("listed", "finished", "told"),
    [
        # The scan of the window has it as it ended.
        (True, False, "SUCCESS"),
        # On neither list, and no tracker knows it: looked up by id.
        (False, True, "SUCCESS"),
        (False, False, "no longer in the workspace"),
    ],
)
async def test_watched_run_of_anyone_is_told_once_when_it_ends(
    bells, listed, finished, told
):
    run = run_row(1, creator=OTHER, start_time_ms=now_ms() - 12 * MINUTE_MS)
    ended = dataclasses.replace(
        run, lifecycle_state="TERMINATED", result_state="SUCCESS", end_time_ms=now_ms()
    )
    client = StubClient([], [run])
    app = make_app(client, scope="everyone")
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        await pilot.press("3", "w")
        table = app.query_one(RunsPane).query_one(DataTable)
        assert "* nightly-etl" in table_text(table)
        assert len(toasts(app)) == 1
        if not listed:
            # Scope mine leaves the run out, so its tracker never sees it.
            await pilot.press("m")
            await settled(app)
        client.runs = [ended] if listed else []
        if finished:
            client.finished[1] = ended
        await pilot.press("r")
        await settled(app)
        await pilot.pause()
        news = [toast for toast in toasts(app) if "Run ended: " in toast]
        assert len(news) == len(bells) == 1 and told in news[0]
        assert client.lookups == ([] if listed else [1])
        assert "* " not in table_text(table)


@pytest.mark.asyncio
async def test_watched_run_that_cannot_be_read_is_given_up_on_the_third_lookup():
    client = StubClient([], [run_row(1, creator=OTHER)])
    app = make_app(client, scope="everyone")
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        await pilot.press("3", "w")
        # Scope mine leaves the run out, so its tracker never looks it up.
        await pilot.press("m")
        await settled(app)
        client.runs = []
        client.errors["fetch_run"] = RuntimeError("permission denied")
        for _ in range(4):
            await pilot.press("r")
            await settled(app)
        await pilot.pause()
        dropped = [toast for toast in toasts(app) if "Watch dropped: " in toast]
        assert len(dropped) == 1 and "permission denied" in dropped[0]
        assert client.lookups == [1, 1, 1]
        assert not app.query_one(RunsPane).watched


@pytest.mark.asyncio
async def test_w_watches_runs_only_and_in_the_detail_screen_too():
    client = StubClient(sample_clusters(), [run_row(1)])
    app = make_app(client)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        running = app.query_one(RunningPane)
        # The run first, then the cluster.
        await pilot.press("down", "w")
        await pilot.pause()
        assert "Only runs can be watched" in toasts(app)[-1]

        await pilot.press("up", "enter")
        await eventually(lambda: isinstance(app.screen, RunDetailScreen))
        header = app.screen.query_one("#run-detail-header")
        table = running.query_one(DataTable)
        for watching in (True, False):
            await pilot.press("w")
            await pilot.pause()
            assert ("watching" in str(header.render())) is watching
            assert ("* nightly-etl" in table_text(table)) is watching
