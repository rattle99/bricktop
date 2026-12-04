"""Smoke test the Textual app against a stub Databricks client."""

from __future__ import annotations

import dataclasses
import time
import tomllib

import pytest
from textual.widgets import DataTable, RichLog, Static

from bricktop import config as cfg
from bricktop import paths
from bricktop.app import BricktopApp
from bricktop.services.databricks import ClusterEventRow, ClusterRow, RunRow
from bricktop.widgets.header_bar import HeaderBar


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

    def fetch_cluster_events(  # noqa: ARG002
        self, cluster_id: str, limit: int = 20
    ) -> list[ClusterEventRow]:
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


@pytest.mark.asyncio
async def test_setup_failure_shows_banner_and_r_retries(caplog):
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    attempts: list[object] = []

    def factory(on_transport_change=None):
        attempts.append(on_transport_change)
        if len(attempts) == 1:
            raise ValueError("default auth: cannot configure default credentials")
        return StubClient()

    app = BricktopApp(config=config, client_factory=factory)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        banner = app.query_one("#error-banner", Static)
        table = app.query_one("#clusters-table", DataTable)
        assert app.is_running and app.return_code is None
        assert app.last_error == (
            "setup: default auth: cannot configure default credentials"
        )
        assert banner.has_class("visible")
        assert str(banner.visual).startswith("! setup: default auth: cannot")
        assert app.query_one(HeaderBar).workspace_host == "https://dbc.example"
        assert table.row_count == 0
        assert len(attempts) == 1
        failures = [
            r for r in caplog.records if r.getMessage() == "client setup failed"
        ]
        assert len(failures) == 1 and failures[0].exc_info is not None

        await pilot.press("r")
        for _ in range(50):
            await pilot.pause(0.1)
            if table.row_count:
                break
        assert len(attempts) == 2
        assert all(callable(cb) for cb in attempts)
        assert table.row_count == 2
        assert app.last_error == ""
        assert not banner.has_class("visible")


@pytest.mark.asyncio
async def test_setup_failure_again_on_retry_keeps_the_app_up():
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    attempts: list[int] = []

    def factory(on_transport_change=None):  # noqa: ARG001
        attempts.append(len(attempts) + 1)
        raise RuntimeError(f"attempt {attempts[-1]} failed")

    app = BricktopApp(config=config, client_factory=factory)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        assert app.last_error == "setup: attempt 1 failed"
        await pilot.press("r")
        await pilot.pause(0.3)
        assert attempts == [1, 2]
        assert app.is_running and app.return_code is None
        assert app.last_error == "setup: attempt 2 failed"


class HostStubClient(StubClient):
    def __init__(self, host: str) -> None:
        super().__init__()
        self._host = host

    @property
    def host(self) -> str:
        return self._host


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("client_host", "shown", "is_prod"),
    [
        ("https://dbc-b.example", "https://dbc-b.example", True),
        # A client that reports no host leaves the configured one in place.
        ("", "https://dbc-a.example", False),
    ],
)
async def test_header_host_comes_from_the_client(client_host, shown, is_prod):
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc-a.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60, prod_host_patterns=["dbc-b"]),
    )
    app = BricktopApp(
        config=config, client_factory=lambda **_: HostStubClient(client_host)
    )
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.3)
        header = app.query_one(HeaderBar)
        assert header.workspace_host == shown
        assert header.is_prod is is_prod
        assert app.sub_title == shown
        app._apply_transport_change("cli")
        assert app.sub_title == f"{shown} (cli)"


class TransportStubClient(StubClient):
    def __init__(self, active_transport: str) -> None:
        super().__init__()
        self.active_transport = active_transport


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("transport", "sub_title", "toast_shown"),
    [
        ("cli", "https://dbc.example (cli)", True),
        ("sdk", "https://dbc.example", False),
    ],
)
async def test_client_that_starts_on_cli_shows_the_transport(
    transport, sub_title, toast_shown
):
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    app = BricktopApp(
        config=config, client_factory=lambda **_: TransportStubClient(transport)
    )
    # run_test leaves the toast rack out unless notifications are requested.
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await pilot.pause(0.3)
        toasts = [str(toast.render()) for toast in app.query("Toast")]
        assert app.sub_title == sub_title
        assert any("Active transport: cli" in t for t in toasts) is toast_shown


class EventsStubClient(StubClient):
    def fetch_cluster_events(  # noqa: ARG002
        self, cluster_id: str, limit: int = 20
    ) -> list[ClusterEventRow]:
        return [
            ClusterEventRow(
                timestamp_ms=1_700_000_000_000,
                type="RESIZING",
                details="AUTOSCALE, workers 2->4",
                cluster_id=cluster_id,
            ),
            ClusterEventRow(
                timestamp_ms=1_700_000_100_000,
                type="RUNNING",
                details="",
                cluster_id=cluster_id,
            ),
        ]


@pytest.mark.asyncio
async def test_activity_line_for_a_cluster_event_is_type_then_details():
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    app = BricktopApp(config=config, client_factory=EventsStubClient)
    async with app.run_test(size=(140, 40)) as pilot:
        table = app.query_one("#clusters-table", DataTable)
        for _ in range(50):
            await pilot.pause(0.1)
            if table.row_count:
                break
        # Events are fetched only while the Activity tab is showing, and only
        # for clusters already known to be running.
        await pilot.press("4")
        await pilot.press("r")
        log = app.query_one("#activity-log", RichLog)
        marker = "[CLUSTER] 0512-abc  "
        summaries: list[str] = []
        for _ in range(50):
            await pilot.pause(0.1)
            summaries = [
                line.text.split(marker, 1)[1]
                for line in log.lines
                if marker in line.text
            ]
            if len(summaries) >= 3:
                break
        # The first line is the app's own note from the cluster fetch.
        assert summaries == [
            "first seen as RUNNING",
            "RESIZING AUTOSCALE, workers 2->4",
            "RUNNING",
        ]


class StateChangeStubClient(StubClient):
    """Reports the running sample cluster and the run in whatever state is set."""

    def __init__(self) -> None:
        super().__init__()
        self.cluster_state = "RUNNING"
        self.run_state = "RUNNING"

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        running, terminated = _sample_clusters()
        return [dataclasses.replace(running, state=self.cluster_state), terminated]

    def fetch_my_runs(self, limit: int = 50) -> list[RunRow]:  # noqa: ARG002
        (run,) = _sample_runs()
        return [dataclasses.replace(run, lifecycle_state=self.run_state)]


@pytest.mark.asyncio
async def test_activity_lines_for_state_changes_between_two_refreshes():
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    client = StateChangeStubClient()
    app = BricktopApp(config=config, client_factory=lambda **_: client)
    async with app.run_test(size=(140, 40)) as pilot:
        clusters = app.query_one("#clusters-table", DataTable)
        jobs = app.query_one("#jobs-table", DataTable)
        # Both first fetches must land before the stub changes its states.
        for _ in range(50):
            await pilot.pause(0.1)
            if clusters.row_count and jobs.row_count:
                break
        # The log on the Activity tab holds its lines back until it is shown.
        await pilot.press("4")
        client.cluster_state = "TERMINATING"
        client.run_state = "TERMINATED"
        await pilot.press("r")
        log = app.query_one("#activity #activity-log", RichLog)
        lines: list[str] = []
        for _ in range(50):
            await pilot.pause(0.1)
            # Drop the leading "HH:MM:SS " stamp.
            lines = [line.text[9:] for line in log.lines]
            if len(lines) >= 4:
                break
        # The terminated cluster is new as well, but not worth a line.
        assert len(lines) == 4
        assert [line for line in lines if line.startswith("[CLUSTER]")] == [
            "[CLUSTER] 0512-abc  first seen as RUNNING",
            "[CLUSTER] 0512-abc  RUNNING -> TERMINATING",
        ]
        assert [line for line in lines if line.startswith("[RUN]")] == [
            "[RUN] run 884213  first seen as RUNNING",
            "[RUN] run 884213  RUNNING -> TERMINATED",
        ]


class ManyClustersStubClient(StubClient):
    """A terminated cluster, then twelve running ones; records event requests."""

    def __init__(self) -> None:
        super().__init__()
        self.event_requests: list[str] = []

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        running, terminated = _sample_clusters()
        return [terminated] + [
            dataclasses.replace(
                running, cluster_id=f"0512-{n:02d}", name=f"eng-{n:02d}"
            )
            for n in range(12)
        ]

    def fetch_cluster_events(  # noqa: ARG002
        self, cluster_id: str, limit: int = 20
    ) -> list[ClusterEventRow]:
        self.event_requests.append(cluster_id)
        return []


@pytest.mark.asyncio
async def test_events_are_fetched_for_the_first_ten_running_clusters():
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    client = ManyClustersStubClient()
    app = BricktopApp(config=config, client_factory=lambda **_: client)
    async with app.run_test(size=(140, 40)) as pilot:
        table = app.query_one("#clusters-table", DataTable)
        for _ in range(50):
            await pilot.pause(0.1)
            if table.row_count:
                break
        assert client.event_requests == []
        await pilot.press("4")
        await pilot.press("r")
        for _ in range(50):
            await pilot.pause(0.1)
            if len(client.event_requests) >= 10:
                break
        # One more pause, so a request past the cap would have landed too.
        await pilot.pause(0.2)
        assert client.event_requests == [f"0512-{n:02d}" for n in range(10)]
