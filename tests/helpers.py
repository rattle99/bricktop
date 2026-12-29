"""Test doubles the test modules share: rows, a client, the app, the CLI, the SDK."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from textual.app import App
from textual.content import Content
from textual.pilot import Pilot
from textual.widgets import DataTable, RichLog

from bricktop import config as cfg
from bricktop.app import BricktopApp
from bricktop.screens.run_detail import RunDetailScreen
from bricktop.services import sdk as sdk_mod
from bricktop.services.databricks import (
    ClusterEventRow,
    ClusterRow,
    RunRow,
    WarehouseRow,
)
from bricktop.services.run_detail import RunDetail
from bricktop.services.runs import RunsResult
from bricktop.services.sdk import DatabricksClient
from bricktop.widgets.table_pane import TablePane

ME = "me@example.com"
OTHER = "other@example.com"
HOST = "https://dbc.example"
TOKEN = "token-from-env"
# What a name in the workspace could carry to clear the user's terminal.
CLEAR = "\x1b[2J"
SECOND_MS = 1000
MINUTE_MS = 60 * SECOND_MS
HOUR_MS = 60 * MINUTE_MS
DAY_MS = 24 * HOUR_MS
# 2023-11-14T22:13:20Z, where the clock_stands_still fixture holds the clock.
FIXED_MS = 1_700_000_000_000


def now_ms() -> int:
    return int(time.time() * 1000)


def cluster_row(
    cluster_id: str = "0512-abc",
    name: str = "eng-shared",
    state: str = "RUNNING",
    **fields: Any,
) -> ClusterRow:
    """A cluster row with plain values; fields set the others."""
    values: dict[str, Any] = {
        "workers": 2,
        "min_workers": None,
        "max_workers": None,
        "dbr": "14.3.x-scala2.12",
        "node_type": "i3.xlarge",
        "creator": ME,
        "start_time_ms": None,
        "last_restarted_ms": None,
        "last_activity_ms": None,
        "source": "UI",
        "raw": None,
        **fields,
    }
    return ClusterRow(cluster_id=cluster_id, name=name, state=state, **values)


def warehouse_row(
    warehouse_id: str = "3f1c9a7be2d40586",
    name: str = "reporting",
    state: str = "RUNNING",
    **fields: Any,
) -> WarehouseRow:
    """A Small warehouse of one to two clusters, auto-stop 10m; fields set others."""
    values: dict[str, Any] = {
        "size": "Small",
        "clusters": 1,
        "min_clusters": 1,
        "max_clusters": 2,
        "auto_stop_minutes": 10,
        "creator": ME,
        "warehouse_type": "PRO",
        "serverless": True,
        "raw": None,
        **fields,
    }
    return WarehouseRow(warehouse_id=warehouse_id, name=name, state=state, **values)


def run_row(
    run_id: int = 884213,
    lifecycle_state: str = "RUNNING",
    result_state: str = "",
    **fields: Any,
) -> RunRow:
    """A run row with plain values; fields set the others."""
    values: dict[str, Any] = {
        "job_id": 42,
        "run_name": "nightly-etl",
        "start_time_ms": None,
        "end_time_ms": None,
        "setup_ms": 0,
        "execution_ms": 0,
        "cleanup_ms": 0,
        "cluster_id": "0512-abc",
        "trigger": "PERIODIC",
        "run_page_url": f"{HOST}/#job/42/run/{run_id}",
        "creator": ME,
        "raw": None,
        "run_type": "JOB_RUN",
        **fields,
    }
    return RunRow(
        run_id=run_id,
        lifecycle_state=lifecycle_state,
        result_state=result_state,
        **values,
    )


def failed_run(run_id: int = 884213, **fields: Any) -> RunRow:
    """A run that has just failed; fields set the others, its end among them."""
    values = {"end_time_ms": now_ms(), **fields}
    return run_row(run_id, "TERMINATED", "FAILED", **values)


def ended_run(run: RunRow, result: str, **fields: Any) -> RunRow:
    """run as it has just ended with result; fields set others, its end among them."""
    values = {"end_time_ms": now_ms(), **fields}
    return dataclasses.replace(
        run, lifecycle_state="TERMINATED", result_state=result, **values
    )


def idle_cluster(
    idle_ms: int | None,
    cluster_id: str = "0512-abc",
    *,
    now: int | None = None,
    **fields: Any,
) -> ClusterRow:
    """analytics-adhoc, up for five hours with auto-stop off and idle for idle_ms.

    None leaves the idle time unknown. Both count back from now, the clock by
    default; fields set the others, the name and auto-stop among them.
    """
    now = now_ms() if now is None else now
    values: dict[str, Any] = {
        "name": "analytics-adhoc",
        "start_time_ms": now - 5 * HOUR_MS,
        "last_activity_ms": None if idle_ms is None else now - idle_ms,
        **fields,
    }
    return cluster_row(cluster_id, **values)


def sample_clusters() -> list[ClusterRow]:
    """A running cluster with eight workers, and a terminated one."""
    now = now_ms()
    running = cluster_row(
        workers=8,
        min_workers=2,
        max_workers=16,
        start_time_ms=now - 4 * HOUR_MS,
        last_activity_ms=now - MINUTE_MS,
    )
    return [running, cluster_row("0512-def", "ml-train", "TERMINATED", workers=0)]


def sample_runs() -> list[RunRow]:
    """One run, started half an hour ago and still running."""
    return [run_row(start_time_ms=now_ms() - 34 * MINUTE_MS)]


class StubClient:
    """Stands in for a client: it lists the rows it holds, at once.

    A fetch waits while answering is cleared, raises what errors holds under
    its name, and is recorded in calls. The scan of the window lists every
    run, records the window it was given, and then waits while scanning is
    cleared. The list of the active runs is marked as cut off when truncated
    is set. fetch_run answers from finished, or raises what errors holds under
    its name, fetch_run_detail from details, noting the id in
    detail_requests, and fetch_job_runs from job_runs, by job id. Every
    cluster has the events in events.
    """

    def __init__(
        self,
        clusters: list[ClusterRow] | None = None,
        runs: list[RunRow] | None = None,
        host: str = HOST,
        me: str = ME,
        warehouses: list[WarehouseRow] | None = None,
    ) -> None:
        self.host = host
        self.user = me
        self.clusters = sample_clusters() if clusters is None else clusters
        self.runs = sample_runs() if runs is None else runs
        self.warehouses = [] if warehouses is None else warehouses
        self.truncated = False
        self.events: list[ClusterEventRow] = []
        self.finished: dict[int, RunRow] = {}
        self.details: dict[int, RunDetail] = {}
        self.job_runs: dict[int, list[RunRow]] = {}
        self.errors: dict[str, Exception] = {}
        self.calls: list[str] = []
        self.windows: list[int] = []
        self.lookups: list[int] = []
        self.detail_requests: list[int] = []
        self.event_requests: list[str] = []
        self.answering = threading.Event()
        self.answering.set()
        self.scanning = threading.Event()
        self.scanning.set()

    def _answer(self, name: str) -> None:
        # Bounded, so a fetch nobody lets through cannot hang the test run.
        self.answering.wait(10)
        self.calls.append(name)
        if name in self.errors:
            raise self.errors[name]

    def me(self) -> str:
        self._answer("me")
        return self.user

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        self._answer("fetch_all_purpose_clusters")
        return list(self.clusters)

    def fetch_warehouses(self) -> list[WarehouseRow]:
        self._answer("fetch_warehouses")
        return list(self.warehouses)

    def fetch_active_runs(self) -> RunsResult:
        self._answer("fetch_active_runs")
        return RunsResult([r for r in self.runs if r.is_active], self.truncated)

    def fetch_recent_runs(self, window_ms: int) -> RunsResult:
        self._answer("fetch_recent_runs")
        self.windows.append(window_ms)
        self.scanning.wait(10)
        return RunsResult(list(self.runs))

    def fetch_run(self, run_id: int) -> RunRow | None:
        self.lookups.append(run_id)
        if "fetch_run" in self.errors:
            raise self.errors["fetch_run"]
        return self.finished.get(run_id)

    def fetch_run_detail(self, run_id: int) -> RunDetail | None:
        self.detail_requests.append(run_id)
        self._answer("fetch_run_detail")
        return self.details.get(run_id)

    def fetch_job_runs(self, job_id: int, limit: int) -> list[RunRow]:
        self._answer("fetch_job_runs")
        return self.job_runs.get(job_id, [])[:limit]

    def fetch_cluster_events(
        self, cluster_id: str, limit: int = 20
    ) -> list[ClusterEventRow]:
        self.event_requests.append(cluster_id)
        return [dataclasses.replace(e, cluster_id=cluster_id) for e in self.events]


def make_app(
    client: Any = None,
    *,
    host: str = HOST,
    config_path: Path | None = None,
    clock: Callable[[], float] = time.monotonic,
    sign_in: str = "",
    demo: bool = False,
    **ui: Any,
) -> BricktopApp:
    """The app over client, or over what client builds when it is a factory.

    The refresh interval is a minute, which keeps the refresh tick out of a test.
    clock is what the app ages all it holds by: the scan of the run window, the
    events of the clusters and the usual durations of the jobs.
    """
    client = StubClient() if client is None else client
    factory = client if callable(client) else (lambda **_: client)
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host=host, token=TOKEN),
        ui=cfg.UiCfg(**{"refresh_seconds": 60, **ui}),
    )
    return BricktopApp(
        config=config,
        client_factory=factory,
        config_path=config_path,
        clock=clock,
        sign_in=sign_in,
        demo=demo,
    )


class FakeClock:
    """A clock that stands still until a test moves now on."""

    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


async def eventually(condition: Callable[[], object], timeout: float = 5.0) -> None:
    """Let the app run until condition holds; fail if it never does."""
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out waiting for the app"
        await asyncio.sleep(0.01)


async def settled(app: App) -> None:
    """Wait until every worker of app has finished, so its result is applied.

    A thread worker hands its result over with call_from_thread, which waits
    for the main thread to apply it.
    """
    await eventually(lambda: not app.workers)


async def refresh(pilot: Pilot) -> None:
    """Press r, then wait until each fetch it started has been applied."""
    await pilot.press("r")
    await settled(pilot.app)


async def open_detail(pilot: Pilot, *keys: str) -> RunDetailScreen:
    """Press keys, then Enter on the row of the table they leave the focus on.

    Returns the detail screen of that run. Without keys, the Runs tab comes up
    on its first row.
    """
    app = pilot.app
    await settled(app)
    await pilot.press(*(keys or ("3",)))
    await eventually(lambda: isinstance(app.focused, DataTable))
    await pilot.press("enter")
    await eventually(lambda: isinstance(app.screen, RunDetailScreen))
    return app.screen


def screen_text(app: App) -> str:
    """What the screen on top of app shows, line by line."""
    return "\n".join(strip.text for strip in app.screen._compositor.render_strips())


def feed_lines(app: App, pane: str = "#activity") -> list[str]:
    """The lines of the activity feed in pane, without their "HH:MM:SS " stamp."""
    log = app.query_one(f"{pane} #activity-log", RichLog)
    return [line.text[9:] for line in log.lines]


def toasts(app: App) -> list[str]:
    return [str(toast.render()) for toast in app.query("Toast")]


def table_text(table: DataTable) -> str:
    """The lines of table as the screen shows them."""
    return "\n".join(table.render_line(y).text for y in range(table.size.height))


def panel(pane: TablePane, row: Any) -> list[Content]:
    """The lines the detail panel of pane shows for row."""
    return Content.from_markup(pane.render_detail(row)).split("\n")


class FakeCli:
    """Stands in for the databricks CLI that subprocess.run would start.

    It prints answer(argv) as JSON. An exception as the answer makes it exit 1
    with the exception on stderr. Each argv and environment is recorded.
    """

    def __init__(self, monkeypatch, answer: Callable[[list[str]], Any]) -> None:
        self.answer = answer
        self.commands: list[list[str]] = []
        self.envs: list[dict[str, str]] = []
        monkeypatch.setattr(subprocess, "run", self._run)

    def _run(self, cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        self.commands.append(cmd)
        self.envs.append(kwargs["env"])
        output = self.answer(cmd)
        if isinstance(output, Exception):
            return SimpleNamespace(stdout="", stderr=str(output), returncode=1)
        return SimpleNamespace(stdout=json.dumps(output), stderr="", returncode=0)


def sdk_client(monkeypatch, **workspace: Any) -> DatabricksClient:
    """A DatabricksClient over a stand-in workspace that has only the given parts.

    Nothing can leave it: asking for a part it lacks fails the test.
    """
    workspace.setdefault("config", SimpleNamespace(host=HOST, workspace_id=None))
    monkeypatch.setattr(sdk_mod, "Config", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        sdk_mod, "WorkspaceClient", lambda config: SimpleNamespace(**workspace)
    )
    return DatabricksClient()
