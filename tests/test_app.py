"""Smoke test the Textual app against a stub Databricks client."""

from __future__ import annotations

import time

import pytest

from bricktop import config as cfg
from bricktop.app import BricktopApp
from bricktop.services.databricks import ClusterRow, RunRow


def _sample_clusters() -> list[ClusterRow]:
    now_ms = int(time.time() * 1000)
    return [
        ClusterRow(
            cluster_id="0512-abc",
            name="eng-shared",
            state="RUNNING",
            workers=8,
            min_workers=2,
            max_workers=16,
            dbr="14.3.x-scala2.12",
            node_type="i3.xlarge",
            creator="me@example.com",
            start_time_ms=now_ms - 4 * 3600 * 1000,
            last_restarted_ms=now_ms - 4 * 3600 * 1000,
            last_activity_ms=now_ms - 60_000,
            source="UI",
            raw=None,
        ),
        ClusterRow(
            cluster_id="0512-def",
            name="ml-train",
            state="TERMINATED",
            workers=0,
            min_workers=None,
            max_workers=None,
            dbr="14.3.x-ml",
            node_type="i3.2xlarge",
            creator="me@example.com",
            start_time_ms=None,
            last_restarted_ms=None,
            last_activity_ms=now_ms - 60 * 60 * 1000,
            source="UI",
            raw=None,
        ),
    ]


def _sample_runs() -> list[RunRow]:
    now_ms = int(time.time() * 1000)
    return [
        RunRow(
            run_id=884213,
            job_id=42,
            run_name="nightly-etl",
            job_name="nightly-etl",
            lifecycle_state="RUNNING",
            result_state="",
            start_time_ms=now_ms - 34 * 60 * 1000,
            end_time_ms=None,
            setup_ms=12_000,
            execution_ms=2_000_000,
            cleanup_ms=0,
            cluster_id="0512-abc",
            trigger="PERIODIC",
            run_page_url="https://dbc.example/#job/42/run/884213",
            creator="me@example.com",
            raw=None,
        ),
    ]


class StubClient:
    def __init__(self, **kwargs) -> None:  # noqa: D401, ARG002
        self._me = "me@example.com"

    @property
    def host(self) -> str:
        return "https://dbc.example"

    def me(self) -> str:
        return self._me

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        return _sample_clusters()

    def fetch_my_runs(self, limit: int = 50) -> list[RunRow]:  # noqa: ARG002
        return _sample_runs()

    def fetch_cluster_events(self, cluster_id, limit: int = 20):  # noqa: ANN001, ARG002
        return []


@pytest.mark.asyncio
async def test_app_populates_data_tables():
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=2),
    )
    app = BricktopApp(config=config, client_factory=StubClient)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.5)
        # Workers run in threads; pause again to give them time to land.
        for _ in range(20):
            await pilot.pause(0.1)
            tables = list(app.query("DataTable"))
            if any(t.row_count > 0 for t in tables):
                break
        # At least the Clusters table should have rows after a refresh tick.
        from bricktop.widgets.clusters_pane import ClustersPane

        clusters_pane = app.query_one(ClustersPane)
        cluster_table = clusters_pane.query_one("#clusters-table")
        assert cluster_table.row_count >= 2


@pytest.mark.asyncio
async def test_refresh_interval_bump_persists():
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=10),
    )
    app = BricktopApp(config=config, client_factory=StubClient)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.2)
        await pilot.press("plus")
        await pilot.pause(0.1)
        await pilot.press("plus")
        await pilot.pause(0.1)
        assert app.refresh_seconds == 12


@pytest.mark.asyncio
async def test_freeze_toggle_pauses_ticks():
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=2),
    )
    app = BricktopApp(config=config, client_factory=StubClient)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.2)
        assert app.paused is False
        await pilot.press("f")
        await pilot.pause(0.1)
        assert app.paused is True
        await pilot.press("f")
        await pilot.pause(0.1)
        assert app.paused is False
