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

from databricks.sdk.service.compute import ClusterEvent
from databricks.sdk.service.jobs import BaseRun

from bricktop.services.databricks import (
    ALL_PURPOSE_SOURCES,
    ClusterEventRow,
    ClusterRow,
    RunRow,
    cluster_row_from_json,
    to_event_row,
    to_run_row,
)
from bricktop.services.runs import (
    MAX_RUNS_SCANNED,
    RUN_WINDOW_MS,
    RunTracker,
    merge_runs,
)

log = logging.getLogger(__name__)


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
        self._run_tracker = RunTracker()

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
            self._me_cache = (data or {}).get("userName") or ""
        return self._me_cache or ""

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        # Sorted, because a set of enums iterates in a different order per run.
        sources = ",".join(sorted(s.value for s in ALL_PURPOSE_SOURCES))
        data = self._run("clusters", "list", "--cluster-sources", sources)
        items = data if isinstance(data, list) else (data or {}).get("clusters", [])
        rows = [cluster_row_from_json(item) for item in items]
        # The CLI is asked to filter by source already; this only guards
        # against an answer that was not filtered.
        return [r for r in rows if r.raw.cluster_source in ALL_PURPOSE_SOURCES]

    def fetch_my_runs(self) -> list[RunRow]:
        now_ms = int(time.time() * 1000)
        since = str(now_ms - RUN_WINDOW_MS)
        active = self._scan_my_runs("--active-only")
        window = self._scan_my_runs("--start-time-from", since)
        rows = merge_runs(window, active)
        return self._run_tracker.settle(rows, self._fetch_run, now_ms)

    def _scan_my_runs(self, *query: str) -> list[RunRow]:
        """The current user's runs among the first MAX_RUNS_SCANNED of one query."""
        me = self.me()
        # The CLI's --limit caps the whole result; it is not the page size.
        cap = str(MAX_RUNS_SCANNED)
        data = self._run("jobs", "list-runs", *query, "--limit", cap)
        runs = data if isinstance(data, list) else (data or {}).get("runs", [])
        scanned = [BaseRun.from_dict(item) for item in runs[:MAX_RUNS_SCANNED]]
        if len(scanned) == MAX_RUNS_SCANNED:
            log.debug(
                "runs scan cut off after %d runs (%s)",
                MAX_RUNS_SCANNED,
                " ".join(query),
            )
        return [to_run_row(r) for r in scanned if (r.creator_user_name or "") == me]

    def _fetch_run(self, run_id: int) -> RunRow | None:
        """One run by id, for the tracker to follow a run that left both lists."""
        data = self._run("jobs", "get-run", str(run_id))
        return to_run_row(BaseRun.from_dict(data)) if data else None

    def fetch_cluster_events(
        self, cluster_id: str, limit: int = 20
    ) -> list[ClusterEventRow]:
        data = self._run("clusters", "events", cluster_id, "--limit", str(limit))
        rows = data if isinstance(data, list) else (data or {}).get("events", [])
        return [
            to_event_row(ClusterEvent.from_dict(e), cluster_id) for e in rows[:limit]
        ]


def is_cli_available(cli_path: str = "databricks") -> bool:
    return shutil.which(cli_path) is not None
