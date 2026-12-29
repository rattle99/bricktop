"""Sample data for `bricktop --demo`: a small workspace whose state moves on.

DemoClient works every answer out from two times, when it was built and when
it is called, so the same clock always gives the same rows and the workers of
the app may call it at once without a lock. A fixed history of runs comes
before the start; after it a script of runs repeats every round.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Iterator
from typing import NamedTuple

from bricktop.services.databricks import (
    ClusterEventRow,
    ClusterRow,
    RunRow,
    WarehouseRow,
)
from bricktop.services.run_detail import HISTORY_RUNS, RunDetail, TaskRow
from bricktop.services.runs import RunsResult

DEMO_HOST = "https://demo.dbc.example"
ME = "me@example.com"
# What the tagged scope goes by in the demo.
TAG_PREFIX = "ci-"
TAG_USER = "ci-bot@example.com"
ANALYST = "analyst@example.com"
DATA_ENG = "data-eng@example.com"
ML_TEAM = "ml-team@example.com"

MINUTE, HOUR, DAY = 60, 3600, 86400
ROUND_SECONDS = 120
# Older rounds are dropped, so the runs stay bounded however long it runs.
ROUNDS_KEPT = 20
HISTORY_IDS, LOOP_IDS = 418_200_000, 418_300_000
OUTCOMES = frozenset({"SUCCESS", "FAILED", "TIMEDOUT", "CANCELED"})
QUEUE_REASON = "Queued due to reaching the workspace limit of active runs"

# Each job: its id, who created it and what triggers it.
JOBS = {
    "nightly-orders-etl": (1101, ME, "PERIODIC"),
    "feature-backfill": (1102, ME, "ONE_TIME"),
    "churn-model-train": (1103, ME, "ONE_TIME"),
    "customer-360-rebuild": (1104, ME, "ONE_TIME"),
    "ci-integration-tests": (2201, TAG_USER, "ONE_TIME"),
    "sessions-rollup": (3301, DATA_ENG, "PERIODIC"),
    "clickstream-ingest": (3302, DATA_ENG, "CONTINUOUS"),
    "inventory-snapshot": (3303, DATA_ENG, "PERIODIC"),
    "marketing-attribution": (4401, ANALYST, "PERIODIC"),
}

# Why a run of the job ended, when it did not succeed: code and message.
WHY = {
    "nightly-orders-etl": (
        "RUN_EXECUTION_ERROR",
        "Task load_orders failed: ConcurrentAppendException: files were added "
        "to sales.orders by a concurrent update.",
    ),
    "feature-backfill": (
        "RUN_EXECUTION_ERROR",
        "Task backfill_users failed: AnalysisException: column event_ts cannot "
        "be resolved in features.user_daily.",
    ),
    "inventory-snapshot": ("", "Timed out after 2h, the limit set on the job."),
    "ci-integration-tests": ("USER_CANCELED", f"Canceled by {TAG_USER}."),
}

# What each job runs, task by task: key, kind and code. A run that does not
# succeed stops at its second task, the one WHY names.
TASKS = {
    "nightly-orders-etl": (
        ("extract_orders", "python", "/Workspace/Shared/etl/extract_orders.py"),
        ("load_orders", "notebook", "/Workspace/Shared/etl/load_orders"),
        ("refresh_marts", "sql", "/Workspace/Shared/etl/refresh_marts.sql"),
    ),
    "feature-backfill": (
        ("read_events", "notebook", "/Workspace/Shared/features/read_events"),
        ("backfill_users", "python", "/Workspace/Shared/features/backfill_users.py"),
        ("check_counts", "sql", "/Workspace/Shared/features/check_counts.sql"),
    ),
    "churn-model-train": (
        ("build_features", "notebook", "/Workspace/Shared/churn/build_features"),
        ("train", "wheel", "churn_model:train"),
        ("evaluate", "wheel", "churn_model:evaluate"),
        ("register", "python", "/Workspace/Shared/churn/register.py"),
    ),
    "customer-360-rebuild": (
        ("stage_sources", "notebook", "/Workspace/Shared/customers/stage_sources"),
        ("merge_profiles", "dbt", "dbt deps; dbt run --select customer_360"),
    ),
    "ci-integration-tests": (
        ("build_wheel", "python", "/Workspace/Shared/ci/build_wheel.py"),
        ("run_suite", "wheel", "integration_tests:main"),
        ("publish_report", "notebook", "/Workspace/Shared/ci/publish_report"),
    ),
    "sessions-rollup": (
        ("rollup", "sql", "/Workspace/Shared/sessions/rollup.sql"),
        ("publish", "notebook", "/Workspace/Shared/sessions/publish"),
    ),
    "clickstream-ingest": (
        ("compact", "python", "/Workspace/Shared/clickstream/compact.py"),
        ("ingest", "jar", "org.example.clickstream.Ingest"),
    ),
    "inventory-snapshot": (
        ("snapshot", "notebook", "/Workspace/Shared/inventory/snapshot"),
        ("reconcile", "python", "/Workspace/Shared/inventory/reconcile.py"),
        ("export", "sql", "/Workspace/Shared/inventory/export.sql"),
    ),
    "marketing-attribution": (
        ("load_touches", "notebook", "/Workspace/Shared/marketing/load_touches"),
        ("attribute", "dbt", "dbt run --select attribution"),
        ("refresh_report", "sql", "/Workspace/Shared/marketing/refresh_report.sql"),
    ),
}

PARAMETERS = (("environment", "demo"), ("lookback_days", "3"), ("full_refresh", "no"))

# What a task that raised leaves behind; the last line is its error.
TRACE = """\
Traceback (most recent call last):
  File "{code}", line 64, in <module>
    main(spark, run_date)
  File "{code}", line 41, in main
    tables.append(build(spark, run_date), target)
  File "/Workspace/Shared/lib/tables.py", line 118, in append
    check_schema(frame, target)
  File "/Workspace/Shared/lib/tables.py", line 73, in check_schema
    frame.sparkSession.table(target).select(*frame.columns)
{error}"""

# (seconds after the run started, state), the first at 0.
Steps = tuple[tuple[int, str], ...]


class _Run(NamedTuple):
    """A run offset seconds after the start of the demo, or of each round."""

    offset: int
    job: str
    steps: Steps


def _ran(setup: int, end: int | None = None, outcome: str = "SUCCESS") -> Steps:
    """Pending, running after setup seconds, then outcome at end if there is one."""
    steps = ((0, "PENDING"), (setup, "RUNNING"))
    return steps if end is None else (*steps, (end, outcome))


HISTORY = (
    # The rebuild of each day before took about 45 minutes, so the one that
    # has run for six hours now is far longer than usual.
    _Run(-150 * HOUR, "customer-360-rebuild", _ran(180, 41 * MINUTE)),
    _Run(-126 * HOUR, "customer-360-rebuild", _ran(170, 46 * MINUTE)),
    _Run(-102 * HOUR, "customer-360-rebuild", _ran(185, 43 * MINUTE)),
    _Run(-78 * HOUR, "customer-360-rebuild", _ran(175, 48 * MINUTE)),
    _Run(-54 * HOUR, "customer-360-rebuild", _ran(180, 42 * MINUTE)),
    _Run(-47 * HOUR, "nightly-orders-etl", _ran(90, 38 * MINUTE)),
    _Run(-40 * HOUR, "clickstream-ingest", _ran(150)),
    _Run(-31 * HOUR, "inventory-snapshot", _ran(60, 2 * HOUR, "TIMEDOUT")),
    _Run(-30 * HOUR, "customer-360-rebuild", _ran(190, 45 * MINUTE)),
    _Run(-23 * HOUR, "nightly-orders-etl", _ran(85, 12 * MINUTE, "FAILED")),
    _Run(-20 * HOUR, "churn-model-train", _ran(240, 72 * MINUTE)),
    _Run(-9 * HOUR, "marketing-attribution", _ran(70, 25 * MINUTE)),
    _Run(-6 * HOUR, "customer-360-rebuild", _ran(180)),
    _Run(-5 * HOUR, "ci-integration-tests", _ran(45, 9 * MINUTE)),
    _Run(-4 * HOUR, "ci-integration-tests", _ran(40, 3 * MINUTE, "CANCELED")),
    _Run(-2 * HOUR, "sessions-rollup", _ran(50, 7 * MINUTE)),
    _Run(-1 * HOUR, "sessions-rollup", _ran(55, 6 * MINUTE)),
)

# Every round: in its first 30 seconds a run starts, one fails, one succeeds.
LOOP = (
    _Run(0, "ci-integration-tests", _ran(8, 26)),
    _Run(2, "feature-backfill", _ran(5, 19, "FAILED")),
    _Run(
        10,
        "sessions-rollup",
        ((0, "QUEUED"), (35, "PENDING"), (42, "RUNNING"), (95, "SUCCESS")),
    ),
    _Run(14, "churn-model-train", _ran(9, 88)),
    _Run(50, "marketing-attribution", _ran(6, 64)),
)


class _Cluster(NamedTuple):
    """A cluster whose steps are (seconds, state, workers, state message).

    The seconds count from the start of the demo, or of each round when it
    loops. up is when it last started; idle is how long it had been idle at
    the start and how often it is used (0 for never); ended is the code and
    type of its termination; events are (seconds, type, details); tags are
    its custom tags, in key order.
    """

    cluster_id: str
    name: str
    creator: str
    node_type: str
    auto_stop: int
    steps: tuple[tuple[int, str, int, str], ...]
    up: int | None = None
    idle: tuple[int, int] = (0, MINUTE)
    loops: bool = False
    autoscale: tuple[int, int] | None = None
    ended: tuple[str, str] = ("", "")
    events: tuple[tuple[int, str, str], ...] = ()
    dbr: str = "15.4.x-scala2.12"
    tags: tuple[tuple[str, str], ...] = ()


CLUSTERS = (
    _Cluster(
        "1104-081455-a1b2c3d4", "orders-etl-dev", ME, "i3.xlarge", 60,
        ((0, "RUNNING", 4, ""),), up=-2 * HOUR, idle=(7 * MINUTE, 15 * MINUTE),
        tags=(("env", "dev"), ("team", "orders")),
    ),
    _Cluster(
        "1021-140212-e5f6g7h8", "analytics-adhoc", ME, "r5d.2xlarge", 0,
        ((0, "RUNNING", 8, ""),), up=-5 * HOUR, idle=(3 * HOUR + 12 * MINUTE, 0),
        dbr="14.3.x-scala2.12",
    ),
    _Cluster(
        "1107-093021-k9m8n7p6", "feature-eng", ME, "m5d.2xlarge", 120,
        (
            (0, "TERMINATED", 0, ""),
            (6, "PENDING", 0, "Finding instances for new nodes"),
            (24, "PENDING", 0, "Setting up 3 nodes"),
            (36, "RUNNING", 3, ""),
        ),
        up=6, idle=(0, 5 * MINUTE), ended=("USER_REQUEST", "SUCCESS"),
        events=((6, "STARTING", f"by {ME}"), (36, "RUNNING", "workers 3->3")),
        tags=(("project", "churn"), ("team", "ml")),
    ),
    _Cluster(
        "0918-120044-q4r5s6t7", "ci-integration-runner", TAG_USER, "c5.2xlarge", 30,
        (
            (0, "RUNNING", 2, ""),
            (12, "RESIZING", 4, ""),
            (24, "RUNNING", 6, ""),
            (84, "RESIZING", 6, ""),
            (92, "RUNNING", 2, ""),
        ),
        up=-3 * HOUR, idle=(0, 20), loops=True, autoscale=(2, 8),
        events=(
            (12, "RESIZING", "AUTOSCALE, workers 2->6"),
            (24, "UPSIZE_COMPLETED", "workers 6->6"),
            (84, "RESIZING", "AUTOSCALE, workers 6->2"),
        ),
    ),
    _Cluster(
        "0702-171530-u8v9w0x1", "ci-release-checks", TAG_USER, "c5.xlarge", 30,
        ((0, "TERMINATED", 0, "Inactive for 30 minutes"),),
        ended=("INACTIVITY", "SUCCESS"),
    ),
    _Cluster(
        "1112-065901-y2z3a4b5", "gpu-model-sandbox", ML_TEAM, "g5.4xlarge", 60,
        ((0, "TERMINATED", 0, "Not enough g5.4xlarge capacity in the zone"),),
        ended=("CLOUD_PROVIDER_LAUNCH_FAILURE", "CLOUD_FAILURE"),
        dbr="15.4.x-gpu-ml-scala2.12",
    ),
    _Cluster(
        "0630-101010-c6d7e8f9", "clickstream-streaming", DATA_ENG, "i3.2xlarge", 0,
        ((0, "RUNNING", 6, ""),), up=-40 * HOUR, idle=(0, 30),
        tags=(("env", "prod"), ("team", "data-eng")),
    ),
)


# The warehouses stay as they are, whatever the clock says.
WAREHOUSES = (
    WarehouseRow(
        warehouse_id="3f1c9a7be2d40586",
        name="orders-reporting",
        state="RUNNING",
        size="Small",
        clusters=1,
        min_clusters=1,
        max_clusters=2,
        auto_stop_minutes=10,
        creator=ME,
        warehouse_type="PRO",
        serverless=True,
        raw=None,
        sessions=3,
        custom_tags=(("team", "orders"),),
    ),
    WarehouseRow(
        warehouse_id="8b20d6f4c1e97a35",
        name="data-quality-checks",
        state="STOPPED",
        size="X-Small",
        clusters=0,
        min_clusters=1,
        max_clusters=1,
        auto_stop_minutes=15,
        creator=ME,
        warehouse_type="PRO",
        serverless=False,
        raw=None,
    ),
    WarehouseRow(
        warehouse_id="c57e08a3d9b6124f",
        name="marketing-dashboards",
        state="RUNNING",
        size="Medium",
        clusters=1,
        min_clusters=1,
        max_clusters=1,
        auto_stop_minutes=0,
        creator=ANALYST,
        warehouse_type="CLASSIC",
        serverless=False,
        raw=None,
    ),
)


def _ms(seconds: float) -> int:
    return int(seconds * 1000)


def _at(steps: tuple, seconds: float) -> tuple:
    """The last of steps, each led by its time, that has begun by seconds."""
    return [step for step in steps if step[0] <= seconds][-1]


def _rounds(elapsed: float) -> range:
    """The rounds kept at elapsed seconds after the start, the current last."""
    current = int(elapsed // ROUND_SECONDS)
    return range(max(0, current - ROUNDS_KEPT + 1), current + 1)


def _run_row(run_id: int, began: float, run: _Run, now: float) -> RunRow:
    age = now - began
    at, state = _at(run.steps, age)
    ended = state in OUTCOMES
    stop = at if ended else age
    running = next(t for t, s in run.steps if s == "RUNNING")
    job_id, creator, trigger = JOBS[run.job]
    failed = ended and state != "SUCCESS"
    code, message = WHY.get(run.job, ("", "")) if failed else ("", "")
    return RunRow(
        run_id=run_id,
        job_id=job_id,
        run_name=run.job,
        lifecycle_state="TERMINATED" if ended else state,
        result_state=state if ended else "",
        start_time_ms=_ms(began),
        end_time_ms=_ms(began + at) if ended else None,
        setup_ms=_ms(min(stop, running)),
        execution_ms=_ms(max(0, stop - running)),
        cleanup_ms=0,
        cluster_id=None,
        trigger=trigger,
        run_page_url=f"{DEMO_HOST}/#job/{job_id}/run/{run_id}",
        creator=creator,
        raw=None,
        state_message=message,
        queue_reason=QUEUE_REASON if state == "QUEUED" else "",
        termination_code=code,
        run_type="JOB_RUN",
    )


def _task_rows(
    run_id: int, began: float, run: _Run, row: RunRow, now: float
) -> list[TaskRow]:
    """The tasks of a run: those done, the one the run is at, those after it."""
    table = TASKS[run.job]
    final, outcome = run.steps[-1]
    ran = len(table) if outcome in ("RUNNING", "SUCCESS") else 2
    # The tasks that run share the time of the run. A run that never ends
    # moves on by a task each time its setup has passed once more.
    span = final / ran if outcome in OUTCOMES else final
    at = min(ran - 1, int((now - began) // span))
    rows = []
    for i, (key, kind, code) in enumerate(table):
        if i < at:
            states, stop = ("TERMINATED", "SUCCESS"), _ms(began + (i + 1) * span)
        elif i == at:
            states, stop = (row.lifecycle_state, row.result_state), row.end_time_ms
        else:
            states, stop = ("BLOCKED" if row.is_active else "SKIPPED", ""), None
        error = row.state_message if i == at and row.is_failed else ""
        # Only a task that raised leaves a trace; one that timed out has none.
        raised = error.split("failed: ")[-1] if row.result_state == "FAILED" else ""
        rows.append(
            TaskRow(
                task_key=key,
                run_id=run_id * 10 + i,
                lifecycle_state=states[0],
                result_state=states[1],
                start_time_ms=_ms(began + i * span) if i <= at else None,
                end_time_ms=stop,
                reason=row.reason if i == at else "",
                kind=kind,
                code=code,
                parameters="",
                error=error,
                trace=TRACE.format(code=code, error=raised) if raised else "",
            )
        )
    return rows


def _cluster_row(c: _Cluster, start: float, now: float) -> ClusterRow:
    elapsed = max(0.0, now - start)
    _, state, workers, message = _at(
        c.steps, elapsed % ROUND_SECONDS if c.loops else elapsed
    )
    idle, every = c.idle
    idle += elapsed
    low, high = c.autoscale or (None, None)
    terminated = state == "TERMINATED"
    return ClusterRow(
        cluster_id=c.cluster_id,
        name=c.name,
        state=state,
        workers=workers,
        min_workers=low,
        max_workers=high,
        dbr=c.dbr,
        node_type=c.node_type,
        creator=c.creator,
        start_time_ms=_ms(start - 12 * DAY),
        last_restarted_ms=None if c.up is None else _ms(start + c.up),
        last_activity_ms=_ms(now - (idle % every if every else idle)),
        source="API" if c.creator == TAG_USER else "UI",
        raw=None,
        state_message=message,
        termination_code=c.ended[0] if terminated else "",
        termination_type=c.ended[1] if terminated else "",
        autotermination_minutes=c.auto_stop,
        custom_tags=c.tags,
    )


class DemoClient:
    """A client over sample data that changes with the clock; it sends nothing."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._start = clock()

    @property
    def host(self) -> str:
        return DEMO_HOST

    def me(self) -> str:
        return ME

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        now = self._clock()
        return [_cluster_row(c, self._start, now) for c in CLUSTERS]

    def fetch_warehouses(self) -> list[WarehouseRow]:
        return list(WAREHOUSES)

    def fetch_active_runs(self) -> RunsResult:
        return RunsResult([r for r in self._runs(self._clock()) if r.is_active])

    def fetch_recent_runs(self, window_ms: int) -> RunsResult:
        now = self._clock()
        return RunsResult(self._runs(now, since=now - window_ms / 1000))

    def fetch_run(self, run_id: int) -> RunRow | None:
        now = self._clock()
        found = (s for s in self._scripted(now) if s[0] == run_id)
        return next((_run_row(*s, now) for s in found), None)

    def fetch_run_detail(self, run_id: int) -> RunDetail | None:
        now = self._clock()
        scripted = list(self._scripted(now))
        found = next((s for s in scripted if s[0] == run_id), None)
        if found is None:
            return None
        row = _run_row(*found, now)
        # The latest runs of the job, this one among them while it is one.
        of_job = sorted(
            (s for s in scripted if s[2].job == found[2].job),
            key=lambda s: s[1],
            reverse=True,
        )
        return RunDetail(
            run=row,
            tasks=_task_rows(*found, row, now),
            parameters=list(PARAMETERS),
            history=[_run_row(*s, now) for s in of_job[:HISTORY_RUNS]],
        )

    def fetch_job_runs(self, job_id: int, limit: int) -> list[RunRow]:
        now = self._clock()
        of_job = sorted(
            (s for s in self._scripted(now) if JOBS[s[2].job][0] == job_id),
            key=lambda s: s[1],
            reverse=True,
        )
        rows = (_run_row(*s, now) for s in of_job)
        return [r for r in rows if not r.is_active][:limit]

    def fetch_cluster_events(
        self, cluster_id: str, limit: int = 20
    ) -> list[ClusterEventRow]:
        c = next((c for c in CLUSTERS if c.cluster_id == cluster_id), None)
        if c is None:
            return []
        elapsed = max(0.0, self._clock() - self._start)
        bases = [k * ROUND_SECONDS for k in _rounds(elapsed)] if c.loops else [0]
        events = [
            ClusterEventRow(_ms(self._start + base + t), kind, details, cluster_id)
            for base in bases
            for t, kind, details in c.events
            if base + t <= elapsed
        ]
        events.sort(key=lambda e: e.timestamp_ms, reverse=True)
        return events[:limit]

    def _runs(self, now: float, since: float = -math.inf) -> list[RunRow]:
        return [_run_row(*s, now) for s in self._scripted(now) if s[1] >= since]

    def _scripted(self, now: float) -> Iterator[tuple[int, float, _Run]]:
        """Each run started by now, as its id, its start and its script."""
        for i, run in enumerate(HISTORY):
            yield HISTORY_IDS + i, self._start + run.offset, run
        for k in _rounds(max(0.0, now - self._start)):
            for i, run in enumerate(LOOP):
                began = self._start + k * ROUND_SECONDS + run.offset
                if began <= now:
                    yield LOOP_IDS + k * len(LOOP) + i, began, run
