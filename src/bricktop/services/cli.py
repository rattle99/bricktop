"""Databricks CLI shell-out client.

Spawns the `databricks` binary per call and parses its JSON output into the
SDK's own dataclasses, so the rows come from the same mappers as on the SDK
transport. Useful when the Python SDK cannot reach the workspace but the CLI
can (e.g., when network policy routes traffic by binary identity).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from databricks.sdk.service.compute import ClusterEvent
from databricks.sdk.service.jobs import BaseRun, Run, RunOutput
from databricks.sdk.service.sql import EndpointInfo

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

CLUSTER_PAGE_SIZE = 100
# A guard against a server that keeps naming a next page.
MAX_CLUSTER_PAGES = 20


def _listed(data: Any, key: str) -> list[Any]:
    """The list the CLI printed: bare, or in an object under key."""
    return data if isinstance(data, list) else (data or {}).get(key, [])


class CliNotFoundError(RuntimeError):
    pass


class CliCallError(RuntimeError):
    def __init__(self, args: list[str], stderr: str, returncode: int) -> None:
        super().__init__(
            f"databricks {' '.join(args)} exited {returncode}: {stderr.strip()[:300]}"
        )
        self.args_ = args
        self.stderr = stderr
        self.returncode = returncode


class CliDatabricksClient:
    """Shells out to the `databricks` CLI; returns the same dataclasses as the SDK client."""

    def __init__(
        self,
        host: str | None = None,
        token: str | None = None,
        config_file: Path | None = None,
        profile: str | None = None,
        cli_path: str | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self._cli = cli_path or shutil.which("databricks") or "databricks"
        self._timeout = timeout_seconds
        self._env = {**os.environ}
        self._extra_args: list[str] = []
        if profile:
            # The CLI lets DATABRICKS_* variables override the profile file, so
            # an explicit profile only wins when the child sees none of them.
            self._env = {
                name: value
                for name, value in self._env.items()
                if not name.startswith("DATABRICKS_")
            }
            self._extra_args.extend(["--profile", profile])
        else:
            if host:
                self._env["DATABRICKS_HOST"] = host
            if token:
                self._env["DATABRICKS_TOKEN"] = token
        if config_file is not None:
            self._env["DATABRICKS_CONFIG_FILE"] = str(config_file)
        self._me_cache: str | None = None
        self._host_cache: str | None = host
        self._raw_cluster_list = True

    @property
    def host(self) -> str:
        return self._host_cache or self._env.get("DATABRICKS_HOST", "")

    def _run(self, *args: str) -> Any:
        cmd = [self._cli, *args, "--output", "json", *self._extra_args]
        try:
            result = subprocess.run(  # noqa: S603
                cmd,
                capture_output=True,
                env=self._env,
                timeout=self._timeout,
                text=True,
                check=False,
            )
        except FileNotFoundError as exc:
            raise CliNotFoundError(
                f"databricks CLI not found at {self._cli!r}"
            ) from exc
        if result.returncode != 0:
            raise CliCallError(list(args), result.stderr, result.returncode)
        out = result.stdout.strip()
        return json.loads(out) if out else None

    def me(self) -> str:
        if self._me_cache is None:
            data = self._run("current-user", "me")
            # Compared with creators, which the rows have made printable.
            self._me_cache = printable((data or {}).get("userName") or "")
        return self._me_cache or ""

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        # Sorted, because a set of enums iterates in a different order per run.
        sources = sorted(s.value for s in ALL_PURPOSE_SOURCES)
        if self._raw_cluster_list:
            try:
                items = self._list_cluster_json(sources)
            except CliCallError as exc:
                # Only switch once the typed listing answers: when both fail,
                # the workspace is the likelier cause, not the CLI.
                items = self._list_typed_cluster_json(sources)
                self._raw_cluster_list = False
                log.warning(
                    "`databricks api get` failed; listing clusters without idle "
                    "time for this session. reason=%s",
                    exc,
                )
        else:
            items = self._list_typed_cluster_json(sources)
        rows = [cluster_row_from_json(item) for item in items]
        # The CLI is asked to filter by source already; this only guards
        # against an answer that was not filtered.
        return [r for r in rows if r.raw.cluster_source in ALL_PURPOSE_SOURCES]

    def _list_cluster_json(self, sources: list[str]) -> list[dict[str, Any]]:
        """Each cluster as the clusters API returns it, through `api get`.

        `clusters list` prints only the fields of the CLI's own model, which
        has no last_activity_time; the raw response keeps it.
        """
        query: list[tuple[str, str | int]] = [
            ("filter_by.cluster_sources", s) for s in sources
        ]
        query.append(("page_size", CLUSTER_PAGE_SIZE))
        items: list[dict[str, Any]] = []
        token = ""
        for _ in range(MAX_CLUSTER_PAGES):
            params = [*query, ("page_token", token)] if token else query
            path = f"/api/2.1/clusters/list?{urlencode(params)}"
            page = self._run("api", "get", path) or {}
            items.extend(page.get("clusters", []))
            token = page.get("next_page_token") or ""
            if not token:
                break
        return items

    def _list_typed_cluster_json(self, sources: list[str]) -> list[dict[str, Any]]:
        """Each cluster as `clusters list` prints it, without last_activity_time."""
        data = self._run("clusters", "list", "--cluster-sources", ",".join(sources))
        return _listed(data, "clusters")

    def fetch_warehouses(self) -> list[WarehouseRow]:
        data = self._run("warehouses", "list")
        return [
            to_warehouse_row(EndpointInfo.from_dict(item))
            for item in _listed(data, "warehouses")
        ]

    def fetch_active_runs(self) -> RunsResult:
        return RunsResult(*self._scan_runs("--active-only"))

    def fetch_recent_runs(self, window_ms: int) -> RunsResult:
        """The runs started in the last window_ms, in whatever state."""
        now_ms = int(time.time() * 1000)
        since = str(now_ms - window_ms)
        return RunsResult(*self._scan_runs("--start-time-from", since))

    def _scan_runs(self, *query: str) -> tuple[list[RunRow], bool]:
        """The first MAX_RUNS_SCANNED runs of one query, and whether it was cut off."""
        # The CLI's --limit caps the whole result; it is not the page size.
        cap = str(MAX_RUNS_SCANNED)
        data = self._run("jobs", "list-runs", *query, "--limit", cap)
        runs = _listed(data, "runs")
        scanned = [BaseRun.from_dict(item) for item in runs[:MAX_RUNS_SCANNED]]
        cut_off = len(scanned) == MAX_RUNS_SCANNED
        if cut_off:
            log.debug(
                "runs scan cut off after %d runs (%s)",
                MAX_RUNS_SCANNED,
                " ".join(query),
            )
        return [to_run_row(r) for r in scanned], cut_off

    def fetch_run(self, run_id: int) -> RunRow | None:
        """One run by id; None when the CLI prints nothing for it."""
        data = self._run("jobs", "get-run", str(run_id))
        return to_run_row(BaseRun.from_dict(data)) if data else None

    def fetch_run_detail(self, run_id: int) -> RunDetail | None:
        """One run with its tasks; None when the CLI prints nothing for it."""

        def get_run(run_id: int) -> Run | None:
            # One page: the first 100 tasks, and a token when there are more.
            data = self._run("jobs", "get-run", str(run_id))
            return Run.from_dict(data) if data else None

        def get_output(task_run_id: int) -> RunOutput:
            data = self._run("jobs", "get-run-output", str(task_run_id))
            return RunOutput.from_dict(data or {})

        def list_job_runs(job_id: int, limit: int) -> list[BaseRun]:
            # The CLI's --limit caps the whole result; it is not the page size.
            data = self._run(
                "jobs", "list-runs", "--job-id", str(job_id), "--limit", str(limit)
            )
            return [BaseRun.from_dict(item) for item in _listed(data, "runs")]

        return load_run_detail(run_id, get_run, get_output, list_job_runs)

    def fetch_job_runs(self, job_id: int, limit: int) -> list[RunRow]:
        """The latest completed runs of the job, newest first, at most limit."""
        # The CLI's --limit caps the whole result; it is not the page size.
        data = self._run(
            "jobs",
            "list-runs",
            "--job-id",
            str(job_id),
            "--completed-only",
            "--limit",
            str(limit),
        )
        return [
            to_run_row(BaseRun.from_dict(item))
            for item in _listed(data, "runs")[:limit]
        ]

    def fetch_cluster_events(
        self, cluster_id: str, limit: int = 20
    ) -> list[ClusterEventRow]:
        data = self._run("clusters", "events", cluster_id, "--limit", str(limit))
        return [
            to_event_row(ClusterEvent.from_dict(e), cluster_id)
            for e in _listed(data, "events")[:limit]
        ]


def is_cli_available(cli_path: str = "databricks") -> bool:
    return shutil.which(cli_path) is not None
