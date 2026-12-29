"""Tests for the demo client: a scripted workspace that follows its clock."""

from __future__ import annotations

import dataclasses
import time

import pytest

from bricktop.scope import SCOPES, Scope
from bricktop.services.databricks import ClusterRow, RunRow
from bricktop.services.demo import ANALYST, ME, TAG_PREFIX, TAG_USER, DemoClient
from bricktop.services.durations import HISTORY_READ_RUNS, usual_seconds
from bricktop.summary import summarize
from tests.helpers import DAY_MS, HOUR_MS, FakeClock

T0 = 1_750_000_000.0
WEEK_MS = 7 * DAY_MS


def _client_at(seconds: float) -> DemoClient:
    """A client asked seconds after it was built."""
    clock = FakeClock(T0)
    client = DemoClient(clock)
    clock.now += seconds
    return client


def _named(client: DemoClient, name: str) -> ClusterRow | RunRow:
    """The cluster of that name, else the run of that name that started last."""
    for row in client.fetch_all_purpose_clusters():
        if row.name == name:
            return row
    runs = [r for r in client.fetch_recent_runs(WEEK_MS).rows if r.run_name == name]
    return max(runs, key=lambda r: r.start_time_ms or 0)


@pytest.mark.parametrize(
    ("seconds", "name", "state", "why"),
    [
        (1, "ci-integration-tests", "PENDING", False),
        (10, "ci-integration-tests", "RUNNING", False),
        (28, "ci-integration-tests", "SUCCESS", False),
        (25, "feature-backfill", "FAILED", True),
        (15, "sessions-rollup", "QUEUED", True),
        # The next round goes the same way, with runs of its own.
        (145, "feature-backfill", "FAILED", True),
        (3, "feature-eng", "TERMINATED", False),
        (10, "feature-eng", "PENDING", True),
        (40, "feature-eng", "RUNNING", False),
        (15, "ci-integration-runner", "RESIZING", False),
    ],
)
def test_script_reaches_each_state_on_time(seconds, name, state, why):
    row = _named(_client_at(seconds), name)

    if isinstance(row, ClusterRow):
        assert row.state == state
    else:
        assert (row.result_state or row.lifecycle_state) == state
    assert bool(row.reason) is why


def test_resizing_cluster_ends_with_another_worker_count():
    before, after = (
        _named(_client_at(seconds), "ci-integration-runner") for seconds in (5, 30)
    )

    assert before.state == after.state == "RUNNING"
    assert before.workers != after.workers


def test_equal_clocks_give_equal_rows_and_a_finished_run_keeps_its_result():
    clocks = FakeClock(T0), FakeClock(T0)
    first, second = (DemoClient(clock) for clock in clocks)

    def answers(client: DemoClient) -> tuple:
        clusters = client.fetch_all_purpose_clusters()
        events = [client.fetch_cluster_events(c.cluster_id) for c in clusters]
        runs = client.fetch_recent_runs(WEEK_MS)
        details = [client.fetch_run_detail(r.run_id) for r in runs.rows]
        return clusters, events, runs, details

    def active() -> set[int]:
        return {r.run_id for r in first.fetch_active_runs().rows}

    for clock in clocks:
        clock.now += 1
    was_active = active()
    for clock in clocks:
        clock.now += 5 * 60

    assert answers(first) == answers(second)
    finished = was_active - active()
    assert finished
    for run_id in finished:
        row = first.fetch_run(run_id)
        assert row is not None and row.result_state, run_id
    assert first.fetch_run(0) is None


def test_detail_of_the_failing_run_has_its_error_and_the_runs_of_its_job():
    # In the fourth round, after its run of the job has failed.
    client = _client_at(3 * 120 + 25)
    run = _named(client, "feature-backfill")

    detail = client.fetch_run_detail(run.run_id)

    assert detail is not None and detail.run == run
    assert [t.shown_state for t in detail.tasks] == ["SUCCESS", "FAILED", "SKIPPED"]
    done, failed, not_run = detail.tasks
    assert failed.is_failed and failed.error == run.state_message
    assert 8 <= len(failed.trace.splitlines()) <= 12 and failed.trace.isascii()
    assert (done.error, done.trace) == ("", "") == (not_run.error, not_run.trace)
    assert not_run.start_time_ms is None
    assert 2 <= len(detail.parameters) <= 3
    # The run itself, then those of the three rounds before, newest first.
    starts = [r.start_time_ms for r in detail.history]
    assert starts == sorted(starts, reverse=True) and len(set(starts)) == 4
    assert {r.run_name for r in detail.history} == {"feature-backfill"}
    assert detail.history[0] == run


def test_detail_of_an_active_run_has_a_running_task_between_done_and_waiting():
    client = _client_at(60)
    run = _named(client, "churn-model-train")

    detail = client.fetch_run_detail(run.run_id)

    assert run.is_active and detail is not None
    states = [t.shown_state for t in detail.tasks]
    assert states == ["SUCCESS", "SUCCESS", "RUNNING", "BLOCKED"]
    assert client.fetch_run_detail(0) is None


def test_job_runs_are_the_completed_runs_of_that_job_newest_first():
    # In the fourth round, while its run of the job is still going.
    client = _client_at(3 * 120 + 30)
    job_id = _named(client, "churn-model-train").job_id

    runs = client.fetch_job_runs(job_id, 25)

    assert {(r.job_id, r.is_active) for r in runs} == {(job_id, False)}
    # The run of the history, then those of the three rounds before.
    starts = [r.start_time_ms for r in runs]
    assert starts == sorted(starts, reverse=True) and len(set(starts)) == 4
    assert client.fetch_job_runs(job_id, 2) == runs[:2]


def test_only_the_rebuild_that_has_run_for_hours_is_long(monkeypatch):
    # Some rounds in, so that the jobs of the script have runs to go by.
    seconds = 5 * 120 + 15
    client = _client_at(seconds)
    monkeypatch.setattr(time, "time", lambda: T0 + seconds)

    # Each active run with what its job usually takes, as the app shows it.
    runs = []
    for run in client.fetch_active_runs().rows:
        history = client.fetch_job_runs(run.job_id, HISTORY_READ_RUNS)
        runs.append(dataclasses.replace(run, usual_seconds=usual_seconds(history)))
    long = summarize([], runs, int((T0 + seconds) * 1000)).long

    # Other jobs have a usual duration too, and no run of theirs is far over it.
    assert sum(r.usual_seconds is not None for r in runs) > 1
    assert [r.run_name for r in long] == ["customer-360-rebuild"]


def test_each_scope_shows_runs_and_clusters_of_its_own(monkeypatch):
    client = _client_at(30)
    runs = client.fetch_recent_runs(WEEK_MS).rows
    clusters = client.fetch_all_purpose_clusters()

    run_sets, cluster_sets = set(), set()
    for name in SCOPES:
        scope = Scope(name, client.me(), TAG_PREFIX, TAG_USER)
        run_ids = frozenset(r.run_id for r in runs if scope.matches_run(r))
        cluster_ids = frozenset(
            c.cluster_id for c in clusters if scope.matches_cluster(c)
        )
        assert run_ids and cluster_ids, name
        run_sets.add(run_ids)
        cluster_sets.add(cluster_ids)

    assert len(run_sets) == len(cluster_sets) == len(SCOPES)
    # The default scope must show its idle cluster in Needs attention. The rows
    # read their idle time off the clock, so it stands where the client's does.
    monkeypatch.setattr(time, "time", lambda: T0 + 30)
    mine = Scope("mine", client.me(), TAG_PREFIX, TAG_USER)
    shown = [c for c in clusters if mine.matches_cluster(c)]
    idle = summarize(shown, [], int((T0 + 30) * 1000)).idle
    assert [c.name for c in idle] == ["analytics-adhoc"]
    # And the detail panel has tags to show.
    assert any(c.custom_tags for c in clusters if mine.matches_cluster(c))
    # Of the warehouses, only the one of someone else never stops itself.
    warehouses = client.fetch_warehouses()
    assert [(w.creator, w.state, w.auto_stop_seconds) for w in warehouses] == [
        (ME, "RUNNING", 600),
        (ME, "STOPPED", 900),
        (ANALYST, "RUNNING", None),
    ]


def test_runs_stay_bounded_and_their_ids_unique():
    clock = FakeClock(T0)
    client = DemoClient(clock)

    counts = []
    for hours in (1, 10):
        clock.now = T0 + hours * HOUR_MS / 1000
        ids = [r.run_id for r in client.fetch_recent_runs(WEEK_MS).rows]
        assert len(ids) == len(set(ids))
        counts.append(len(ids))

    assert counts[0] == counts[1]
