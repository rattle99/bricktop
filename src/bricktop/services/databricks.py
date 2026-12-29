"""The rows bricktop shows, and the mappers both transports share.

The to_*_row mappers flatten the SDK's objects into the ClusterRow,
WarehouseRow, RunRow and ClusterEventRow dataclasses for the UI. The SDK
transport hands them what the API returned, the CLI transport the same objects
parsed from the CLI's JSON.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any, ClassVar

from databricks.sdk.service.compute import (
    ClusterDetails,
    ClusterEvent,
    ClusterSource,
    EventDetails,
    State,
)
from databricks.sdk.service.jobs import (
    BaseRun,
    Run,
    RunLifeCycleState,
    RunResultState,
)
from databricks.sdk.service.sql import EndpointInfo

from bricktop.services.text import UNNAMED, printable, printable_row

ALL_PURPOSE_SOURCES = {ClusterSource.UI, ClusterSource.API}

# Cluster states where the cluster is alive and running compute (or briefly
# cycling). Used by the Now tab, stat cards, and uptime calculation.
ALIVE_CLUSTER_STATES = frozenset({"RUNNING", "RESIZING", "RESTARTING"})

ACTIVE_LIFECYCLE_STATES = {
    RunLifeCycleState.PENDING,
    RunLifeCycleState.RUNNING,
    RunLifeCycleState.TERMINATING,
    RunLifeCycleState.QUEUED,
    RunLifeCycleState.BLOCKED,
    RunLifeCycleState.WAITING_FOR_RETRY,
}
_ACTIVE_LIFECYCLE_VALUES = frozenset(s.value for s in ACTIVE_LIFECYCLE_STATES)

# The states in which the API reports why a cluster was terminated.
TERMINATED_CLUSTER_STATES = frozenset({"TERMINATING", "TERMINATED"})

# Cluster states that are a step on the way to another one; the state message
# says what the cluster is waiting for.
CHANGING_CLUSTER_STATES = frozenset({"PENDING", "RESIZING", "RESTARTING"})

ALIVE_WAREHOUSE_STATES = frozenset({"RUNNING"})

# INTERNAL_ERROR is not among them: it is a lifecycle state, not a result.
FAILED_RESULT_STATES = frozenset({"FAILED", "TIMEDOUT"})

WAITING_LIFECYCLE_STATES = frozenset(
    {"QUEUED", "BLOCKED", "WAITING_FOR_RETRY", "PENDING"}
)

# A run is long once it has been running for more than this many times what its
# job usually takes, and at least LONG_RUN_MIN_EXTRA_SECONDS more than that.
LONG_RUN_FACTOR = 2
# So that a job that usually takes a minute is not flagged at three.
LONG_RUN_MIN_EXTRA_SECONDS = 10 * 60


def first_text(*candidates: object) -> str:
    """The first candidate that has text in it, on one line, single-spaced."""
    for candidate in candidates:
        line = " ".join(str(candidate or "").split())
        if line:
            return line
    return ""


def enum_str(value: Enum | None) -> str:
    # The SDK parses a value its enum does not know to None.
    return value.value if isinstance(value, Enum) else ""


# How long a cluster with auto-stop off may sit idle before it is flagged:
# nothing ends it but a person.
IDLE_ALERT_SECONDS = 30 * 60


@dataclass(frozen=True)
class ClusterRow:
    kind: ClassVar[str] = "cluster"

    cluster_id: str
    name: str
    state: str
    workers: int
    min_workers: int | None
    max_workers: int | None
    dbr: str
    node_type: str
    creator: str
    start_time_ms: int | None
    last_restarted_ms: int | None
    last_activity_ms: int | None
    source: str
    raw: Any
    state_message: str = ""
    termination_code: str = ""
    termination_type: str = ""
    autotermination_minutes: int | None = None
    # (key, value) pairs in key order: a tuple keeps the row hashable.
    custom_tags: tuple[tuple[str, str], ...] = ()

    @property
    def is_alive(self) -> bool:
        return self.state in ALIVE_CLUSTER_STATES

    @property
    def is_unhealthy(self) -> bool:
        if self.state == "ERROR":
            return True
        # A normal end, such as INACTIVITY or USER_REQUEST, has type SUCCESS.
        return (
            self.state in TERMINATED_CLUSTER_STATES
            and self.termination_type not in {"", "SUCCESS"}
        )

    @property
    def reason(self) -> str:
        """Why the cluster is unhealthy or still changing state; else empty."""
        if self.is_unhealthy:
            return first_text(self.termination_code, self.state_message)
        if self.state in CHANGING_CLUSTER_STATES:
            return first_text(self.state_message)
        return ""

    @property
    def started_ms(self) -> int | None:
        """When an alive cluster last started; None when it is unknown."""
        if not self.is_alive:
            return None
        # start_time is the cluster's creation timestamp, not its current-run
        # start. For long-lived clusters that were restarted recently, the
        # restart time is the right anchor.
        anchor = max(self.start_time_ms or 0, self.last_restarted_ms or 0)
        return anchor if anchor > 0 else None

    @property
    def uptime_seconds(self) -> int | None:
        started = self.started_ms
        if started is None:
            return None
        return max(0, int(time.time()) - started // 1000)

    @property
    def idle_seconds(self) -> int | None:
        """Seconds since the activity the workspace reports; None when unknown."""
        if self.last_activity_ms is None:
            return None
        # The API updates the activity time on a best-effort basis, and may not
        # update it at all during a run of the cluster: one from before the
        # current start says nothing about this run.
        started = self.started_ms
        if started is not None and self.last_activity_ms < started:
            return None
        return max(0, int(time.time()) - self.last_activity_ms // 1000)

    @property
    def auto_stop_seconds(self) -> int | None:
        """The idle time after which the cluster stops itself; None for never."""
        minutes = self.autotermination_minutes or 0
        return minutes * 60 if minutes > 0 else None

    @property
    def idle_level(self) -> str:
        """How much the idle time of an alive cluster matters: "", warn or alert."""
        if not self.is_alive:
            return ""
        if self.auto_stop_seconds is not None:
            # The workspace stops a cluster it finds idle for that long, so one
            # that still runs is in use by the workspace's own judgement.
            return ""
        # Nothing would end this cluster but a person. An unknown idle time
        # may be a long one.
        idle = self.idle_seconds
        if idle is None:
            return "warn"
        return "alert" if idle >= IDLE_ALERT_SECONDS else ""


@dataclass(frozen=True)
class WarehouseRow:
    """A SQL warehouse. The API gives no start time and no activity time of one."""

    kind: ClassVar[str] = "warehouse"

    warehouse_id: str
    name: str
    state: str
    size: str
    clusters: int
    min_clusters: int | None
    max_clusters: int | None
    auto_stop_minutes: int | None
    creator: str
    warehouse_type: str
    serverless: bool
    raw: Any
    sessions: int | None = None
    health: str = ""
    health_message: str = ""
    # (key, value) pairs in key order: a tuple keeps the row hashable.
    custom_tags: tuple[tuple[str, str], ...] = ()

    @property
    def is_alive(self) -> bool:
        return self.state in ALIVE_WAREHOUSE_STATES

    @property
    def uptime_seconds(self) -> int | None:
        """Always None: the API reports no start time of a warehouse."""
        return None

    @property
    def idle_seconds(self) -> int | None:
        """Always None: the API reports no activity time of a warehouse."""
        return None

    @property
    def auto_stop_seconds(self) -> int | None:
        """The idle time after which the warehouse stops itself; None for never."""
        minutes = self.auto_stop_minutes or 0
        return minutes * 60 if minutes > 0 else None

    @property
    def idle_level(self) -> str:
        """How much an alive warehouse without auto-stop matters: "" or warn."""
        # Nothing would end it but a person. Without an activity time there is
        # no telling how long it has been idle, so it is never an alert.
        return "warn" if self.is_alive and self.auto_stop_seconds is None else ""

    @property
    def reason(self) -> str:
        """Why the warehouse is degraded or failed; else empty."""
        return self.health_message if self.health in {"DEGRADED", "FAILED"} else ""


class RunLike:
    """The rules a run and a task of a run share, read from fields of their rows.

    Both rows are frozen dataclasses with these fields; this class has none.
    """

    lifecycle_state: str
    result_state: str
    start_time_ms: int | None
    end_time_ms: int | None

    @property
    def shown_state(self) -> str:
        """The result once it has ended with one, else the lifecycle state."""
        ended = self.lifecycle_state in {"TERMINATED", "INTERNAL_ERROR"}
        if ended and self.result_state:
            return self.result_state
        return self.lifecycle_state

    @property
    def is_failed(self) -> bool:
        return (
            self.result_state in FAILED_RESULT_STATES
            or self.lifecycle_state == "INTERNAL_ERROR"
        )

    @property
    def duration_seconds(self) -> int | None:
        # End minus start: on a run of several tasks the API reports the setup,
        # execution and cleanup durations of a task as 0.
        if self.start_time_ms is None:
            return None
        end = self.end_time_ms or int(time.time() * 1000)
        return max(0, (end - self.start_time_ms) // 1000)


@dataclass(frozen=True)
class RunRow(RunLike):
    kind: ClassVar[str] = "run"

    run_id: int
    job_id: int | None
    run_name: str
    lifecycle_state: str
    result_state: str
    start_time_ms: int | None
    end_time_ms: int | None
    setup_ms: int
    execution_ms: int
    cleanup_ms: int
    cluster_id: str | None
    trigger: str
    run_page_url: str
    creator: str
    raw: Any
    state_message: str = ""
    queue_reason: str = ""
    termination_code: str = ""
    termination_message: str = ""
    # How it was made, like JOB_RUN or SUBMIT_RUN; empty when that is not known.
    run_type: str = ""
    # How long the runs of its job usually take; None when that is not known.
    usual_seconds: int | None = None

    @property
    def is_active(self) -> bool:
        return self.lifecycle_state in _ACTIVE_LIFECYCLE_VALUES

    @property
    def has_history(self) -> bool:
        """Whether the run is of a job whose runs can be listed.

        A submitted run carries a job id too, but the workspace has no such job.
        """
        return self.run_type == "JOB_RUN" and self.job_id is not None

    @property
    def is_long(self) -> bool:
        """Whether the run is running far longer than its job usually takes.

        Not while it waits or terminates: it has a reason of its own to show.
        """
        duration = self.duration_seconds
        usual = self.usual_seconds
        if self.lifecycle_state != "RUNNING" or usual is None or duration is None:
            return False
        return (
            duration > LONG_RUN_FACTOR * usual
            and duration - usual >= LONG_RUN_MIN_EXTRA_SECONDS
        )

    @property
    def is_waiting(self) -> bool:
        return self.lifecycle_state in WAITING_LIFECYCLE_STATES

    @property
    def reason(self) -> str:
        """Why the run failed or what it is waiting for; else empty."""
        if self.is_failed:
            return first_text(self.termination_code, self.state_message)
        if self.is_waiting:
            return first_text(self.queue_reason, self.state_message)
        return ""


@dataclass(frozen=True)
class ClusterEventRow:
    timestamp_ms: int
    type: str
    details: str
    cluster_id: str

    @property
    def line(self) -> str:
        """The event on one line: its type, then its details when it has any."""
        return f"{self.type} {self.details}".strip()


def _state_str(state: State | None) -> str:
    if state is None:
        return "UNKNOWN"
    return state.value if isinstance(state, State) else str(state)


def _source_str(source: ClusterSource | None) -> str:
    if source is None:
        return "UNKNOWN"
    return source.value if isinstance(source, ClusterSource) else str(source)


def to_cluster_row(
    c: ClusterDetails, last_activity_ms: int | None = None
) -> ClusterRow:
    # The SDK model has no last_activity_time, although the API returns it.
    # A caller that holds the raw JSON passes the value in.
    autoscale = c.autoscale
    min_w = autoscale.min_workers if autoscale else None
    max_w = autoscale.max_workers if autoscale else None
    # Autoscale clusters report worker count via the executors list; fixed-size
    # clusters carry it in num_workers. Single-node clusters have no executors.
    executors = c.executors if not getattr(c, "is_single_node", False) else None
    current_workers = len(executors) if executors else int(c.num_workers or 0)
    termination = c.termination_reason
    row = ClusterRow(
        cluster_id=c.cluster_id or "",
        # Cleaned before the fallback: a name that is only an escape sequence
        # is no name.
        name=printable(c.cluster_name or "") or UNNAMED,
        state=_state_str(c.state),
        workers=current_workers,
        min_workers=min_w,
        max_workers=max_w,
        dbr=c.spark_version or "",
        node_type=c.node_type_id or "",
        creator=c.creator_user_name or "",
        start_time_ms=c.start_time,
        last_restarted_ms=getattr(c, "last_restarted_time", None),
        last_activity_ms=last_activity_ms,
        source=_source_str(c.cluster_source),
        raw=c,
        state_message=c.state_message or "",
        termination_code=enum_str(termination.code) if termination else "",
        termination_type=enum_str(termination.type) if termination else "",
        autotermination_minutes=c.autotermination_minutes,
        # The CLI prints the keys sorted and the SDK keeps the API's order,
        # so the pairs are sorted to be the same on both.
        custom_tags=tuple(sorted((c.custom_tags or {}).items())),
    )
    return printable_row(row)


def cluster_row_from_json(item: dict[str, Any]) -> ClusterRow:
    """The row for one cluster of the clusters API's JSON, on either transport."""
    details = ClusterDetails.from_dict(item)
    return to_cluster_row(details, last_activity_ms=item.get("last_activity_time"))


def all_purpose_rows(items: Iterable[dict[str, Any]]) -> list[ClusterRow]:
    """The rows for the all-purpose clusters among items, the clusters API's JSON."""
    rows = [cluster_row_from_json(item) for item in items]
    # Both transports ask for these sources only; this guards against an
    # answer that was not filtered.
    return [r for r in rows if r.raw.cluster_source in ALL_PURPOSE_SOURCES]


def to_warehouse_row(w: EndpointInfo) -> WarehouseRow:
    health = w.health
    tags = (w.tags.custom_tags if w.tags else None) or []
    row = WarehouseRow(
        warehouse_id=w.id or "",
        # Cleaned before the fallback, as the name of a cluster is.
        name=printable(w.name or "") or UNNAMED,
        state=enum_str(w.state) or "UNKNOWN",
        size=w.cluster_size or "",
        clusters=int(w.num_clusters or 0),
        min_clusters=w.min_num_clusters,
        max_clusters=w.max_num_clusters,
        auto_stop_minutes=w.auto_stop_mins,
        creator=w.creator_name or "",
        warehouse_type=enum_str(w.warehouse_type),
        serverless=bool(w.enable_serverless_compute),
        raw=w,
        sessions=w.num_active_sessions,
        health=enum_str(health.status) if health else "",
        health_message=(
            first_text(health.summary, health.message, health.details) if health else ""
        ),
        # Sorted to be the same on both transports, as the tags of a cluster are.
        custom_tags=tuple(sorted((t.key or "", t.value or "") for t in tags)),
    )
    return printable_row(row)


def _lifecycle_str(s: RunLifeCycleState | None) -> str:
    if s is None:
        return ""
    return s.value if isinstance(s, RunLifeCycleState) else str(s)


def _result_str(s: RunResultState | None) -> str:
    if s is None:
        return ""
    return s.value if isinstance(s, RunResultState) else str(s)


def _queue_reason(r: BaseRun | Run) -> str:
    """Why the run is queued: the state's text, else what the status carries."""
    if r.state is not None and r.state.queue_reason:
        return r.state.queue_reason
    queue = r.status.queue_details if r.status is not None else None
    if queue is None:
        return ""
    return queue.message or enum_str(queue.code)


def to_run_row(r: BaseRun | Run) -> RunRow:
    state = r.state
    termination = r.status.termination_details if r.status else None
    cluster_id = r.cluster_instance.cluster_id if r.cluster_instance else None
    trigger = ""
    if r.trigger is not None:
        trigger = r.trigger.value if hasattr(r.trigger, "value") else str(r.trigger)
    row = RunRow(
        run_id=int(r.run_id or 0),
        job_id=r.job_id,
        run_name=r.run_name or "",
        lifecycle_state=_lifecycle_str(state.life_cycle_state) if state else "",
        result_state=_result_str(state.result_state) if state else "",
        # The API reports a time it does not have as 0.
        start_time_ms=r.start_time or None,
        end_time_ms=r.end_time or None,
        setup_ms=int(r.setup_duration or 0),
        execution_ms=int(r.execution_duration or 0),
        cleanup_ms=int(r.cleanup_duration or 0),
        cluster_id=cluster_id,
        trigger=trigger,
        run_page_url=r.run_page_url or "",
        creator=r.creator_user_name or getattr(r, "run_as_user_name", "") or "",
        raw=r,
        state_message=(state.state_message or "") if state else "",
        queue_reason=_queue_reason(r),
        termination_code=enum_str(termination.code) if termination else "",
        termination_message=(termination.message or "") if termination else "",
        run_type=enum_str(r.run_type),
    )
    return printable_row(row)


def format_event_details(details: EventDetails | None) -> str:
    """The few fields of an event that are worth a line in the activity feed."""
    if details is None:
        return ""
    parts: list[str] = []
    if details.reason is not None and details.reason.code is not None:
        parts.append(details.reason.code.value)
    if details.cause is not None:
        parts.append(details.cause.value)
    counts = (details.current_num_workers, details.target_num_workers)
    if any(n is not None for n in counts):
        # Zero is a real count, so only a missing side shows as "?".
        current, target = ("?" if n is None else n for n in counts)
        parts.append(f"workers {current}->{target}")
    if details.user:
        parts.append(f"by {details.user}")
    return ", ".join(parts)


def to_event_row(e: ClusterEvent, cluster_id: str) -> ClusterEventRow:
    row = ClusterEventRow(
        timestamp_ms=int(e.timestamp or 0),
        type=e.type.value if e.type is not None else "",
        details=format_event_details(e.details),
        cluster_id=cluster_id,
    )
    return printable_row(row)
