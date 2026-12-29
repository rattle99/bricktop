"""Databricks SDK transport.

Wraps WorkspaceClient with TUI-friendly timeouts: the SDK's default
retry_timeout_seconds of 300s is far too long for an interactive app.
"""

from __future__ import annotations

import itertools
import logging
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from databricks.sdk import WorkspaceClient
from databricks.sdk.core import Config
from databricks.sdk.credentials_provider import CredentialsProvider, DefaultCredentials
from databricks.sdk.errors import InvalidParameterValue, NotFound
from databricks.sdk.service.compute import ListClustersFilterBy
from databricks.sdk.service.jobs import BaseRun, Run, RunOutput

from bricktop.services.databricks import (
    ALL_PURPOSE_SOURCES,
    ClusterEventRow,
    ClusterRow,
    RunRow,
    WarehouseRow,
    cluster_row_from_json,
    to_event_row,
    to_run_row,
    to_warehouse_row,
)
from bricktop.services.run_detail import RunDetail, load_run_detail
from bricktop.services.runs import MAX_RUNS_SCANNED, RunsResult
from bricktop.services.text import printable

log = logging.getLogger(__name__)


class NoBrowserCredentials(DefaultCredentials):
    """The SDK's own choice of sign-in, except the one that opens a browser."""

    def __call__(self, cfg: Config) -> CredentialsProvider:
        # That sign-in opens a browser and waits on a local port for it, which
        # a terminal app cannot do, least of all over ssh.
        if cfg.auth_type == "external-browser":
            # One sentence, so it survives the trimmed error banner.
            raise ValueError(
                "browser sign-in is not supported here, sign in with "
                "`databricks auth login` instead"
            )
        return super().__call__(cfg)


class DatabricksClient:
    """WorkspaceClient wrapper with TUI-friendly defaults."""

    def __init__(
        self,
        host: str | None = None,
        token: str | None = None,
        config_file: Path | None = None,
        profile: str | None = None,
        **_: Any,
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
        else:
            # Without a token the SDK signs in the way the profile or the
            # environment is set up.
            cfg_kwargs["credentials_strategy"] = NoBrowserCredentials()
        if config_file is not None:
            cfg_kwargs["config_file"] = str(config_file)
        if profile:
            cfg_kwargs["profile"] = profile
        self._w = WorkspaceClient(config=Config(**cfg_kwargs))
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

    @property
    def auth_type(self) -> str:
        """The sign-in the SDK settled on, such as "pat" or "databricks-cli"."""
        return self._w.config.auth_type or ""

    def me(self) -> str:
        if self._me_cache is None:
            user = self._w.current_user.me()
            # Compared with creators, which the rows have made printable.
            self._me_cache = printable(user.user_name or "")
        return self._me_cache

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        rows = [cluster_row_from_json(item) for item in self._list_cluster_json()]
        # The request filters by source already; this only guards against a
        # server that does not apply the filter.
        return [r for r in rows if r.raw.cluster_source in ALL_PURPOSE_SOURCES]

    def _list_cluster_json(self) -> Iterator[dict[str, Any]]:
        """Each all-purpose cluster as the JSON dict the clusters API returns.

        Sends what ClustersAPI.list sends, but keeps the JSON: the model that
        method parses each cluster into has no last_activity_time.
        """
        # Sorted, because a set of enums iterates in a different order per run.
        sources = sorted(ALL_PURPOSE_SOURCES, key=lambda s: s.value)
        filter_by = ListClustersFilterBy(cluster_sources=sources)
        query: dict[str, Any] = {"filter_by": filter_by.as_dict()}
        headers = {"Accept": "application/json"}
        workspace_id = self._w.config.workspace_id
        if workspace_id:
            headers["X-Databricks-Org-Id"] = workspace_id
        while True:
            page = self._w.api_client.do(
                "GET", "/api/2.1/clusters/list", query=query, headers=headers
            )
            yield from page.get("clusters", [])
            token = page.get("next_page_token")
            if not token:
                return
            query = {**query, "page_token": token}

    def fetch_warehouses(self) -> list[WarehouseRow]:
        return [to_warehouse_row(w) for w in self._w.warehouses.list()]

    def fetch_active_runs(self) -> RunsResult:
        return RunsResult(*self._scan_runs(active_only=True))

    def fetch_recent_runs(self, window_ms: int) -> RunsResult:
        """The runs started in the last window_ms, in whatever state."""
        now_ms = int(time.time() * 1000)
        return RunsResult(*self._scan_runs(start_time_from=now_ms - window_ms))

    def _scan_runs(self, **query: Any) -> tuple[list[RunRow], bool]:
        """The first MAX_RUNS_SCANNED runs of one query, and whether it was cut off."""
        # limit is the page size here; islice is what bounds the scan.
        runs = self._w.jobs.list_runs(**query, limit=25, expand_tasks=False)
        scanned = list(itertools.islice(runs, MAX_RUNS_SCANNED))
        cut_off = len(scanned) == MAX_RUNS_SCANNED
        if cut_off:
            log.debug("runs scan cut off after %d runs (%s)", MAX_RUNS_SCANNED, query)
        return [to_run_row(r) for r in scanned], cut_off

    def _get_run(self, run_id: int) -> Run | None:
        """One run as the SDK has it; None when the workspace has no such run."""
        try:
            return self._w.jobs.get_run(run_id)
        except (NotFound, InvalidParameterValue):
            return None

    def fetch_run(self, run_id: int) -> RunRow | None:
        """One run by id; None when the workspace has no such run."""
        run = self._get_run(run_id)
        return None if run is None else to_run_row(run)

    def fetch_run_detail(self, run_id: int) -> RunDetail | None:
        """One run with its tasks; None when the workspace has no such run."""
        jobs = self._w.jobs

        def get_output(task_run_id: int) -> RunOutput:
            return jobs.get_run_output(task_run_id)

        def list_job_runs(job_id: int, limit: int) -> Iterator[BaseRun]:
            # limit is the page size here; the loader stops the paging where
            # it cuts the history.
            return jobs.list_runs(job_id=job_id, limit=limit, expand_tasks=False)

        return load_run_detail(run_id, self._get_run, get_output, list_job_runs)

    def fetch_job_runs(self, job_id: int, limit: int) -> list[RunRow]:
        """The latest completed runs of the job, newest first, at most limit."""
        # limit is the page size here, at most 25; islice is what bounds the read.
        runs = self._w.jobs.list_runs(
            job_id=job_id,
            completed_only=True,
            limit=min(limit, 25),
            expand_tasks=False,
        )
        return [to_run_row(r) for r in itertools.islice(runs, limit)]

    def fetch_cluster_events(
        self, cluster_id: str, limit: int = 20
    ) -> list[ClusterEventRow]:
        events: list[ClusterEventRow] = []
        for ev in self._w.clusters.events(cluster_id=cluster_id, limit=limit):
            events.append(to_event_row(ev, cluster_id))
            if len(events) >= limit:
                break
        return events
