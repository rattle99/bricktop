"""Smoke test the Textual app against a stub Databricks client."""

from __future__ import annotations

import time
import tomllib

import pytest

from bricktop import config as cfg
from bricktop import paths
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


async def _press_then_quit(app: BricktopApp, *keys: str) -> None:
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.2)
        for key in keys:
            await pilot.press(key)
            await pilot.pause(0.1)
        await pilot.press("q")


@pytest.mark.asyncio
async def test_quit_saves_ui_only_and_never_credentials(tmp_path):
    path = tmp_path / "alt" / "config.toml"
    # Credentials as resolved from env vars: nothing on disk holds them yet.
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="token-from-env"),
        ui=cfg.UiCfg(refresh_seconds=10),
    )
    app = BricktopApp(config=config, client_factory=StubClient, config_path=path)
    await _press_then_quit(app, "plus")

    text = path.read_text(encoding="utf-8")
    assert tomllib.loads(text) == {
        "ui": {"refresh_seconds": 11, "prod_host_patterns": []}
    }
    assert "dbc.example" not in text
    assert "token-from-env" not in text
    assert not paths.CONFIG_FILE.exists()


@pytest.mark.asyncio
async def test_quit_keeps_stored_workspace_and_unknown_sections(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[workspace]\nhost = "https://dbc-a.example"\ntoken = "token-a"\n\n'
        '[ui]\nrefresh_seconds = 10\nprod_host_patterns = ["prod"]\n'
        'theme = "nord"\n\n'
        '[plugins]\nenabled = true\n\n[plugins.colors]\naccent = "red"\n',
        encoding="utf-8",
    )
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc-b.example", token="token-b"),
        ui=cfg.UiCfg(refresh_seconds=10, prod_host_patterns=["prod"]),
    )
    app = BricktopApp(config=config, client_factory=StubClient, config_path=path)
    await _press_then_quit(app, "plus", "plus")

    text = path.read_text(encoding="utf-8")
    assert tomllib.loads(text) == {
        "workspace": {"host": "https://dbc-a.example", "token": "token-a"},
        "ui": {"refresh_seconds": 12, "prod_host_patterns": ["prod"], "theme": "nord"},
        "plugins": {"enabled": True, "colors": {"accent": "red"}},
    }
    assert "dbc-b.example" not in text
    assert "token-b" not in text


@pytest.mark.asyncio
async def test_quit_without_changes_leaves_file_untouched(tmp_path):
    path = tmp_path / "config.toml"
    # A rewrite would drop the comment and reorder the keys.
    original = (
        "# edited by hand\n"
        '[workspace]\ntoken = "token-a"\nhost = "https://dbc-a.example"\n\n'
        "[ui]\nprod_host_patterns = []\nrefresh_seconds = 10\n"
    )
    path.write_text(original, encoding="utf-8")
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc-b.example", token="token-b"),
        ui=cfg.UiCfg(refresh_seconds=10),
    )
    app = BricktopApp(config=config, client_factory=StubClient, config_path=path)
    await _press_then_quit(app)

    assert path.read_text(encoding="utf-8") == original


@pytest.mark.asyncio
async def test_quit_with_default_ui_creates_no_file(tmp_path):
    path = tmp_path / "config.toml"
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="token-from-env")
    )
    app = BricktopApp(config=config, client_factory=StubClient, config_path=path)
    await _press_then_quit(app)

    assert not path.exists()


@pytest.mark.asyncio
async def test_quit_does_not_overwrite_invalid_toml(tmp_path, caplog):
    path = tmp_path / "config.toml"
    original = '[workspace\nhost = "https://dbc-a.example"\n'
    path.write_text(original, encoding="utf-8")
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="token-from-env"),
        ui=cfg.UiCfg(refresh_seconds=10),
    )
    app = BricktopApp(config=config, client_factory=StubClient, config_path=path)
    await _press_then_quit(app, "plus")

    assert path.read_text(encoding="utf-8") == original
    assert "not valid TOML" in caplog.text
