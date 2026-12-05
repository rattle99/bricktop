"""Tests for the runs fetch: the merge, and the two queries on each transport."""

from __future__ import annotations

import inspect
import json
import logging
import subprocess
import time
from collections.abc import Callable, Iterable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from databricks.sdk.service.jobs import BaseRun

from bricktop.services import databricks as databricks_mod
from bricktop.services.cli import CliDatabricksClient
from bricktop.services.databricks import DatabricksClient, RunRow, to_run_row
from bricktop.services.protocol import Client
from bricktop.services.runs import MAX_RUNS_SCANNED, merge_runs
from tests import test_app, test_markup

ME = "me@example.com"
OTHER = "other@example.com"
HOUR_MS = 60 * 60 * 1000
DAY_MS = 24 * HOUR_MS

Run = dict[str, Any]


def _run(
    run_id: int, start_ms: int | None, state: str = "TERMINATED", creator: str = ME
) -> Run:
    """A run as the Jobs API lists it, cut down to the fields the fetch reads."""
    run: Run = {
        "run_id": run_id,
        "state": {"life_cycle_state": state},
        "creator_user_name": creator,
    }
    if start_ms is not None:
        run["start_time"] = start_ms
    return run


def _row(run_id: int, start_ms: int | None, state: str = "TERMINATED") -> RunRow:
    return to_run_row(BaseRun.from_dict(_run(run_id, start_ms, state)))


def _states(rows: list[RunRow]) -> list[tuple[int, str]]:
    return [(r.run_id, r.lifecycle_state) for r in rows]


def test_merge_runs_keeps_one_row_per_run_and_the_active_copy_wins():
    window = [_row(7, 5_000, "PENDING"), _row(8, 4_000), _row(8, 4_000)]
    active = [_row(7, 5_000, "RUNNING"), _row(9, 3_000, "QUEUED")]

    merged = merge_runs(window, active)

    assert _states(merged) == [(7, "RUNNING"), (8, "TERMINATED"), (9, "QUEUED")]
    assert merged[0] is active[0]


def test_merge_runs_orders_by_newest_start_then_highest_run_id():
    rows = [_row(1, 5_000), _row(2, 9_000), _row(3, 5_000), _row(4, 7_000)]

    merged = merge_runs(rows[:2], rows[2:])

    assert [r.run_id for r in merged] == [2, 4, 3, 1]


def test_merge_runs_puts_runs_without_a_start_time_last():
    window = [_row(8, None), _row(1, 5_000)]
    active = [_row(9, None, "QUEUED"), _row(2, 1_000, "RUNNING")]

    merged = merge_runs(window, active)

    assert [r.run_id for r in merged] == [1, 2, 9, 8]
    assert [r.start_time_ms for r in merged] == [5_000, 1_000, None, None]


class _FakeJobs:
    """Stand-in for WorkspaceClient.jobs: one listing per query, calls recorded."""

    def __init__(self, active: Iterable[Run], window: Iterable[Run]) -> None:
        self._active = active
        self._window = window
        self.calls: list[dict[str, Any]] = []

    def list_runs(self, **kwargs: Any) -> Iterator[BaseRun]:
        self.calls.append(kwargs)
        listing = self._active if kwargs.get("active_only") else self._window
        return (BaseRun.from_dict(run) for run in listing)


def _sdk_client(monkeypatch, jobs: _FakeJobs) -> DatabricksClient:
    """A DatabricksClient over a fake workspace, so no request can leave it."""
    workspace = SimpleNamespace(
        config=SimpleNamespace(host="https://dbc.example"),
        current_user=SimpleNamespace(me=lambda: SimpleNamespace(user_name=ME)),
        jobs=jobs,
    )
    monkeypatch.setattr(databricks_mod, "Config", lambda **kwargs: kwargs)
    monkeypatch.setattr(databricks_mod, "WorkspaceClient", lambda config: workspace)
    return DatabricksClient()


def _cli_client(
    monkeypatch, active: list[Run], window: list[Run]
) -> tuple[CliDatabricksClient, list[list[str]]]:
    """A CLI client whose subprocess prints one listing per query, and its argvs."""
    commands: list[list[str]] = []

    def run(cmd: list[str], **_kwargs: Any) -> SimpleNamespace:
        commands.append(cmd)
        if cmd[1:3] == ["current-user", "me"]:
            answer: Any = {"userName": ME}
        else:
            answer = {"runs": active if "--active-only" in cmd else window}
        return SimpleNamespace(stdout=json.dumps(answer), stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    return CliDatabricksClient(cli_path="databricks"), commands


@pytest.fixture(params=["sdk", "cli"])
def fetch(request, monkeypatch) -> Callable[..., list[RunRow]]:
    """fetch_my_runs on one transport, given what each of its queries lists."""

    def _fetch(*, active: list[Run], window: list[Run]) -> list[RunRow]:
        client: Client
        if request.param == "sdk":
            client = _sdk_client(monkeypatch, _FakeJobs(active, window))
        else:
            client, _ = _cli_client(monkeypatch, active, window)
        return client.fetch_my_runs()

    return _fetch


def test_recent_and_active_runs_each_appear_once(fetch):
    now = int(time.time() * 1000)
    finished = {**_run(1, now - 4 * HOUR_MS), "end_time": now - 3 * HOUR_MS}
    long_running = _run(2, now - 30 * HOUR_MS, "RUNNING")
    theirs = _run(4, now - 2 * HOUR_MS, "RUNNING", creator=OTHER)

    rows = fetch(
        active=[_run(3, now - HOUR_MS, "RUNNING"), theirs, long_running],
        window=[_run(3, now - HOUR_MS, "PENDING"), theirs, finished],
    )

    assert _states(rows) == [(3, "RUNNING"), (1, "TERMINATED"), (2, "RUNNING")]


@pytest.mark.parametrize(
    ("listed", "lines"), [(MAX_RUNS_SCANNED - 1, 0), (MAX_RUNS_SCANNED, 2)]
)
def test_scan_that_reaches_the_cap_says_so_once_per_query(fetch, caplog, listed, lines):
    listing = [_run(n, 1_000, creator=OTHER) for n in range(1, listed + 1)]

    with caplog.at_level(logging.DEBUG, logger="bricktop.services"):
        assert fetch(active=listing, window=listing) == []

    cut_off = [r for r in caplog.records if "cut off" in r.getMessage()]
    assert [r.levelno for r in cut_off] == [logging.DEBUG] * lines


def test_sdk_asks_for_active_runs_and_for_the_last_24_hours(monkeypatch):
    jobs = _FakeJobs(active=[], window=[])
    client = _sdk_client(monkeypatch, jobs)

    before = int(time.time() * 1000)
    assert client.fetch_my_runs() == []
    after = int(time.time() * 1000)

    active_call, window_call = jobs.calls
    assert active_call == {"active_only": True, "limit": 25, "expand_tasks": False}
    since = window_call.pop("start_time_from")
    assert window_call == {"limit": 25, "expand_tasks": False}
    assert before - DAY_MS <= since <= after - DAY_MS


def _full_listing(first_id: int) -> Iterator[Run]:
    """MAX_RUNS_SCANNED runs, mine at both ends. Reading one more fails the test."""
    last = MAX_RUNS_SCANNED - 1
    for n in range(MAX_RUNS_SCANNED):
        creator = ME if n in (0, last) else OTHER
        yield _run(first_id + n, 1_000_000 - n, creator=creator)
    raise AssertionError("the scan read past MAX_RUNS_SCANNED")


def test_sdk_reads_no_further_than_the_cap_on_either_query(monkeypatch):
    jobs = _FakeJobs(active=_full_listing(1000), window=_full_listing(5000))

    rows = _sdk_client(monkeypatch, jobs).fetch_my_runs()

    assert sorted(r.run_id for r in rows) == [1000, 1499, 5000, 5499]


def test_cli_asks_for_active_runs_and_for_the_last_24_hours(monkeypatch):
    client, commands = _cli_client(monkeypatch, active=[], window=[])

    before = int(time.time() * 1000)
    assert client.fetch_my_runs() == []
    after = int(time.time() * 1000)

    me_cmd, active_cmd, window_cmd = commands
    assert me_cmd == ["databricks", "current-user", "me", "--output", "json"]
    assert active_cmd == [
        "databricks",
        "jobs",
        "list-runs",
        "--active-only",
        "--limit",
        "500",
        "--output",
        "json",
    ]
    since = int(window_cmd[4])
    assert window_cmd == [
        "databricks",
        "jobs",
        "list-runs",
        "--start-time-from",
        str(since),
        "--limit",
        "500",
        "--output",
        "json",
    ]
    assert before - DAY_MS <= since <= after - DAY_MS


def test_cli_answer_longer_than_the_cap_is_cut_to_it(monkeypatch):
    def listing(first_id: int) -> list[Run]:
        theirs = [
            _run(first_id + n, 9_000, creator=OTHER)
            for n in range(MAX_RUNS_SCANNED - 1)
        ]
        kept = _run(first_id + MAX_RUNS_SCANNED - 1, 8_000)
        past_the_cap = _run(first_id + MAX_RUNS_SCANNED, 7_000)
        return [*theirs, kept, past_the_cap]

    client, _ = _cli_client(monkeypatch, active=listing(1000), window=listing(5000))

    assert sorted(r.run_id for r in client.fetch_my_runs()) == [1499, 5499]


@pytest.mark.parametrize(
    "owner",
    [
        Client,
        DatabricksClient,
        CliDatabricksClient,
        test_app.StubClient,
        test_app.StateChangeStubClient,
        test_markup.StubClient,
    ],
)
def test_fetch_my_runs_takes_no_arguments(owner):
    assert list(inspect.signature(owner.fetch_my_runs).parameters) == ["self"]
