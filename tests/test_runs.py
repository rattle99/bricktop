"""Tests for the runs fetch: the merge, the tracker and each transport's queries."""

from __future__ import annotations

import dataclasses
import logging
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from typing import Any

import pytest
from databricks.sdk.errors import InvalidParameterValue, NotFound, PermissionDenied
from databricks.sdk.service.jobs import BaseRun
from databricks.sdk.service.jobs import Run as SdkRun

from bricktop.services.cli import CliDatabricksClient
from bricktop.services.databricks import RunRow, to_run_row
from bricktop.services.protocol import Client
from bricktop.services.runs import (
    DEFAULT_RUN_WINDOW_MS,
    MAX_RUN_LOOKUPS,
    MAX_RUNS_SCANNED,
    RunsResult,
    RunTracker,
    combine_runs,
    merge_runs,
)
from tests.helpers import DAY_MS, FIXED_MS, HOUR_MS, ME, OTHER, FakeCli, sdk_client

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


def test_merge_runs_orders_by_newest_start_then_highest_run_id_then_no_start():
    window = [_row(1, 5_000), _row(2, 9_000), _row(8, None)]
    active = [_row(3, 5_000), _row(4, 7_000), _row(9, None, "QUEUED")]

    merged = merge_runs(window, active)

    assert [r.run_id for r in merged] == [2, 4, 3, 1, 9, 8]


# The tracker tests pass their own clock. LONG_AGO is before any window they use.
LONG_AGO = FIXED_MS - 10 * DAY_MS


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


@pytest.mark.parametrize(
    "window_ms", [HOUR_MS, DEFAULT_RUN_WINDOW_MS], ids=["an hour", "default"]
)
@pytest.mark.parametrize(
    ("end_ms", "kept_from"),
    [(FIXED_MS + 5_000, FIXED_MS + 5_000), (None, FIXED_MS + 10_000)],
    ids=["end time", "no end time"],
)
def test_tracker_looks_up_a_run_that_left_the_lists_once_and_keeps_it_a_window(
    end_ms, kept_from, window_ms
):
    tracker = RunTracker(window_ms)
    recent = _row(1, FIXED_MS - HOUR_MS)
    finished = _ended(7, end_ms)
    lookup = _Lookup({7: finished})

    first = tracker.settle([_row(7, LONG_AGO, "RUNNING"), recent], lookup, FIXED_MS)

    assert _states(first) == [(1, "TERMINATED"), (7, "RUNNING")]
    assert lookup.calls == []

    # Kept until one window after its end, or after the lookup without one.
    last = kept_from + window_ms
    for now in (FIXED_MS + 10_000, FIXED_MS + 20_000, last):
        assert tracker.settle([recent], lookup, now) == [recent, finished]
    assert tracker.settle([recent], lookup, last + 1) == [recent]
    assert lookup.calls == [7]


def test_tracker_reports_a_run_that_ended_more_than_a_window_ago_once():
    tracker = RunTracker(DEFAULT_RUN_WINDOW_MS)
    finished = _ended(7, FIXED_MS + HOUR_MS)
    lookup = _Lookup({7: finished})
    tracker.settle([_row(7, LONG_AGO, "RUNNING")], lookup, FIXED_MS)

    # The next refresh comes days later, as after a suspended machine wakes up.
    later = FIXED_MS + 2 * DEFAULT_RUN_WINDOW_MS

    assert tracker.settle([], lookup, later) == [finished]
    assert tracker.settle([], lookup, later + 10_000) == []
    assert lookup.calls == [7]


def test_tracker_returns_a_run_the_cap_cut_off_as_active_and_asks_again():
    tracker = RunTracker(DEFAULT_RUN_WINDOW_MS)
    listed = _row(7, LONG_AGO, "RUNNING")
    lookup = _Lookup({7: _row(7, LONG_AGO, "TERMINATING")})
    tracker.settle([listed], lookup, FIXED_MS)

    for n in (1, 2):
        rows = tracker.settle([], lookup, FIXED_MS + n * 10_000)

        assert _states(rows) == [(7, "TERMINATING")]
        assert rows[0].is_active
        assert lookup.calls == [7] * n

    assert _states(tracker.settle([listed], lookup, FIXED_MS + 30_000)) == [
        (7, "RUNNING")
    ]
    assert lookup.calls == [7, 7]


def test_tracker_returns_the_other_rows_when_a_lookup_raises_and_retries_it(caplog):
    tracker = RunTracker(DEFAULT_RUN_WINDOW_MS)
    recent = _row(1, FIXED_MS - HOUR_MS)
    lookup = _Lookup({7: TimeoutError("no answer"), 8: _ended(8, FIXED_MS + 5_000)})
    active = [_row(7, LONG_AGO, "RUNNING"), _row(8, LONG_AGO, "RUNNING")]
    tracker.settle([recent, *active], lookup, FIXED_MS)

    with caplog.at_level(logging.DEBUG, logger="bricktop.services"):
        rows = tracker.settle([recent], lookup, FIXED_MS + 10_000)

    assert _states(rows) == [(1, "TERMINATED"), (8, "TERMINATED")]
    assert sorted(lookup.calls) == [7, 8]
    assert [r.levelno for r in caplog.records] == [logging.DEBUG]
    assert "run 7" in caplog.text and "no answer" in caplog.text

    lookup.answers[7] = _ended(7, FIXED_MS + 15_000)
    rows = tracker.settle([recent], lookup, FIXED_MS + 20_000)

    assert _states(rows) == [(1, "TERMINATED"), (8, "TERMINATED"), (7, "TERMINATED")]
    assert sorted(lookup.calls) == [7, 7, 8]


@pytest.mark.parametrize(
    ("answer", "lookups"),
    [(None, 1), (TimeoutError("no answer"), 3)],
    ids=["found nothing", "three failures in a row"],
)
def test_tracker_forgets_a_run_it_cannot_find(answer, lookups):
    tracker = RunTracker(DEFAULT_RUN_WINDOW_MS)
    lookup = _Lookup({7: answer})
    tracker.settle([_row(7, LONG_AGO, "RUNNING")], lookup, FIXED_MS)

    for n in range(1, 6):
        assert tracker.settle([], lookup, FIXED_MS + n * 10_000) == []

    assert lookup.calls == [7] * lookups


@pytest.mark.parametrize(
    ("state", "lookups"), [("TERMINATED", [7]), ("RUNNING", [7, 7])]
)
def test_tracker_takes_a_run_listed_again_from_rows_and_stops_keeping_it(
    state, lookups
):
    tracker = RunTracker(DEFAULT_RUN_WINDOW_MS)
    finished = _ended(7, FIXED_MS + 5_000)
    lookup = _Lookup({7: finished})
    tracker.settle([_row(7, LONG_AGO, "RUNNING")], lookup, FIXED_MS)
    assert tracker.settle([], lookup, FIXED_MS + 10_000) == [finished]

    listed = _row(7, LONG_AGO, state)
    rows = tracker.settle([listed], lookup, FIXED_MS + 20_000)

    assert [r is listed for r in rows] == [True]

    # Were the old row still kept, it would be back now that the run is gone.
    lookup.answers[7] = None
    assert tracker.settle([], lookup, FIXED_MS + 30_000) == []
    assert lookup.calls == lookups


def test_tracker_does_not_look_up_a_run_that_is_listed_as_finished():
    tracker = RunTracker(DEFAULT_RUN_WINDOW_MS)
    lookup = _Lookup()
    tracker.settle([_row(5, FIXED_MS - HOUR_MS, "RUNNING")], lookup, FIXED_MS)

    rows = tracker.settle([_row(5, FIXED_MS - HOUR_MS)], lookup, FIXED_MS + 10_000)

    assert _states(rows) == [(5, "TERMINATED")]
    # Later it leaves the window, and nothing is left to ask about.
    assert tracker.settle([], lookup, FIXED_MS + 2 * DEFAULT_RUN_WINDOW_MS) == []
    assert lookup.calls == []


def test_tracker_makes_twenty_lookups_per_call_and_the_rest_on_the_next():
    assert MAX_RUN_LOOKUPS == 20
    tracker = RunTracker(DEFAULT_RUN_WINDOW_MS)
    ids = list(range(100, 125))
    lookup = _Lookup({n: _ended(n, FIXED_MS + 5_000) for n in ids})
    tracker.settle([_row(n, LONG_AGO, "RUNNING") for n in ids], lookup, FIXED_MS)

    first = tracker.settle([], lookup, FIXED_MS + 10_000)

    assert len(lookup.calls) == 20
    assert sorted(r.run_id for r in first) == sorted(lookup.calls)

    second = tracker.settle([], lookup, FIXED_MS + 20_000)

    assert sorted(lookup.calls) == ids
    assert sorted(r.run_id for r in second) == ids
    assert len(tracker.settle([], lookup, FIXED_MS + 30_000)) == 25
    assert len(lookup.calls) == 25


@pytest.mark.parametrize(
    "answer",
    [lambda n: _row(n, LONG_AGO, "RUNNING"), lambda n: TimeoutError("no answer")],
    ids=["still active", "lookup fails"],
)
def test_tracker_asks_first_for_the_runs_that_had_to_wait(answer):
    tracker = RunTracker(DEFAULT_RUN_WINDOW_MS)
    ids = set(range(100, 125))
    lookup = _Lookup({n: answer(n) for n in ids})
    tracker.settle([_row(n, LONG_AGO, "RUNNING") for n in ids], lookup, FIXED_MS)

    tracker.settle([], lookup, FIXED_MS + 10_000)
    waited = ids - set(lookup.calls)
    tracker.settle([], lookup, FIXED_MS + 20_000)

    assert len(waited) == 5
    assert set(lookup.calls[20:25]) == waited
    assert len(lookup.calls) == 40


def test_tracker_slow_lookup_does_not_hold_up_an_overlapping_call():
    tracker = RunTracker(DEFAULT_RUN_WINDOW_MS)
    finished = _ended(7, FIXED_MS + 5_000)
    tracker.settle([_row(7, LONG_AGO, "RUNNING")], _Lookup(), FIXED_MS)
    started, release = threading.Event(), threading.Event()
    results: dict[str, list[RunRow]] = {}

    def slow(run_id: int) -> RunRow:
        started.set()
        release.wait(timeout=5)
        return finished

    def settle(name: str, lookup: Callable[[int], RunRow | None]) -> None:
        results[name] = tracker.settle([], lookup, FIXED_MS + 10_000)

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
    assert tracker.settle([], quick, FIXED_MS + 20_000) == [finished]
    assert quick.calls == [7]


@pytest.mark.parametrize(
    ("state", "cut_off", "kept"),
    [
        ("RUNNING", False, False),
        ("RUNNING", True, True),
        ("BLOCKED", False, True),
        ("WAITING_FOR_RETRY", False, True),
    ],
    ids=["whole list", "cut off", "blocked", "waiting for retry"],
)
def test_scan_row_the_active_list_should_have_but_lacks_is_looked_up_once(
    state, cut_off, kept
):
    tracker = RunTracker(DEFAULT_RUN_WINDOW_MS)
    held, older = _row(7, FIXED_MS - HOUR_MS, state), _row(1, FIXED_MS - 2 * HOUR_MS)
    finished = dataclasses.replace(held, lifecycle_state="TERMINATED")
    scan = RunsResult([held, older])
    lookup = _Lookup({7: finished})
    tracker.settle(scan.rows, lookup, FIXED_MS)

    # The scan is held while the run ends. A list that was cut off may only
    # have missed it, and a run in another active state is never on the
    # list, so the row of the scan stays as it is.
    for now in (FIXED_MS + 10_000, FIXED_MS + 20_000):
        result = combine_runs(scan, RunsResult([], cut_off))
        rows = tracker.settle(result.rows, lookup, now)

        assert rows == [held if kept else finished, older]
    assert lookup.calls == ([] if kept else [7])


class _FakeJobs:
    """Stand-in for WorkspaceClient.jobs: one listing per query, calls recorded."""

    def __init__(
        self,
        active: Iterable[Run],
        window: Iterable[Run],
        single: dict[int, Run | Exception] | None = None,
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
        answer = self._single[run_id]
        if isinstance(answer, Exception):
            raise answer
        return SdkRun.from_dict(answer)


def _cli_client(
    monkeypatch,
    active: list[Run],
    window: list[Run],
    single: dict[int, Run | None] | None = None,
) -> tuple[CliDatabricksClient, list[list[str]]]:
    """A CLI client whose subprocess prints one listing per query, and its argvs.

    single is what get-run prints for each run id.
    """

    def answer(cmd: list[str]) -> Any:
        if cmd[1:3] == ["jobs", "get-run"]:
            return (single or {})[int(cmd[3])]
        assert cmd[1:3] == ["jobs", "list-runs"]
        return {"runs": active if "--active-only" in cmd else window}

    cli = FakeCli(monkeypatch, answer)
    return CliDatabricksClient(cli_path="databricks"), cli.commands


@pytest.fixture(params=["sdk", "cli"])
def fetch(request, monkeypatch) -> Callable[..., RunsResult]:
    """Both queries of one transport combined, given what each of them lists."""

    def _fetch(*, active: list[Run], window: list[Run]) -> RunsResult:
        client: Client
        if request.param == "sdk":
            client = sdk_client(monkeypatch, jobs=_FakeJobs(active, window))
        else:
            client, _ = _cli_client(monkeypatch, active, window)
        scan = client.fetch_recent_runs(DEFAULT_RUN_WINDOW_MS)
        return combine_runs(scan, client.fetch_active_runs())

    return _fetch


def test_recent_and_active_runs_of_every_creator_each_appear_once(fetch):
    now = int(time.time() * 1000)
    finished = {**_run(1, now - 4 * HOUR_MS), "end_time": now - 3 * HOUR_MS}
    long_running = _run(2, now - 30 * HOUR_MS, "RUNNING")
    theirs = _run(4, now - 2 * HOUR_MS, "RUNNING", creator=OTHER)

    result = fetch(
        active=[_run(3, now - HOUR_MS, "RUNNING"), theirs, long_running],
        window=[_run(3, now - HOUR_MS, "PENDING"), theirs, finished],
    )

    assert _states(result.rows) == [
        (3, "RUNNING"),
        (4, "RUNNING"),
        (1, "TERMINATED"),
        (2, "RUNNING"),
    ]
    assert [r.creator for r in result.rows] == [ME, OTHER, ME, ME]
    assert not result.truncated


@pytest.mark.parametrize(
    ("active", "window"),
    [
        (MAX_RUNS_SCANNED - 1, MAX_RUNS_SCANNED - 1),
        (MAX_RUNS_SCANNED, 1),
        (1, MAX_RUNS_SCANNED),
    ],
    ids=["neither", "active", "window"],
)
def test_scan_that_reaches_the_cap_on_either_query_is_truncated_and_says_so(
    fetch, caplog, active, window
):
    listing = [_run(n, 1_000) for n in range(1, MAX_RUNS_SCANNED + 1)]
    at_cap = [active, window].count(MAX_RUNS_SCANNED)

    with caplog.at_level(logging.DEBUG, logger="bricktop.services"):
        result = fetch(active=listing[:active], window=listing[:window])

    assert len(result.rows) == max(active, window)
    assert result.truncated is (at_cap > 0)
    cut_off = [r for r in caplog.records if "cut off" in r.getMessage()]
    assert [r.levelno for r in cut_off] == [logging.DEBUG] * at_cap


def test_each_transport_asks_for_active_runs_and_for_the_given_window(monkeypatch):
    jobs = _FakeJobs(active=[], window=[])
    sdk = sdk_client(monkeypatch, jobs=jobs)
    cli, commands = _cli_client(monkeypatch, active=[], window=[])
    window_ms = 5 * HOUR_MS

    before = int(time.time() * 1000)
    for client in (sdk, cli):
        assert client.fetch_active_runs() == RunsResult([])
        assert client.fetch_recent_runs(window_ms) == RunsResult([])
    after = int(time.time() * 1000)

    active_call, window_call = jobs.calls
    since = [window_call.pop("start_time_from"), int(commands[1][4])]
    assert active_call == {"active_only": True, "limit": 25, "expand_tasks": False}
    assert window_call == {"limit": 25, "expand_tasks": False}
    assert [" ".join(cmd) for cmd in commands] == [
        "databricks jobs list-runs --active-only --limit 500 --output json",
        f"databricks jobs list-runs --start-time-from {since[1]} --limit 500"
        " --output json",
    ]
    assert all(before - window_ms <= start <= after - window_ms for start in since)


def _full_listing(first_id: int) -> Iterator[Run]:
    """MAX_RUNS_SCANNED runs. Reading one more fails the test."""
    for n in range(MAX_RUNS_SCANNED):
        yield _run(first_id + n, 1_000_000 - n)
    raise AssertionError("the scan read past MAX_RUNS_SCANNED")


def test_sdk_reads_no_further_than_the_cap_on_either_query(monkeypatch):
    jobs = _FakeJobs(active=_full_listing(1000), window=_full_listing(5000))
    client = sdk_client(monkeypatch, jobs=jobs)

    for result in (
        client.fetch_active_runs(),
        client.fetch_recent_runs(DEFAULT_RUN_WINDOW_MS),
    ):
        assert len(result.rows) == MAX_RUNS_SCANNED
        assert result.truncated


def test_cli_answer_longer_than_the_cap_is_cut_to_it(monkeypatch):
    def listing(first_id: int) -> list[Run]:
        return [_run(first_id + n, 9_000 - n) for n in range(MAX_RUNS_SCANNED + 1)]

    client, _ = _cli_client(monkeypatch, active=listing(1000), window=listing(5000))

    rows = [
        *client.fetch_active_runs().rows,
        *client.fetch_recent_runs(DEFAULT_RUN_WINDOW_MS).rows,
    ]

    past_the_cap = {1000 + MAX_RUNS_SCANNED, 5000 + MAX_RUNS_SCANNED}
    assert len(rows) == 2 * MAX_RUNS_SCANNED
    assert past_the_cap.isdisjoint(r.run_id for r in rows)


def _ended_run() -> Run:
    """A run that started before the window and has failed, as get-run has it."""
    now = int(time.time() * 1000)
    return {
        **_run(7, now - 4 * DAY_MS),
        "state": {"life_cycle_state": "TERMINATED", "result_state": "FAILED"},
        "job_id": 42,
        "run_name": "backfill",
        "cluster_instance": {"cluster_id": "0512-abc"},
        "trigger": "ONE_TIME",
        "run_page_url": "https://dbc.example/#job/42/run/7",
        "end_time": now,
        "setup_duration": 12_000,
        "execution_duration": 4 * DAY_MS - 12_500,
        "cleanup_duration": 500,
    }


def _bare(row: RunRow | None) -> RunRow:
    # raw is a Run after a lookup on the SDK and a BaseRun everywhere else.
    assert row is not None
    return dataclasses.replace(row, raw=None)


def test_fetch_run_asks_for_one_run_by_id_and_maps_it(monkeypatch):
    ended = _ended_run()
    expected = _bare(to_run_row(BaseRun.from_dict(ended)))
    jobs = _FakeJobs(active=[], window=[], single={7: ended})
    cli, commands = _cli_client(monkeypatch, [], [], single={7: ended, 8: None})

    assert _bare(sdk_client(monkeypatch, jobs=jobs).fetch_run(7)) == expected
    assert jobs.lookups == [7]
    assert _bare(cli.fetch_run(7)) == expected
    assert commands == [["databricks", "jobs", "get-run", "7", "--output", "json"]]
    # The CLI prints nothing for this one.
    assert cli.fetch_run(8) is None


@pytest.mark.parametrize(
    ("error", "missing"),
    [(NotFound, True), (InvalidParameterValue, True), (PermissionDenied, False)],
)
def test_sdk_fetch_run_returns_none_only_for_a_run_that_does_not_exist(
    monkeypatch, error, missing
):
    jobs = _FakeJobs(active=[], window=[], single={7: error("no run 7")})
    client = sdk_client(monkeypatch, jobs=jobs)

    if missing:
        assert client.fetch_run(7) is None
    else:
        with pytest.raises(error):
            client.fetch_run(7)
