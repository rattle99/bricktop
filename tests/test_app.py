"""Smoke test the Textual app against a stub Databricks client."""

from __future__ import annotations

import asyncio
import dataclasses
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Callable

import pytest
import pytest_asyncio
from textual.widgets import DataTable, Input, RichLog, Static, Tab, TabbedContent

from bricktop import config as cfg
from bricktop import paths
from bricktop.app import BricktopApp
from bricktop.screens.help import HELP_BODY
from bricktop.services.databricks import ClusterEventRow, ClusterRow, RunRow
from bricktop.services.runs import RunsResult
from bricktop.widgets.clusters_pane import ClustersPane
from bricktop.widgets.header_bar import HeaderBar, host_forms
from bricktop.widgets.runs_pane import RunsPane
from bricktop.widgets.stat_cards import StatCard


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

    def fetch_runs(self) -> RunsResult:
        return RunsResult(_sample_runs())

    def fetch_run(self, run_id: int) -> RunRow | None:  # noqa: ARG002
        return None

    def fetch_cluster_events(  # noqa: ARG002
        self, cluster_id: str, limit: int = 20
    ) -> list[ClusterEventRow]:
        return []


async def _eventually(condition: Callable[[], object], timeout: float = 5.0) -> None:
    """Let the app run until condition holds; fail if it never does."""
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out waiting for the app"
        await asyncio.sleep(0.01)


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
async def test_key_3_opens_the_tab_called_runs():
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    app = BricktopApp(config=config, client_factory=StubClient)
    async with app.run_test(size=(140, 40)) as pilot:
        tabs = app.query_one(TabbedContent)
        labels = [tab.label_text for tab in tabs.query(Tab)]
        assert labels == ["Dashboard", "Clusters", "Runs", "Activity"]
        assert app.active_bindings["3"].binding.description == "Runs"

        await pilot.press("3")
        await _eventually(lambda: tabs.active == "tab-runs")
        assert tabs.active_pane.query_one(RunsPane).id == "runs"
    assert "Dashboard / Clusters / Runs / Activity" in HELP_BODY


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tab_key", "pane_type"), [("2", ClustersPane), ("3", RunsPane)]
)
async def test_slash_focuses_the_filter_of_the_tab_and_keys_are_typed_into_it(
    tab_key: str, pane_type: type[ClustersPane | RunsPane]
):
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    app = BricktopApp(config=config, client_factory=StubClient)
    async with app.run_test(size=(140, 40)) as pilot:
        tabs = app.query_one(TabbedContent)
        await pilot.press(tab_key)
        active = tabs.active
        # The tab comes up with the focus on its table.
        table = app.query_one(pane_type).query_one(DataTable)
        await _eventually(lambda: app.focused is table)
        await pilot.press("slash", "q", "1")
        box = app.query_one(pane_type).query_one(Input)
        assert app.focused is box
        assert box.value == "q1"
        assert tabs.active == active
        assert app.return_code is None
        await pilot.press("enter", "4")
        assert tabs.active == "tab-activity"
        await pilot.press(tab_key)
        assert tabs.active == active
        assert box.display
        assert box.value == "q1"


@pytest.mark.asyncio
@pytest.mark.parametrize("tab_key", ["1", "4"])
async def test_slash_does_nothing_on_a_tab_without_a_table(tab_key: str):
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    app = BricktopApp(config=config, client_factory=StubClient)
    async with app.run_test(size=(140, 40)) as pilot:
        assert app.active_bindings["slash"].binding.description == "Filter"
        await pilot.press(tab_key)
        focused = app.focused
        await pilot.press("slash")
        assert app.focused is focused
        assert not any(box.display for box in app.query(Input))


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
    await _press_then_quit(app, "plus", "m")

    text = path.read_text(encoding="utf-8")
    assert tomllib.loads(text) == {"ui": {"refresh_seconds": 11, "scope": "everyone"}}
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
        "ui": {
            "refresh_seconds": 12,
            "prod_host_patterns": ["prod"],
            "theme": "nord",
        },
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
        'scope = "mine"\ntag_prefix = ""\ntag_user = ""\n'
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
        await _eventually(lambda: app.last_error)
        banner = app.query_one("#error-banner", Static)
        table = app.query_one("#clusters-table", DataTable)
        assert app.is_running and app.return_code is None
        assert app.last_error == (
            "setup: default auth: cannot configure default credentials"
        )
        assert banner.has_class("visible")
        assert str(banner.visual).startswith(
            "! setup: default auth: cannot configure default credentials"
            "  press r to retry; see `bricktop doctor`"
        )
        assert app.query_one(HeaderBar).workspace_host == "https://dbc.example"
        assert table.row_count == 0
        failures = [
            r for r in caplog.records if r.getMessage() == "client setup failed"
        ]
        assert len(failures) == 1 and failures[0].exc_info is not None

        # Only the r key retries; the refresh tick leaves a failed setup alone.
        app._tick()
        await pilot.pause(0.2)
        assert len(attempts) == 1

        await pilot.press("r")
        await _eventually(lambda: table.row_count)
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
        await _eventually(lambda: app.last_error)
        assert app.last_error == "setup: attempt 1 failed"
        await pilot.press("r")
        await _eventually(lambda: app.last_error == "setup: attempt 2 failed")
        assert attempts == [1, 2]
        assert app.is_running and app.return_code is None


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
    async with app.run_test(size=(140, 40)):
        table = app.query_one("#clusters-table", DataTable)
        # Rows mean the client is in place: only then does the app fetch.
        await _eventually(lambda: table.row_count)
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
        table = app.query_one("#clusters-table", DataTable)
        await _eventually(lambda: table.row_count)
        await pilot.pause()
        toasts = [str(toast.render()) for toast in app.query("Toast")]
        assert app.sub_title == sub_title
        assert any("Active transport: cli" in t for t in toasts) is toast_shown


class SwitchingStubClient(TransportStubClient):
    """Moves to the CLI during its first runs fetch, as the auto client can."""

    def __init__(self, on_transport_change: Callable[[str], None]) -> None:
        super().__init__("sdk")
        self._announce = on_transport_change

    def fetch_runs(self) -> RunsResult:
        if self.active_transport == "sdk":
            self.active_transport = "cli"
            self._announce("cli")
        return RunsResult(_sample_runs())


def _announce_then_build(on_transport_change: Callable[[str], None]) -> StubClient:
    on_transport_change("cli")
    return StubClient()


def _announce_then_build_on_cli(
    on_transport_change: Callable[[str], None],
) -> StubClient:
    on_transport_change("cli")
    return TransportStubClient("cli")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "factory",
    [_announce_then_build, _announce_then_build_on_cli, SwitchingStubClient],
)
async def test_transport_change_announced_from_a_worker_thread_is_shown_once(factory):
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    app = BricktopApp(config=config, client_factory=factory)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        table = app.query_one("#runs-table", DataTable)
        await _eventually(lambda: table.row_count)
        await pilot.pause()
        toasts = [str(toast.render()) for toast in app.query("Toast")]
        assert app.sub_title == "https://dbc.example (cli)"
        assert sum("Active transport: cli" in t for t in toasts) == 1


class BlockedFactory:
    """Client factory that stays in the worker thread until release is set."""

    def __init__(self) -> None:
        self.client = StubClient()
        self.announce = ""
        self.calls = 0
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self, on_transport_change: Callable[[str], None]) -> StubClient:
        self.calls += 1
        self.started.set()
        # Bounded, so a factory nobody releases cannot hang the test run.
        self.release.wait(10)
        if self.announce:
            on_transport_change(self.announce)
        return self.client


@pytest_asyncio.fixture
async def blocked_factory():
    factory = BlockedFactory()
    yield factory
    # Closing the event loop waits for the worker thread, and only an async
    # fixture is finalized before that, so a failed test is released here.
    factory.release.set()


@pytest.mark.asyncio
async def test_interface_responds_while_the_client_is_being_built(blocked_factory):
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc-a.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    blocked_factory.client = HostStubClient("https://dbc-b.example")
    app = BricktopApp(config=config, client_factory=blocked_factory)
    async with app.run_test(size=(140, 40)) as pilot:
        await _eventually(blocked_factory.started.is_set)
        header = app.query_one(HeaderBar)
        clusters = app.query_one("#clusters-table", DataTable)
        runs = app.query_one("#runs-table", DataTable)
        await pilot.press("f")
        await _eventually(lambda: app.paused)
        await pilot.press("f")
        await _eventually(lambda: not app.paused)
        assert header.workspace_host == "https://dbc-a.example"
        assert app.sub_title == "https://dbc-a.example"
        assert (clusters.row_count, runs.row_count) == (0, 0)

        blocked_factory.release.set()
        await _eventually(lambda: clusters.row_count and runs.row_count)
        assert header.workspace_host == "https://dbc-b.example"
        assert app.sub_title == "https://dbc-b.example"
        assert (clusters.row_count, runs.row_count) == (2, 1)


@pytest.mark.asyncio
async def test_r_during_a_connection_attempt_does_not_start_another(blocked_factory):
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    app = BricktopApp(config=config, client_factory=blocked_factory)
    async with app.run_test(size=(140, 40)) as pilot:
        await _eventually(blocked_factory.started.is_set)
        table = app.query_one("#clusters-table", DataTable)
        await pilot.press("r")
        await pilot.press("r")
        # Long enough for a second worker to have reached the factory.
        await pilot.pause(0.2)
        assert blocked_factory.calls == 1

        blocked_factory.release.set()
        await _eventually(lambda: table.row_count)
        assert blocked_factory.calls == 1


def _worker_outcomes(app: BricktopApp) -> list[BaseException | None]:
    """Record how each worker function of app ends: None, or what it raised."""
    outcomes: list[BaseException | None] = []
    run_worker = app.run_worker

    def recording_run_worker(work, *args, **kwargs):
        def recorded():
            try:
                result = work()
            except BaseException as exc:
                outcomes.append(exc)
                raise
            outcomes.append(None)
            return result

        return run_worker(recorded, *args, **kwargs)

    app.run_worker = recording_run_worker
    return outcomes


def _hand_over_reached(app: BricktopApp) -> threading.Event:
    """An event set once a worker thread of app gets to call_from_thread."""
    reached = threading.Event()
    call_from_thread = app.call_from_thread

    def watched_call_from_thread(*args, **kwargs):
        reached.set()
        return call_from_thread(*args, **kwargs)

    app.call_from_thread = watched_call_from_thread
    return reached


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ending",
    [
        "q while the factory is blocked",
        "q while the client is handed over",
        "closed without q",
    ],
)
async def test_connection_attempt_that_outlives_the_app_is_dropped(
    ending, blocked_factory, caplog
):
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    # The transport callback must be as harmless after the app as the client.
    # One case goes without, so that the client is the first thing handed over.
    if ending != "q while the client is handed over":
        blocked_factory.announce = "cli"
    app = BricktopApp(config=config, client_factory=blocked_factory)
    outcomes = _worker_outcomes(app)
    hand_over_reached = _hand_over_reached(app)
    async with app.run_test(size=(140, 40)) as pilot:
        await _eventually(blocked_factory.started.is_set)
        if ending == "q while the factory is blocked":
            await pilot.press("q")
            await _eventually(lambda: not app.is_running)
            assert app.return_code == 0
        elif ending == "q while the client is handed over":
            blocked_factory.release.set()
            # Waiting without a yield keeps the event loop from running the
            # queued call until the app has been told to quit.
            assert hand_over_reached.wait(5)
            app.action_quit()
            # Quitting counts from the request on, not from the loop's end.
            assert app.is_running and app._shutting_down()
        assert outcomes == []

    blocked_factory.release.set()
    await _eventually(lambda: outcomes)
    assert outcomes == [None]
    # Once the app has stopped, a worker does not even try to reach it.
    handed_over = ending == "q while the client is handed over"
    assert hand_over_reached.is_set() is handed_over
    assert blocked_factory.calls == 1
    assert app._client is None
    assert app.sub_title == "https://dbc.example"
    assert not [r for r in caplog.records if r.name.startswith("bricktop")]


QUIT_DURING_A_FETCH = """
import sys
import threading
import time
from pathlib import Path

from bricktop import config as cfg
from bricktop.app import run

blocked = threading.Event()


class BlockedClient:
    host = "https://dbc.example"

    def me(self):
        blocked.set()
        time.sleep(30)


async def quit_once_blocked(pilot):
    while not blocked.is_set():
        await pilot.pause(0.01)
    await pilot.press("q")


run(
    cfg.Config(workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t")),
    client_factory=lambda on_transport_change: BlockedClient(),
    config_path=Path(sys.argv[1]),
    headless=True,
    auto_pilot=quit_once_blocked,
)
"""


def test_process_ends_while_a_fetch_is_still_blocked(monkeypatch, tmp_path):
    # The child works out bricktop's paths anew, so those go under tmp_path too.
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    # Every fetch of the child stays in its first request for 30 seconds.
    done = subprocess.run(
        [sys.executable, "-c", QUIT_DURING_A_FETCH, str(tmp_path / "config.toml")],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert done.returncode == 0, done.stderr


class UnknownUserStubClient(StubClient):
    def me(self) -> str:
        raise RuntimeError("who are you")


@pytest.mark.asyncio
async def test_fetch_error_banner_has_no_retry_hint():
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    app = BricktopApp(config=config, client_factory=UnknownUserStubClient)
    async with app.run_test(size=(140, 40)):
        await _eventually(lambda: app.last_error)
        banner = str(app.query_one("#error-banner", Static).visual)
        assert "identity: who are you" in banner
        assert "press r" not in banner


class NoClustersStubClient(StubClient):
    """Fails every clusters fetch until failing is cleared."""

    failing = True

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        if self.failing:
            raise RuntimeError("no route")
        return super().fetch_all_purpose_clusters()


@pytest.mark.asyncio
async def test_error_stays_on_the_banner_until_its_own_source_succeeds():
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    client = NoClustersStubClient()
    app = BricktopApp(config=config, client_factory=lambda **_: client)
    async with app.run_test(size=(140, 40)) as pilot:
        banner = app.query_one("#error-banner", Static)
        runs = app.query_one("#runs-table", DataTable)
        await _eventually(lambda: app.last_error and runs.row_count)
        # The identity fetch can land before the failure; this one is after it.
        app._apply_me("me@example.com")
        assert banner.has_class("visible")
        assert "clusters: no route" in str(banner.visual)

        client.failing = False
        await pilot.press("r")
        await _eventually(lambda: not app.last_error)
        assert not banner.has_class("visible")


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
        # The events of a cluster go under its name, like the app's own notes.
        marker = "[CLUSTER] eng-shared  "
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

    def fetch_runs(self) -> RunsResult:
        (run,) = _sample_runs()
        return RunsResult([dataclasses.replace(run, lifecycle_state=self.run_state)])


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
        runs = app.query_one("#runs-table", DataTable)
        # Both first fetches must land before the stub changes its states.
        for _ in range(50):
            await pilot.pause(0.1)
            if clusters.row_count and runs.row_count:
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
            "[CLUSTER] eng-shared  first seen as RUNNING",
            "[CLUSTER] eng-shared  RUNNING -> TERMINATING",
        ]
        assert [line for line in lines if line.startswith("[RUN]")] == [
            "[RUN] nightly-etl  first seen as RUNNING",
            "[RUN] nightly-etl  RUNNING -> TERMINATED",
        ]


class SameNameStubClient(StubClient):
    """Running clusters that are all called etl, each with one event to report."""

    def __init__(self, *cluster_ids: str) -> None:
        super().__init__()
        self.cluster_ids = list(cluster_ids)

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        running, _ = _sample_clusters()
        return [
            dataclasses.replace(running, cluster_id=cluster_id, name="etl")
            for cluster_id in self.cluster_ids
        ]

    def fetch_cluster_events(  # noqa: ARG002
        self, cluster_id: str, limit: int = 20
    ) -> list[ClusterEventRow]:
        return [
            ClusterEventRow(
                timestamp_ms=1_700_000_000_000,
                type="RESIZING",
                details="AUTOSCALE",
                cluster_id=cluster_id,
            )
        ]


def _cluster_lines(app: BricktopApp) -> list[str]:
    """What the Activity tab says about clusters, without stamp and kind."""
    log = app.query_one("#activity #activity-log", RichLog)
    # Each line starts with an "HH:MM:SS " stamp.
    lines = [line.text[9:] for line in log.lines]
    return [
        line.removeprefix("[CLUSTER] ")
        for line in lines
        if line.startswith("[CLUSTER] ")
    ]


@pytest.mark.asyncio
async def test_activity_tells_clusters_that_share_a_name_apart():
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    client = SameNameStubClient("0512-123456-aaaa1111", "0512-123456-bbbb2222")
    app = BricktopApp(config=config, client_factory=lambda **_: client)
    async with app.run_test(size=(140, 40)) as pilot:
        table = app.query_one("#clusters-table", DataTable)
        await _eventually(lambda: table.row_count)
        await pilot.press("4")
        await pilot.press("r")
        await _eventually(lambda: len(_cluster_lines(app)) >= 4)
        # The app's own notes and the fetched events use the same labels.
        assert _cluster_lines(app) == [
            "etl #1111  first seen as RUNNING",
            "etl #2222  first seen as RUNNING",
            "etl #1111  RESIZING AUTOSCALE",
            "etl #2222  RESIZING AUTOSCALE",
        ]


@pytest.mark.asyncio
async def test_cluster_events_are_not_repeated_when_the_label_changes():
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    client = SameNameStubClient("0512-123456-aaaa1111")
    app = BricktopApp(config=config, client_factory=lambda **_: client)
    async with app.run_test(size=(140, 40)) as pilot:
        table = app.query_one("#clusters-table", DataTable)
        await _eventually(lambda: table.row_count)
        await pilot.press("4")
        await pilot.press("r")
        await _eventually(lambda: len(_cluster_lines(app)) >= 2)

        # A second cluster takes the name, so the first is now "etl #1111".
        client.cluster_ids.append("0512-123456-bbbb2222")
        await pilot.press("r")
        await _eventually(lambda: table.row_count == 2)
        # Events are fetched for the clusters the refresh before has found.
        await pilot.press("r")
        second = "etl #2222  RESIZING AUTOSCALE"
        await _eventually(lambda: second in _cluster_lines(app))
        # The event of the first cluster came back under its new label, and
        # is the same event still.
        assert _cluster_lines(app) == [
            "etl  first seen as RUNNING",
            "etl  RESIZING AUTOSCALE",
            "etl #2222  first seen as RUNNING",
            "etl #2222  RESIZING AUTOSCALE",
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


MINUTE_MS = 60 * 1000


def _ended_run(
    run_id: int, lifecycle_state: str, result_state: str, minutes_ago: int | None
) -> RunRow:
    """The sample run in the given state; None for a run without an end time."""
    now_ms = int(time.time() * 1000)
    (run,) = _sample_runs()
    return dataclasses.replace(
        run,
        run_id=run_id,
        lifecycle_state=lifecycle_state,
        result_state=result_state,
        end_time_ms=None if minutes_ago is None else now_ms - minutes_ago * MINUTE_MS,
    )


class EndedRunsStubClient(StubClient):
    def __init__(self, runs: list[RunRow]) -> None:
        super().__init__()
        self._runs = runs

    def fetch_runs(self) -> RunsResult:
        return RunsResult(self._runs)


async def _failed_card_value(runs: list[RunRow]) -> int:
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    client = EndedRunsStubClient(runs)
    app = BricktopApp(config=config, client_factory=lambda **_: client)
    async with app.run_test(size=(140, 40)):
        table = app.query_one("#runs-table", DataTable)
        # The cards are pushed before the table gets its rows.
        await _eventually(lambda: table.row_count)
        return app.query_one("#card-failed", StatCard).value


@pytest.mark.asyncio
async def test_failed_card_counts_failed_and_timed_out_runs_of_the_last_hour():
    runs = [
        _ended_run(1, "TERMINATED", "FAILED", minutes_ago=10),
        _ended_run(2, "TERMINATED", "TIMEDOUT", minutes_ago=59),
        _ended_run(3, "INTERNAL_ERROR", "FAILED", minutes_ago=1),
        # Too long ago, or not known to have ended.
        _ended_run(4, "TERMINATED", "FAILED", minutes_ago=61),
        _ended_run(5, "TERMINATED", "TIMEDOUT", minutes_ago=24 * 60),
        _ended_run(6, "TERMINATED", "FAILED", minutes_ago=None),
        # Ended in the last hour, but not as a failure.
        _ended_run(7, "TERMINATED", "SUCCESS", minutes_ago=1),
        _ended_run(8, "TERMINATED", "CANCELED", minutes_ago=1),
        _ended_run(9, "TERMINATED", "SUCCESS_WITH_FAILURES", minutes_ago=1),
        _ended_run(10, "SKIPPED", "", minutes_ago=1),
        _ended_run(11, "RUNNING", "", minutes_ago=None),
    ]
    assert await _failed_card_value(runs) == 3


@pytest.mark.asyncio
async def test_failed_card_counts_whatever_is_failed_says_has_failed():
    # No result state marks this run, so only is_failed can have counted it.
    broken = _ended_run(1, "INTERNAL_ERROR", "", minutes_ago=5)
    assert broken.is_failed

    assert await _failed_card_value([broken]) == 1


class TwoUsersStubClient(StubClient):
    """The running sample cluster and the run, once for each of two users.

    Both fetches wait while answering is cleared.
    """

    def __init__(self) -> None:
        super().__init__()
        self.their_cluster_state = "RUNNING"
        self.truncated = True
        self.answering = threading.Event()
        self.answering.set()

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        # Bounded, so a fetch nobody lets through cannot hang the test run.
        self.answering.wait(10)
        mine, _ = _sample_clusters()
        theirs = dataclasses.replace(
            mine,
            cluster_id="0512-xyz",
            name="their-cluster",
            state=self.their_cluster_state,
            creator="other@example.com",
        )
        return [mine, theirs]

    def fetch_runs(self) -> RunsResult:
        self.answering.wait(10)
        (mine,) = _sample_runs()
        theirs = dataclasses.replace(
            mine, run_id=7, run_name="their-run", creator="other@example.com"
        )
        return RunsResult([mine, theirs], truncated=self.truncated)


@pytest.mark.asyncio
async def test_m_cycles_the_scope_and_every_view_follows_it():
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    client = TwoUsersStubClient()
    app = BricktopApp(config=config, client_factory=lambda **_: client)
    async with app.run_test(size=(140, 40)) as pilot:
        header = app.query_one("#header-scope", Static)
        feed = app.query_one("#dash-activity-pane #activity-log", RichLog)
        note = app.query_one("#runs-truncated", Static)

        def counts() -> tuple[int, ...]:
            """Rows of the two tables, then the cluster, run and worker cards."""
            tables = ("#clusters-table", "#runs-table")
            cards = ("#card-clusters", "#card-runs", "#card-workers")
            return (
                *(app.query_one(table, DataTable).row_count for table in tables),
                *(app.query_one(card, StatCard).value for card in cards),
            )

        # One line each for the user's own cluster and run, both running.
        await _eventually(lambda: len(feed.lines) == 2)
        assert app.active_bindings["m"].binding.description == "Scope"
        assert str(header.visual) == "scope: mine"
        assert counts() == (1, 1, 1, 1, 8)
        assert note.display

        # With no fetch getting through, the change shows the rows the app
        # kept, and the ones that come into view get no line.
        client.answering.clear()
        # No tag setting, so the key goes past tagged.
        await pilot.press("m")
        assert str(header.visual) == "scope: everyone"
        assert counts() == (2, 2, 2, 2, 16)
        assert len(feed.lines) == 2

        # The refresh the change started finds a state change, which does get
        # a line, and a scan that was not cut off.
        client.their_cluster_state = "RESIZING"
        client.truncated = False
        client.answering.set()
        await _eventually(lambda: len(feed.lines) > 2 and not note.display)
        assert len(feed.lines) == 3

        await pilot.press("m")
        assert str(header.visual) == "scope: mine"
        assert counts() == (1, 1, 1, 1, 8)


@pytest.mark.parametrize(
    ("host", "forms"),
    [
        ("https://dbc.example", ("https://dbc.example", "dbc.example", "dbc")),
        # The placeholder shown before the host is known stays whole.
        ("...", ("...", "...", "...")),
    ],
)
def test_host_forms_drop_the_scheme_then_the_domain(host, forms):
    assert host_forms(host) == forms


def _detail_placement(app: BricktopApp, name: str) -> str:
    """Where the detail panel of a pane is: below or beside its table, or hidden."""
    table = app.query_one(f"#{name}-table-wrap").region
    panel = app.query_one(f"#{name}-detail")
    if not panel.display:
        return "hidden"
    if panel.region.y >= table.bottom:
        return "below"
    return "beside" if panel.region.x >= table.right else "overlapping"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("size", "classes", "detail", "stats"),
    [
        ((80, 30), {"narrow", "tall"}, "below", True),
        ((140, 40), {"wide", "tall"}, "beside", True),
        ((120, 18), {"wide", "short"}, "hidden", False),
    ],
)
async def test_layout_fits_the_size_of_the_terminal(size, classes, detail, stats):
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host="https://dbc.example", token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    app = BricktopApp(config=config, client_factory=StubClient)
    async with app.run_test(size=size) as pilot:
        header = app.query_one(HeaderBar)
        await _eventually(lambda: header.user_name == "me@example.com")
        await pilot.pause()
        assert app.screen.classes == classes
        assert app.query_one("#stat-row").display is stats
        # The header line as the screen shows it, after any cut.
        line = app.screen._compositor.render_strips()[0].text
        assert header.user_name in line
        assert str(app.query_one("#header-scope", Static).visual) in line

        for key, name in [("2", "clusters"), ("3", "runs")]:
            await pilot.press(key)
            await pilot.pause()
            assert _detail_placement(app, name) == detail, name
            assert app.query_one(f"#{name}-table-wrap").region.right <= size[0]
