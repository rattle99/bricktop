"""Databricks CLI shell-out client.

Spawns the `databricks` binary per call, parses its JSON output, and yields the
same `ClusterRow` / `RunRow` dataclasses as the SDK client. Useful when the
Python SDK cannot reach the workspace but the CLI can (e.g., when network
policy routes traffic by binary identity).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from bricktop.services.databricks import ClusterRow, RunRow

log = logging.getLogger(__name__)

ALL_PURPOSE_SOURCES = {"UI", "API"}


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
        data = self._run("clusters", "list")
        rows = data if isinstance(data, list) else (data or {}).get("clusters", [])
        out: list[ClusterRow] = []
        for c in rows:
            if c.get("cluster_source") not in ALL_PURPOSE_SOURCES:
                continue
            out.append(_dict_to_cluster_row(c))
        return out

    def fetch_my_runs(self, limit: int = 50) -> list[RunRow]:
        me = self.me()
        page_size = min(25, max(1, limit))
        data = self._run("jobs", "list-runs", "--limit", str(page_size))
        runs = data if isinstance(data, list) else (data or {}).get("runs", [])
        out: list[RunRow] = []
        for r in runs:
            # CLI doesn't expose run_as_user_name in list-runs; filter by creator
            if (r.get("creator_user_name") or "") != me:
                continue
            out.append(_dict_to_run_row(r))
            if len(out) >= limit:
                break
        return out

    def fetch_cluster_events(
        self, cluster_id: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        data = self._run("clusters", "events", cluster_id, "--limit", str(limit))
        rows = data if isinstance(data, list) else (data or {}).get("events", [])
        return [
            {
                "timestamp_ms": int(e.get("timestamp") or 0),
                "type": str(e.get("type") or ""),
                "details": str(e.get("details") or ""),
                "cluster_id": cluster_id,
            }
            for e in rows[:limit]
        ]


def _dict_to_cluster_row(c: dict[str, Any]) -> ClusterRow:
    autoscale = c.get("autoscale") or {}
    executors = c.get("executors") if not c.get("is_single_node") else None
    current_workers = len(executors) if executors else int(c.get("num_workers") or 0)
    return ClusterRow(
        cluster_id=str(c.get("cluster_id") or ""),
        name=str(c.get("cluster_name") or "(unnamed)"),
        state=str(c.get("state") or "UNKNOWN"),
        workers=current_workers,
        min_workers=autoscale.get("min_workers"),
        max_workers=autoscale.get("max_workers"),
        dbr=str(c.get("spark_version") or ""),
        node_type=str(c.get("node_type_id") or ""),
        creator=str(c.get("creator_user_name") or ""),
        start_time_ms=c.get("start_time"),
        last_restarted_ms=c.get("last_restarted_time"),
        last_activity_ms=c.get("last_activity_time"),
        source=str(c.get("cluster_source") or "UNKNOWN"),
        raw=c,
    )


def _dict_to_run_row(r: dict[str, Any]) -> RunRow:
    state = r.get("state") or {}
    cluster_instance = r.get("cluster_instance") or {}
    return RunRow(
        run_id=int(r.get("run_id") or 0),
        job_id=r.get("job_id"),
        run_name=str(r.get("run_name") or ""),
        job_name=str(r.get("run_name") or ""),
        lifecycle_state=str(state.get("life_cycle_state") or ""),
        result_state=str(state.get("result_state") or ""),
        start_time_ms=r.get("start_time"),
        end_time_ms=r.get("end_time"),
        setup_ms=int(r.get("setup_duration") or 0),
        execution_ms=int(r.get("execution_duration") or 0),
        cleanup_ms=int(r.get("cleanup_duration") or 0),
        cluster_id=cluster_instance.get("cluster_id"),
        trigger=str(r.get("trigger") or ""),
        run_page_url=str(r.get("run_page_url") or ""),
        creator=str(r.get("creator_user_name") or ""),
        raw=r,
    )


def is_cli_available(cli_path: str = "databricks") -> bool:
    return shutil.which(cli_path) is not None
