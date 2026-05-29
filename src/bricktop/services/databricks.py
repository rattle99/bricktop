"""Databricks SDK wrapper.

Wraps `WorkspaceClient` with short timeouts suited to a TUI (the SDK's
default retry_timeout_seconds=300 is way too long for an interactive app).
Exposes async methods that materialize iterators inside a worker thread
before crossing the asyncio boundary.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from databricks.sdk import WorkspaceClient
from databricks.sdk.core import Config
from databricks.sdk.service.compute import ClusterDetails, ClusterSource, State
from databricks.sdk.service.jobs import BaseRun, RunLifeCycleState, RunResultState

log = logging.getLogger(__name__)

ALL_PURPOSE_SOURCES = {ClusterSource.UI, ClusterSource.API}

# States where the cluster is alive and running compute (or briefly cycling).
# Used by the dashboard, stat cards, and uptime calculation.
ALIVE_CLUSTER_STATES = frozenset({"RUNNING", "RESIZING", "RESTARTING"})

ACTIVE_LIFECYCLE_STATES = {
    RunLifeCycleState.PENDING,
    RunLifeCycleState.RUNNING,
    RunLifeCycleState.TERMINATING,
    RunLifeCycleState.QUEUED,
    RunLifeCycleState.BLOCKED,
    RunLifeCycleState.WAITING_FOR_RETRY,
}


@dataclass
class ClusterRow:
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
    raw: Any  # original ClusterDetails for drill-down

    @property
    def uptime_seconds(self) -> int | None:
        if self.state not in ALIVE_CLUSTER_STATES:
            return None
        # start_time is the cluster's *creation* time, not its last-start time.
        # A long-lived cluster that was restarted recently must use
        # last_restarted_time as the uptime anchor.
        anchor = max(self.start_time_ms or 0, self.last_restarted_ms or 0)
        if anchor <= 0:
            return None
        return max(0, int(time.time()) - anchor // 1000)

    @property
    def is_alive(self) -> bool:
        return self.state in ALIVE_CLUSTER_STATES

    @property
    def idle_seconds(self) -> int | None:
        if self.last_activity_ms is None:
            return None
        return max(0, int(time.time()) - self.last_activity_ms // 1000)


@dataclass
class RunRow:
    run_id: int
    job_id: int | None
    run_name: str
    job_name: str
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

    @property
    def duration_seconds(self) -> int | None:
        if self.start_time_ms is None:
            return None
        end = self.end_time_ms or int(time.time() * 1000)
        return max(0, (end - self.start_time_ms) // 1000)

    @property
    def is_active(self) -> bool:
        return self.lifecycle_state in {s.value for s in ACTIVE_LIFECYCLE_STATES}


class DatabricksClient:
    """Wraps WorkspaceClient with TUI-friendly defaults and small helpers."""

    def __init__(
        self,
        host: str | None = None,
        token: str | None = None,
        config_file: Path | None = None,
        profile: str | None = None,
    ) -> None:
        cfg_kwargs: dict[str, Any] = {
            "http_timeout_seconds": 15,
            "retry_timeout_seconds": 10,
        }
        if host:
            cfg_kwargs["host"] = host
        if token:
            cfg_kwargs["token"] = token
            cfg_kwargs["auth_type"] = "pat"
        if config_file is not None:
            cfg_kwargs["config_file"] = str(config_file)
        if profile:
            cfg_kwargs["profile"] = profile
        sdk_config = Config(**cfg_kwargs)
        self._w = WorkspaceClient(config=sdk_config)
        self._me_cache: str | None = None
        self._host_cache: str | None = host

    @property
    def workspace(self) -> WorkspaceClient:
        return self._w

    @property
    def host(self) -> str:
        if self._host_cache:
            return self._host_cache
        return getattr(self._w.config, "host", "") or ""

    def me(self) -> str:
        if self._me_cache is None:
            user = self._w.current_user.me()
            self._me_cache = user.user_name or ""
        return self._me_cache

    # --- sync fetchers (call inside a thread) ---

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        out: list[ClusterRow] = []
        for c in self._w.clusters.list():
            if c.cluster_source not in ALL_PURPOSE_SOURCES:
                continue
            out.append(_to_cluster_row(c))
        return out

    def fetch_my_runs(self, limit: int = 50) -> list[RunRow]:
        me = self.me()
        out: list[RunRow] = []
        # Iterate but bail once we have `limit` matches to avoid blasting through
        # the entire workspace's run history for a single user.
        for r in self._w.jobs.list_runs(expand_tasks=False, limit=25):
            run_as = getattr(r, "run_as_user_name", "") or ""
            creator = r.creator_user_name or ""
            if run_as != me and creator != me:
                continue
            out.append(_to_run_row(r))
            if len(out) >= limit:
                break
        return out

    def fetch_cluster_events(
        self, cluster_id: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for ev in self._w.clusters.events(cluster_id=cluster_id, limit=limit):
            events.append(
                {
                    "timestamp_ms": getattr(ev, "timestamp", 0) or 0,
                    "type": str(getattr(ev, "type", "")),
                    "details": str(getattr(ev, "details", "")),
                    "cluster_id": cluster_id,
                }
            )
            if len(events) >= limit:
                break
        return events

    # --- async wrappers (use from Textual) ---

    async def aclusters(self) -> list[ClusterRow]:
        return await asyncio.to_thread(self.fetch_all_purpose_clusters)

    async def aruns(self, limit: int = 50) -> list[RunRow]:
        return await asyncio.to_thread(self.fetch_my_runs, limit)

    async def aevents(self, cluster_id: str, limit: int = 20) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.fetch_cluster_events, cluster_id, limit)

    async def ame(self) -> str:
        return await asyncio.to_thread(self.me)


def _state_str(state: State | None) -> str:
    if state is None:
        return "UNKNOWN"
    return state.value if isinstance(state, State) else str(state)


def _source_str(source: ClusterSource | None) -> str:
    if source is None:
        return "UNKNOWN"
    return source.value if isinstance(source, ClusterSource) else str(source)


def _to_cluster_row(c: ClusterDetails) -> ClusterRow:
    autoscale = c.autoscale
    min_w = autoscale.min_workers if autoscale else None
    max_w = autoscale.max_workers if autoscale else None
    # For autoscale clusters num_workers is unset; the real current worker
    # count is the length of the executors list. Single-node clusters have
    # no executors by design.
    executors = c.executors if not getattr(c, "is_single_node", False) else None
    current_workers = len(executors) if executors else int(c.num_workers or 0)
    return ClusterRow(
        cluster_id=c.cluster_id or "",
        name=c.cluster_name or "(unnamed)",
        state=_state_str(c.state),
        workers=current_workers,
        min_workers=min_w,
        max_workers=max_w,
        dbr=c.spark_version or "",
        node_type=c.node_type_id or "",
        creator=c.creator_user_name or "",
        start_time_ms=c.start_time,
        last_restarted_ms=getattr(c, "last_restarted_time", None),
        last_activity_ms=getattr(c, "last_activity_time", None),
        source=_source_str(c.cluster_source),
        raw=c,
    )


def _lifecycle_str(s: RunLifeCycleState | None) -> str:
    if s is None:
        return ""
    return s.value if isinstance(s, RunLifeCycleState) else str(s)


def _result_str(s: RunResultState | None) -> str:
    if s is None:
        return ""
    return s.value if isinstance(s, RunResultState) else str(s)


def _to_run_row(r: BaseRun) -> RunRow:
    state = r.state
    cluster_id = None
    if r.cluster_instance is not None:
        cluster_id = r.cluster_instance.cluster_id
    trigger = ""
    if r.trigger is not None:
        trigger = r.trigger.value if hasattr(r.trigger, "value") else str(r.trigger)
    return RunRow(
        run_id=int(r.run_id or 0),
        job_id=r.job_id,
        run_name=r.run_name or "",
        job_name=r.run_name or "",
        lifecycle_state=_lifecycle_str(state.life_cycle_state) if state else "",
        result_state=_result_str(state.result_state) if state else "",
        start_time_ms=r.start_time,
        end_time_ms=r.end_time,
        setup_ms=int(r.setup_duration or 0),
        execution_ms=int(r.execution_duration or 0),
        cleanup_ms=int(r.cleanup_duration or 0),
        cluster_id=cluster_id,
        trigger=trigger,
        run_page_url=r.run_page_url or "",
        creator=r.creator_user_name or getattr(r, "run_as_user_name", "") or "",
        raw=r,
    )
