"""Auto-fallback transport: try SDK first, fall back to the `databricks` CLI.

The first call that fails on the SDK switches the active transport for the
rest of the session. Subsequent calls go straight to the CLI without
re-trying the SDK.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from bricktop.services.cli import (
    CliDatabricksClient,
    CliNotFoundError,
    is_cli_available,
)
from bricktop.services.databricks import ClusterRow, DatabricksClient, RunRow

log = logging.getLogger(__name__)

TransportChangedCb = Callable[[str], None]


class AutoFallbackClient:
    """SDK-first client that switches to CLI on first failure, then sticks."""

    def __init__(
        self,
        host: str | None = None,
        token: str | None = None,
        config_file: Path | None = None,
        profile: str | None = None,
        on_transport_change: TransportChangedCb | None = None,
    ) -> None:
        self._init_args = {
            "host": host,
            "token": token,
            "config_file": config_file,
            "profile": profile,
        }
        sdk = DatabricksClient(**self._init_args)
        self._sdk: DatabricksClient | None = sdk
        self._cli: CliDatabricksClient | None = None
        self._active_name = "sdk"
        self._on_change = on_transport_change
        self._host_cache = host or sdk.host
        self._switch_lock = threading.Lock()

    @property
    def host(self) -> str:
        active = self._active
        return active.host if active is not None else (self._host_cache or "")

    @property
    def active_transport(self) -> str:
        return self._active_name

    @property
    def _active(self) -> DatabricksClient | CliDatabricksClient | None:
        return self._sdk if self._active_name == "sdk" else self._cli

    def _switch_to_cli(self, reason: BaseException) -> None:
        if not is_cli_available():
            raise CliNotFoundError(
                "SDK call failed and `databricks` CLI is not installed for fallback. "
                f"original error: {reason}"
            ) from reason
        log.warning("SDK call failed; switching to CLI transport. reason=%s", reason)
        self._cli = CliDatabricksClient(**self._init_args)
        self._active_name = "cli"
        if self._on_change is not None:
            try:
                self._on_change(self._active_name)
            except Exception:  # noqa: BLE001
                log.exception("transport-change callback raised")

    def _call(self, method_name: str, /, *args: Any, **kwargs: Any) -> Any:
        attempted = self._active_name
        active = self._active
        assert active is not None
        try:
            return getattr(active, method_name)(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            # If we hit a failure on the SDK, switch (atomically) and retry once
            # with the CLI. If multiple workers race and one already switched, we
            # still retry — we don't re-raise the SDK error just because someone
            # else flipped the active client.
            if attempted != "sdk":
                raise
            with self._switch_lock:
                if self._active_name == "sdk":
                    self._switch_to_cli(exc)
            active = self._active
            assert active is not None
            return getattr(active, method_name)(*args, **kwargs)

    # --- public surface (mirror of DatabricksClient/CliDatabricksClient) ---

    def me(self) -> str:
        return self._call("me")

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        return self._call("fetch_all_purpose_clusters")

    def fetch_my_runs(self, limit: int = 50) -> list[RunRow]:
        return self._call("fetch_my_runs", limit)

    def fetch_cluster_events(
        self, cluster_id: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        return self._call("fetch_cluster_events", cluster_id, limit)
