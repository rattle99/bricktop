"""Tests for the runs fetch: the merge, the tracker and each transport's queries."""

from __future__ import annotations

import dataclasses
import inspect
import json
import logging
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from databricks.sdk.service.jobs import BaseRun
from databricks.sdk.service.jobs import Run as SdkRun

from bricktop.services import databricks as databricks_mod
from bricktop.services.cli import CliDatabricksClient
from bricktop.services.databricks import DatabricksClient, RunRow, to_run_row
from bricktop.services.protocol import Client
from bricktop.services.runs import (
    MAX_RUN_LOOKUPS,
    MAX_RUNS_SCANNED,
    RUN_WINDOW_MS,
    RunTracker,
    merge_runs,
)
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


# The tracker tests pass their own clock. LONG_AGO is before any window they use.
NOW = 1_700_000_000_000
LONG_AGO = NOW - 3 * DAY_MS


def _ended(run_id: int, end_ms: int | None) -> RunRow:
    """The row a lookup returns for a run from LONG_AGO that has failed."""
    run = _run(run_id, LONG_AGO)
    run["state"]["result_state"] = "FAILED"
    if end_ms is not None:
        run["end_time"] = end_ms
    return to_run_row(BaseRun.from_dict(run))


class _Lookup:
    """Stand-in for fetch_one: one answer per run id, calls recorded.

    An answer that is an exception is raised. settle swallows whatever a
    lookup raises, so a test counts the calls instead of failing in here.
    """

    def __init__(
        self, answers: dict[int, RunRow | Exception | None] | None = None
    ) -> None:
        self.answers = answers or {}
        self.calls: list[int] = []

    def __call__(self, run_id: int) -> RunRow | None:
        self.calls.append(run_id)
        answer = self.answers[run_id]
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_tracker_looks_up_a_run_that_left_the_lists_once_and_keeps_its_row():
    tracker = RunTracker()
    recent = _row(1, NOW - HOUR_MS)
    finished = _ended(7, NOW + 5_000)
    lookup = _Lookup({7: finished})

    first = tracker.settle([_row(7, LONG_AGO, "RUNNING"), recent], lookup, NOW)

    assert _states(first) == [(1, "TERMINATED"), (7, "RUNNING")]
    assert lookup.calls == []

    second = tracker.settle([recent], lookup, NOW + 10_000)

    assert lookup.calls == [7]
    assert second == [recent, finished]
    assert second[1].result_state == "FAILED"

    for later in (20_000, HOUR_MS, DAY_MS):
        assert tracker.settle([recent], lookup, NOW + later) == [recent, finished]
    assert lookup.calls == [7]


@pytest.mark.parametrize(
    ("end_ms", "kept_from"),
    [(NOW + 5_000, NOW + 5_000), (None, NOW + 10_000)],
    ids=["end time", "no end time"],
)
def test_tracker_drops_a_kept_row_one_window_after_its_end(end_ms, kept_from):
    tracker = RunTracker()
    finished = _ended(7, end_ms)
    lookup = _Lookup({7: finished})
    tracker.settle([_row(7, LONG_AGO, "RUNNING")], lookup, NOW)
    assert tracker.settle([], lookup, NOW + 10_000) == [finished]

    last = kept_from + RUN_WINDOW_MS

    assert tracker.settle([], lookup, last) == [finished]
    assert tracker.settle([], lookup, last + 1) == []
    assert lookup.calls == [7]


def test_tracker_reports_a_run_that_ended_more_than_a_window_ago_once():
    tracker = RunTracker()
    finished = _ended(7, NOW + HOUR_MS)
    lookup = _Lookup({7: finished})
    tracker.settle([_row(7, LONG_AGO, "RUNNING")], lookup, NOW)

    # The next refresh comes days later, as after a suspended machine wakes up.
    later = NOW + 3 * DAY_MS

    assert tracker.settle([], lookup, later) == [finished]
    assert tracker.settle([], lookup, later + 10_000) == []
    assert lookup.calls == [7]


def test_tracker_returns_a_run_the_cap_cut_off_as_active_and_asks_again():
    tracker = RunTracker()
    listed = _row(7, LONG_AGO, "RUNNING")
    lookup = _Lookup({7: _row(7, LONG_AGO, "TERMINATING")})
    tracker.settle([listed], lookup, NOW)

    for n in (1, 2):
        rows = tracker.settle([], lookup, NOW + n * 10_000)

        assert _states(rows) == [(7, "TERMINATING")]
        assert rows[0].is_active
        assert lookup.calls == [7] * n

    assert _states(tracker.settle([listed], lookup, NOW + 30_000)) == [(7, "RUNNING")]
    assert lookup.calls == [7, 7]


def test_tracker_returns_the_other_rows_when_a_lookup_raises_and_retries_it(caplog):
    tracker = RunTracker()
    recent = _row(1, NOW - HOUR_MS)
    lookup = _Lookup({7: TimeoutError("no answer"), 8: _ended(8, NOW + 5_000)})
    active = [_row(7, LONG_AGO, "RUNNING"), _row(8, LONG_AGO, "RUNNING")]
    tracker.settle([recent, *active], lookup, NOW)

    with caplog.at_level(logging.DEBUG, logger="bricktop.services"):
        rows = tracker.settle([recent], lookup, NOW + 10_000)

    assert _states(rows) == [(1, "TERMINATED"), (8, "TERMINATED")]
    assert sorted(lookup.calls) == [7, 8]
    assert [r.levelno for r in caplog.records] == [logging.DEBUG]
    assert "run 7" in caplog.text and "no answer" in caplog.text

    lookup.answers[7] = _ended(7, NOW + 15_000)
    rows = tracker.settle([recent], lookup, NOW + 20_000)

    assert _states(rows) == [(1, "TERMINATED"), (8, "TERMINATED"), (7, "TERMINATED")]
    assert sorted(lookup.calls) == [7, 7, 8]


def test_tracker_forgets_a_run_whose_lookup_finds_nothing():
    tracker = RunTracker()
    lookup = _Lookup({7: None})
    tracker.settle([_row(7, LONG_AGO, "RUNNING")], lookup, NOW)

    assert tracker.settle([], lookup, NOW + 10_000) == []
    assert tracker.settle([], lookup, NOW + 20_000) == []
    assert lookup.calls == [7]


@pytest.mark.parametrize(
    ("state", "lookups"), [("TERMINATED", [7]), ("RUNNING", [7, 7])]
)
def test_tracker_takes_a_run_listed_again_from_rows_and_stops_keeping_it(
    state, lookups
):
    tracker = RunTracker()
    finished = _ended(7, NOW + 5_000)
    lookup = _Lookup({7: finished})
    tracker.settle([_row(7, LONG_AGO, "RUNNING")], lookup, NOW)
    assert tracker.settle([], lookup, NOW + 10_000) == [finished]

    listed = _row(7, LONG_AGO, state)
    rows = tracker.settle([listed], lookup, NOW + 20_000)

    assert [r is listed for r in rows] == [True]

    # Were the old row still kept, it would be back now that the run is gone.
    lookup.answers[7] = None
    assert tracker.settle([], lookup, NOW + 30_000) == []
    assert lookup.calls == lookups


def test_tracker_does_not_look_up_a_run_that_is_listed_as_finished():
    tracker = RunTracker()
    lookup = _Lookup()
    tracker.settle([_row(5, NOW - HOUR_MS, "RUNNING")], lookup, NOW)

    rows = tracker.settle([_row(5, NOW - HOUR_MS)], lookup, NOW + 10_000)

    assert _states(rows) == [(5, "TERMINATED")]
    # Later it leaves the window, and nothing is left to ask about.
    assert tracker.settle([], lookup, NOW + 2 * DAY_MS) == []
    assert lookup.calls == []


def test_tracker_makes_twenty_lookups_per_call_and_the_rest_on_the_next():
    assert MAX_RUN_LOOKUPS == 20
    tracker = RunTracker()
    ids = list(range(100, 125))
    lookup = _Lookup({n: _ended(n, NOW + 5_000) for n in ids})
    tracker.settle([_row(n, LONG_AGO, "RUNNING") for n in ids], lookup, NOW)

    first = tracker.settle([], lookup, NOW + 10_000)

    assert len(lookup.calls) == 20
    assert sorted(r.run_id for r in first) == sorted(lookup.calls)

    second = tracker.settle([], lookup, NOW + 20_000)

    assert sorted(lookup.calls) == ids
    assert sorted(r.run_id for r in second) == ids
    assert len(tracker.settle([], lookup, NOW + 30_000)) == 25
    assert len(lookup.calls) == 25


@pytest.mark.parametrize(
    "answer",
    [lambda n: _row(n, LONG_AGO, "RUNNING"), lambda n: TimeoutError("no answer")],
    ids=["still active", "lookup fails"],
)
def test_tracker_asks_first_for_the_runs_that_had_to_wait(answer):
    tracker = RunTracker()
    ids = set(range(100, 125))
    lookup = _Lookup({n: answer(n) for n in ids})
    tracker.settle([_row(n, LONG_AGO, "RUNNING") for n in ids], lookup, NOW)

    tracker.settle([], lookup, NOW + 10_000)
    waited = ids - set(lookup.calls)
    tracker.settle([], lookup, NOW + 20_000)

    assert len(waited) == 5
    assert set(lookup.calls[20:25]) == waited
    assert len(lookup.calls) == 40


def test_tracker_slow_lookup_does_not_hold_up_an_overlapping_call():
    tracker = RunTracker()
    finished = _ended(7, NOW + 5_000)
    tracker.settle([_row(7, LONG_AGO, "RUNNING")], _Lookup(), NOW)
    started, release = threading.Event(), threading.Event()
    results: dict[str, list[RunRow]] = {}

    def slow(run_id: int) -> RunRow:
        started.set()
        release.wait(timeout=5)
        return finished

    def settle(name: str, lookup: Callable[[int], RunRow | None]) -> None:
        results[name] = tracker.settle([], lookup, NOW + 10_000)

    quick = _Lookup({7: finished})
    old = threading.Thread(target=settle, args=("old", slow))
    new = threading.Thread(target=settle, args=("new", quick))
    old.start()
    assert started.wait(timeout=5)
    new.start()
    new.join(timeout=5)
    new_was_held_up = new.is_alive()
    release.set()
    old.join(timeout=5)
    new.join(timeout=5)

    assert not new_was_held_up
    assert results == {"old": [finished], "new": [finished]}
    assert tracker.settle([], quick, NOW + 20_000) == [finished]
    assert quick.calls == [7]


class _FakeJobs:
    """Stand-in for WorkspaceClient.jobs: one listing per query, calls recorded."""

    def __init__(
        self,
        active: Iterable[Run],
        window: Iterable[Run],
        single: dict[int, Run] | None = None,
    ) -> None:
        self._active = active
        self._window = window
        self._single = single or {}
        self.calls: list[dict[str, Any]] = []
        self.lookups: list[int] = []

    def list_runs(self, **kwargs: Any) -> Iterator[BaseRun]:
        self.calls.append(kwargs)
        listing = self._active if kwargs.get("active_only") else self._window
        return (BaseRun.from_dict(run) for run in listing)

    def get_run(self, run_id: int) -> SdkRun:
        self.lookups.append(run_id)
        return SdkRun.from_dict(self._single[run_id])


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
    monkeypatch,
    active: list[Run],
    window: list[Run],
    single: dict[int, Run | None] | None = None,
) -> tuple[CliDatabricksClient, list[list[str]]]:
    """A CLI client whose subprocess prints one listing per query, and its argvs.

    single is what get-run prints for each run id.
    """
    commands: list[list[str]] = []

    def run(cmd: list[str], **_kwargs: Any) -> SimpleNamespace:
        commands.append(cmd)
        if cmd[1:3] == ["current-user", "me"]:
            answer: Any = {"userName": ME}
        elif cmd[1:3] == ["jobs", "get-run"]:
            answer = (single or {})[int(cmd[3])]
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


def _long_run(now: int) -> tuple[Run, Run]:
    """A run started before the window: as listed while active, and as it ended."""
    running = {
        **_run(7, now - 3 * DAY_MS, "RUNNING"),
        "job_id": 42,
        "run_name": "backfill",
        "cluster_instance": {"cluster_id": "0512-abc"},
        "trigger": "ONE_TIME",
        "run_page_url": "https://dbc.example/#job/42/run/7",
    }
    ended = {
        **running,
        "state": {"life_cycle_state": "TERMINATED", "result_state": "FAILED"},
        "end_time": now,
        "setup_duration": 12_000,
        "execution_duration": 3 * DAY_MS - 12_500,
        "cleanup_duration": 500,
    }
    return running, ended


def _bare(row: RunRow) -> RunRow:
    # raw is a Run after a lookup on the SDK and a BaseRun everywhere else.
    return dataclasses.replace(row, raw=None)


def test_sdk_looks_up_a_long_run_that_finished_with_get_run(monkeypatch):
    running, ended = _long_run(int(time.time() * 1000))
    active = [running]
    jobs = _FakeJobs(active, window=[], single={7: ended})
    client = _sdk_client(monkeypatch, jobs)

    assert _states(client.fetch_my_runs()) == [(7, "RUNNING")]
    assert jobs.lookups == []
    active.clear()
    rows = client.fetch_my_runs()

    assert jobs.lookups == [7]
    assert [_bare(r) for r in rows] == [_bare(to_run_row(BaseRun.from_dict(ended)))]
    assert [(r.lifecycle_state, r.result_state) for r in rows] == [
        ("TERMINATED", "FAILED")
    ]
    assert client.fetch_my_runs() == rows
    assert jobs.lookups == [7]


def test_cli_looks_up_a_long_run_that_finished_with_get_run(monkeypatch):
    running, ended = _long_run(int(time.time() * 1000))
    active = [running]
    client, commands = _cli_client(monkeypatch, active, window=[], single={7: ended})

    assert _states(client.fetch_my_runs()) == [(7, "RUNNING")]
    assert len(commands) == 3
    active.clear()
    rows = client.fetch_my_runs()

    assert commands[5:] == [["databricks", "jobs", "get-run", "7", "--output", "json"]]
    assert [_bare(r) for r in rows] == [_bare(to_run_row(BaseRun.from_dict(ended)))]
    assert [(r.lifecycle_state, r.result_state) for r in rows] == [
        ("TERMINATED", "FAILED")
    ]
    assert client.fetch_my_runs() == rows
    assert [cmd[1:3] for cmd in commands[6:]] == [["jobs", "list-runs"]] * 2


def test_cli_forgets_a_run_that_get_run_prints_nothing_for(monkeypatch):
    running, _ = _long_run(int(time.time() * 1000))
    active = [running]
    client, commands = _cli_client(monkeypatch, active, window=[], single={7: None})

    assert _states(client.fetch_my_runs()) == [(7, "RUNNING")]
    active.clear()

    assert client.fetch_my_runs() == []
    assert client.fetch_my_runs() == []
    assert [cmd[1:3] for cmd in commands].count(["jobs", "get-run"]) == 1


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
