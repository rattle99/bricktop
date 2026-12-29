"""The client interface the app relies on, whichever transport is behind it."""

from __future__ import annotations

from typing import Protocol

from bricktop.services.databricks import (
    ClusterEventRow,
    ClusterRow,
    RunRow,
    WarehouseRow,
)
from bricktop.services.run_detail import RunDetail
from bricktop.services.runs import RunsResult


class Client(Protocol):
    """What the SDK, CLI and auto-fallback clients have in common."""

    @property
    def host(self) -> str: ...

    def me(self) -> str: ...

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]: ...

    def fetch_warehouses(self) -> list[WarehouseRow]: ...

    def fetch_active_runs(self) -> RunsResult: ...

    def fetch_recent_runs(self, window_ms: int) -> RunsResult: ...

    def fetch_run(self, run_id: int) -> RunRow | None: ...

    def fetch_run_detail(self, run_id: int) -> RunDetail | None: ...

    def fetch_job_runs(self, job_id: int, limit: int) -> list[RunRow]: ...

    def fetch_cluster_events(
        self, cluster_id: str, limit: int = 20
    ) -> list[ClusterEventRow]: ...
