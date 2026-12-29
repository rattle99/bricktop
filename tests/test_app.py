"""The Textual app against a stub client: wiring that needs the whole app."""

from __future__ import annotations

import dataclasses
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Callable

import pytest
import pytest_asyncio
from textual.widgets import (
    DataTable,
    Input,
    RichLog,
    Sparkline,
    Static,
    Tab,
    TabbedContent,
)

from bricktop import paths
from bricktop.app import PANEL_EVENTS_HOLD_SECONDS, BricktopApp
from bricktop.screens.config import _PromptApp
from bricktop.screens.help import HELP_BODY
from bricktop.services.databricks import ClusterEventRow
from bricktop.services.demo import DEMO_HOST, TAG_PREFIX, TAG_USER, DemoClient
from bricktop.services.durations import FAILED_HOLD_SECONDS
from bricktop.services.runs import WINDOW_RESCAN_SECONDS, RunsResult
from bricktop.widgets.compute_pane import ComputePane
from bricktop.widgets.header_bar import HeaderBar, host_forms
from bricktop.widgets.runs_pane import RunsPane
from bricktop.widgets.stat_cards import StatCard
from tests.helpers import (
    CLEAR,
    DAY_MS,
    FIXED_MS,
    HOST,
    HOUR_MS,
    ME,
    MINUTE_MS,
    OTHER,
    TOKEN,
    FakeClock,
    StubClient,
    cluster_row,
    ended_run,
    eventually,
    failed_run,
    feed_lines,
    idle_cluster,
    make_app,
    now_ms,
    refresh,
    run_row,
    sample_clusters,
    sample_runs,
    screen_text,
    settled,
    table_text,
    toasts,
    warehouse_row,
)


@pytest.mark.asyncio
async def test_tab_keys_show_their_tabs_and_slash_filters_the_table_there():
    app = make_app()
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        tabs = app.query_one(TabbedContent)
        labels = [t.label_text for t in tabs.query(Tab)]
        assert labels == ["Now", "Compute", "Runs", "Activity"]
        # The feed of the Now tab has its border title, so only the Activity
        # tab has a line over its feed.
        (header,) = app.query("#activity-header")
        assert header.parent is app.query_one("#activity")
        assert app.active_bindings["1"].binding.description == "Now"
        assert app.active_bindings["3"].binding.description == "Runs"
        footer = {footer_key.key for footer_key in app.query("FooterKey")}
        assert {"slash", "m", "o", "y", "w", "enter"} <= footer

        # On a tab without a filter, / does nothing.
        for other in ("1", "4"):
            await pilot.press(other)
            focused = app.focused
            await pilot.press("slash")
            assert app.focused is focused, other
            assert not any(box.display for box in app.query(Input)), other

        panes = [("2", "tab-compute", ComputePane), ("3", "tab-runs", RunsPane)]
        for key, tab, pane in panes:
            # The tab comes up with the focus on its table.
            await pilot.press(key)
            table = app.query_one(pane).query_one(DataTable)
            await eventually(lambda: app.focused is table)
            assert tabs.active == tab
            # Keys typed after / go into the filter, not to their bindings.
            await pilot.press("slash", "q", "1")
            box = app.query_one(pane).query_one(Input)
            assert app.focused is box and box.value == "q1", tab
            assert tabs.active == tab and app.return_code is None
            # Enter keeps the filter, through a visit to another tab too.
            await pilot.press("enter", "4")
            assert tabs.active == "tab-activity"
            await pilot.press(key)
            assert tabs.active == tab
            assert box.display and box.value == "q1", tab
    assert "Now / Compute / Runs / Activity" in HELP_BODY
    assert "[b]Enter[/b]" in HELP_BODY
    # Enter on a cluster of the Now tab, as the README has it.
    assert "Compute tab" in HELP_BODY
    assert "[b]w[/b]" in HELP_BODY


@pytest.mark.asyncio
async def test_quit_saves_ui_only_and_never_credentials(tmp_path):
    path = tmp_path / "alt" / "config.toml"
    # Credentials as resolved from env vars: nothing on disk holds them yet.
    app = make_app(config_path=path, refresh_seconds=10)
    async with app.run_test(size=(140, 40)) as pilot:
        await settled(app)
        await pilot.press("plus", "m", "t", "q")

    text = path.read_text(encoding="utf-8")
    assert tomllib.loads(text) == {
        "ui": {"refresh_seconds": 11, "scope": "everyone", "theme": "nord"}
    }
    assert HOST not in text and TOKEN not in text
    assert not paths.CONFIG_FILE.exists()


@pytest.mark.parametrize(
    ("saved", "shown"), [("gruvbox", "gruvbox"), ("no-such-theme", "textual-dark")]
)
def test_app_starts_in_the_saved_theme_or_else_the_default(saved, shown):
    # Before it runs, so there is no paint in another theme.
    assert make_app(theme=saved).theme == shown


@pytest.mark.asyncio
async def test_demo_shows_sample_data_and_opens_and_saves_nothing(
    monkeypatch, tmp_path
):
    opened: list[str] = []
    monkeypatch.setattr(BricktopApp, "open_url", lambda _app, url: opened.append(url))
    # The rows count their ages by the real clock, so the demo starts there.
    clock = FakeClock(time.time())
    path = tmp_path / "config.toml"
    app = make_app(
        lambda **_: DemoClient(clock), host=DEMO_HOST, config_path=path, demo=True
    )
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        # The Now tab of the default scope has work of both kinds to show.
        tables = ("#now-attention-table", "#now-running-table")
        for table in (*tables, "#compute-table", "#runs-table"):
            assert app.query_one(table, DataTable).row_count, table
        # The failed run on top, where the recording presses Enter, then the
        # run that has run long.
        attention = app.query_one(tables[0], DataTable)
        rows = attention.ordered_rows
        names = [attention.get_cell(row.key, "Name").plain for row in rows]
        assert names == [
            "nightly-orders-etl",
            "customer-360-rebuild",
            "analytics-adhoc",
        ]
        assert app.last_error == ""
        left = str(app.query_one("#header-left", Static).visual)
        assert "DEMO" in left and "prod" not in left.lower()

        lines = len(feed_lines(app, "#now-activity-pane"))
        clock.now += 30
        await refresh(pilot)
        assert len(feed_lines(app, "#now-activity-pane")) > lines

        await pilot.press("2", "o")
        await pilot.pause()
        assert opened == []
        assert any(DEMO_HOST in toast for toast in toasts(app))
        await pilot.press("plus", "m", "q")

    assert not path.exists()
    assert not paths.CONFIG_FILE.exists()


@pytest.mark.asyncio
# The Compute table has room for a column of creators only when it is roomy.
@pytest.mark.parametrize(("size", "compute_columns"), [((130, 36), 6), ((200, 40), 7)])
async def test_tables_fit_their_pane_with_all_their_columns(size, compute_columns):
    app = make_app(
        DemoClient(FakeClock(time.time())),
        host=DEMO_HOST,
        demo=True,
        scope="everyone",
        tag_prefix=TAG_PREFIX,
        tag_user=TAG_USER,
    )
    async with app.run_test(size=size) as pilot:
        await settled(app)
        for key, table_id, columns in (
            ("2", "#compute-table", compute_columns),
            ("3", "#runs-table", 6),
        ):
            await pilot.press(key)
            await pilot.pause()
            await pilot.pause()
            table = app.query_one(table_id, DataTable)
            assert len(table.columns) == columns, table_id
            # Nothing to scroll sideways for.
            assert table.virtual_size.width <= table.size.width, table_id


@pytest.mark.asyncio
async def test_setup_failure_shows_banner_and_r_retries(caplog):
    attempts: list[object] = []

    def factory(on_transport_change=None):
        attempts.append(on_transport_change)
        if len(attempts) < 3:
            raise ValueError(f"attempt {len(attempts)} failed")
        return StubClient()

    app = make_app(factory)
    async with app.run_test(size=(140, 40)) as pilot:
        await settled(app)
        banner = app.query_one("#error-banner", Static)
        table = app.query_one("#compute-table", DataTable)
        assert app.is_running and app.return_code is None
        assert banner.has_class("visible")
        assert "attempt 1 failed" in str(banner.visual)
        assert "press r" in str(banner.visual)
        assert app.query_one(HeaderBar).workspace_host == HOST
        assert table.row_count == 0
        failures = [
            r for r in caplog.records if r.getMessage() == "client setup failed"
        ]
        assert len(failures) == 1 and failures[0].exc_info is not None

        # Only the r key retries; the refresh tick leaves a failed setup alone.
        app._tick()
        await settled(app)
        assert len(attempts) == 1

        # A retry that fails too keeps the app up, and says so.
        await refresh(pilot)
        assert "attempt 2 failed" in str(banner.visual)
        assert app.is_running and app.return_code is None

        await refresh(pilot)
        assert len(attempts) == 3
        assert all(callable(cb) for cb in attempts)
        assert table.row_count == 2
        assert app.last_error == ""
        assert not banner.has_class("visible")


SIGN_IN = "databricks auth login --host https://dbc.example"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sign_in", "cli_installed", "shown", "absent"),
    [
        (SIGN_IN, True, [SIGN_IN, "another terminal", "press r"], ["install"]),
        (SIGN_IN, False, [SIGN_IN, "install", "press r"], []),
        # A session with a token has no login to renew.
        ("", False, ["press r"], ["databricks auth login", "install"]),
    ],
)
async def test_setup_failure_without_a_token_leads_with_the_sign_in_command(
    monkeypatch, sign_in, cli_installed, shown, absent
):
    monkeypatch.setattr("bricktop.app.is_cli_available", lambda: cli_installed)

    def factory(on_transport_change=None):
        raise ValueError("no [/] login")

    app = make_app(factory, sign_in=sign_in)
    async with app.run_test(size=(80, 30)) as pilot:
        await settled(app)
        await pilot.pause()
        banner = app.query_one("#error-banner", Static)
        text = str(banner.visual)
        assert "no [/] login" in text
        assert [part for part in shown if part not in text] == []
        assert [part for part in absent if part in text] == []
        # Too long for one line of a narrow pane, it wraps instead of being cut.
        assert 1 < banner.size.height <= 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("host", "answer"),
    [
        (HOST, {"host": HOST, "token": ""}),
        # Without a host the dialog stays open and says what it lacks.
        ("", None),
    ],
)
async def test_setup_dialog_takes_a_host_without_a_token(host, answer):
    app = _PromptApp(initial_host=host)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        # The width the app stylesheet gives the card.
        assert app.screen.query_one("#config-card").outer_size.width == 70
        await pilot.click("#save-btn")
        await pilot.pause()
        if answer is None:
            assert app.return_code is None
            assert "URL" in str(app.screen.query_one("#config-message").visual)
            assert app.focused is app.screen.query_one("#host-input")
    assert app.return_value == answer


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("build", "keys", "card"),
    [(make_app, ["?"], "#help-card"), (_PromptApp, [], "#config-card")],
)
async def test_dialogs_sit_in_the_middle_of_the_screen(build, keys, card):
    app = build()
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press(*keys)
        await pilot.pause()
        region = app.screen.query_one(card).region
        screen = app.screen.size
        assert abs(region.x - (screen.width - region.right)) <= 1
        assert abs(region.y - (screen.height - region.bottom)) <= 1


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
    app = make_app(
        StubClient(host=client_host),
        host="https://dbc-a.example",
        prod_host_patterns=["dbc-b"],
    )
    # run_test leaves the toast rack out unless notifications are requested.
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        header = app.query_one(HeaderBar)
        assert header.workspace_host == shown
        assert header.is_prod is is_prod
        assert app.sub_title == shown
        # Brackets in the name show as they are, in the toast too.
        app._apply_transport_change("c[b]li")
        await pilot.pause()
        assert app.sub_title == f"{shown} (c[b]li)"
        assert any("Active transport: c[b]li" in t for t in toasts(app))


def _starts_on_cli(on_transport_change: Callable[[str], None]) -> StubClient:
    """A client that says so through active_transport only, as the auto client can."""
    client = StubClient()
    client.active_transport = "cli"
    return client


def _announce_then_build(on_transport_change: Callable[[str], None]) -> StubClient:
    on_transport_change("cli")
    return StubClient()


def _announce_then_build_on_cli(
    on_transport_change: Callable[[str], None],
) -> StubClient:
    on_transport_change("cli")
    return _starts_on_cli(on_transport_change)


class SwitchingStubClient(StubClient):
    """Moves to the CLI during its first runs fetch, as the auto client can."""

    def __init__(self, on_transport_change: Callable[[str], None]) -> None:
        super().__init__()
        self.active_transport = "sdk"
        self._announce = on_transport_change

    def fetch_active_runs(self) -> RunsResult:
        if self.active_transport == "sdk":
            self.active_transport = "cli"
            self._announce("cli")
        return super().fetch_active_runs()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "factory",
    [
        _starts_on_cli,
        _announce_then_build,
        _announce_then_build_on_cli,
        SwitchingStubClient,
    ],
)
async def test_transport_change_is_shown_once_whenever_it_comes(factory):
    app = make_app(factory)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        await pilot.pause()
        assert app.sub_title == f"{HOST} (cli)"
        assert sum("Active transport: cli" in t for t in toasts(app)) == 1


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
    blocked_factory.client = StubClient(host="https://dbc-b.example")
    app = make_app(blocked_factory, host="https://dbc-a.example")
    async with app.run_test(size=(140, 40)) as pilot:
        await eventually(blocked_factory.started.is_set)
        header = app.query_one(HeaderBar)
        compute = app.query_one("#compute-table", DataTable)
        runs = app.query_one("#runs-table", DataTable)
        await pilot.press("f")
        await eventually(lambda: app.paused)
        await pilot.press("f")
        await eventually(lambda: not app.paused)
        # r during the attempt starts no other: a second one would count.
        await pilot.press("r", "r")
        assert header.workspace_host == "https://dbc-a.example"
        assert app.sub_title == "https://dbc-a.example"
        assert (compute.row_count, runs.row_count) == (0, 0)

        blocked_factory.release.set()
        await settled(app)
        assert blocked_factory.calls == 1
        assert header.workspace_host == "https://dbc-b.example"
        assert app.sub_title == "https://dbc-b.example"
        assert (compute.row_count, runs.row_count) == (2, 1)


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
    # The transport callback must be as harmless after the app as the client.
    # One case goes without, so that the client is the first thing handed over.
    if ending != "q while the client is handed over":
        blocked_factory.announce = "cli"
    app = make_app(blocked_factory)
    outcomes = _worker_outcomes(app)
    hand_over_reached = _hand_over_reached(app)
    async with app.run_test(size=(140, 40)) as pilot:
        await eventually(blocked_factory.started.is_set)
        if ending == "q while the factory is blocked":
            await pilot.press("q")
            await eventually(lambda: not app.is_running)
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
    await eventually(lambda: outcomes)
    assert outcomes == [None]
    # Once the app has stopped, a worker does not even try to reach it.
    handed_over = ending == "q while the client is handed over"
    assert hand_over_reached.is_set() is handed_over
    assert blocked_factory.calls == 1
    assert app._client is None
    assert app.sub_title == HOST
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


@pytest.mark.asyncio
async def test_fetch_error_stays_on_the_banner_until_its_own_source_succeeds(caplog):
    client = StubClient(warehouses=[warehouse_row(creator=OTHER)])
    client.errors["fetch_all_purpose_clusters"] = RuntimeError("no [/] route")
    # Once there is a client, a session without a token gets the same banner.
    app = make_app(client, sign_in=SIGN_IN, scope="everyone")
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        banner = app.query_one("#error-banner", Static)
        # The identity fetch can land before the failure; this one is after it.
        app._apply_me(ME)
        await pilot.pause()
        assert banner.has_class("visible")
        # Brackets show as they are, and with a client in place r is no retry.
        assert "clusters: no [/] route" in str(banner.visual)
        assert "press r" not in str(banner.visual)
        assert SIGN_IN not in str(banner.visual)
        assert any("no [/] route" in t for t in toasts(app))
        # The warehouses show while the clusters cannot be listed, and leave
        # with the scope they are out of.
        assert app.query_one("#compute-table", DataTable).row_count == 1
        for expected in (0, 1):
            await pilot.press("m")
            await settled(app)
            assert app.query_one("#compute-table", DataTable).row_count == expected

        del client.errors["fetch_all_purpose_clusters"]
        # Warehouses that cannot be listed are a line in the log, no source of
        # errors: the clusters show next to the warehouses listed before.
        client.errors["fetch_warehouses"] = RuntimeError("no [/] warehouses")
        await refresh(pilot)
        assert app.last_error == ""
        assert not banner.has_class("visible")
        assert app.query_one("#compute-table", DataTable).row_count == 3
        assert not any("warehouses" in t for t in toasts(app))
        logged = [r for r in caplog.records if "no [/] warehouses" in r.getMessage()]
        assert [r.levelname for r in logged] == ["WARNING"]

        # Every fetch asks who the user is first, and the failure is one toast,
        # without what a terminal would obey.
        client.errors["me"] = RuntimeError(f"who {CLEAR}are you")
        await refresh(pilot)
        assert "identity: who are you" in str(banner.visual)
        assert sum("who are you" in t for t in toasts(app)) == 1


@pytest.mark.asyncio
async def test_activity_feed_has_state_changes_and_cluster_events():
    client = StubClient()
    client.events = [
        ClusterEventRow(FIXED_MS, "RESIZING", "AUTOSCALE, workers 2->4", ""),
        ClusterEventRow(FIXED_MS + 100_000, "RUNNING", "", ""),
    ]
    app = make_app(client)
    async with app.run_test(size=(140, 40)) as pilot:
        await settled(app)
        # Events are fetched only while the Activity tab is showing, and only
        # for clusters already known to be running.
        assert client.event_requests == []
        # The log on the Activity tab holds its lines back until it is shown.
        await pilot.press("4")
        await refresh(pilot)
        await pilot.pause()
        lines = feed_lines(app)
        # The terminated cluster is new as well, but not worth a line.
        assert set(lines[:2]) == {
            "[CLUSTER] eng-shared  first seen as RUNNING",
            "[RUN] nightly-etl  first seen as RUNNING",
        }
        # An event is its type, then its details; under the cluster's name.
        assert lines[2:] == [
            "[CLUSTER] eng-shared  RESIZING AUTOSCALE, workers 2->4",
            "[CLUSTER] eng-shared  RUNNING",
        ]

        running, terminated = client.clusters
        client.clusters = [
            dataclasses.replace(running, state="TERMINATING"),
            terminated,
        ]
        client.runs = [ended_run(client.runs[0], "FAILED")]
        await refresh(pilot)
        await pilot.pause()
        # The events come again, and are not repeated. An ended run is named
        # by its result, as in the Runs table.
        assert set(feed_lines(app)[4:]) == {
            "[CLUSTER] eng-shared  RUNNING -> TERMINATING",
            "[RUN] nightly-etl  RUNNING -> FAILED",
        }
        assert len(feed_lines(app)) == 6


@pytest.mark.asyncio
async def test_activity_tells_clusters_that_share_a_name_apart():
    first = cluster_row("0512-123456-aaaa1111", "etl")
    client = StubClient([first], [])
    client.events = [ClusterEventRow(FIXED_MS, "RESIZING", "AUTOSCALE", "")]
    app = make_app(client)
    async with app.run_test(size=(140, 40)) as pilot:
        await settled(app)
        await pilot.press("4")
        await refresh(pilot)
        # A second cluster takes the name, so the first is now "etl #1111".
        client.clusters.append(
            dataclasses.replace(first, cluster_id="0512-123456-bbbb2222")
        )
        await refresh(pilot)
        # Events are fetched for the clusters the refresh before has found.
        await refresh(pilot)
        await pilot.pause()
        # The app's own notes and the events go by the same labels, and the
        # event of the first cluster is the same event under its new label.
        assert feed_lines(app) == [
            "[CLUSTER] etl  first seen as RUNNING",
            "[CLUSTER] etl  RESIZING AUTOSCALE",
            "[CLUSTER] etl #2222  first seen as RUNNING",
            "[CLUSTER] etl #2222  RESIZING AUTOSCALE",
        ]


@pytest.mark.asyncio
async def test_events_are_fetched_for_the_first_ten_running_clusters():
    running = [cluster_row(f"0512-{n:02d}", f"eng-{n:02d}") for n in range(12)]
    client = StubClient([cluster_row("0512-off", "off", "TERMINATED"), *running])
    app = make_app(client)
    async with app.run_test(size=(140, 40)) as pilot:
        await settled(app)
        await pilot.press("4")
        await refresh(pilot)
        assert client.event_requests == [f"0512-{n:02d}" for n in range(10)]


def _compute_panel(app: BricktopApp) -> str:
    return str(app.query_one("#compute-detail-content", Static).visual)


@pytest.mark.asyncio
async def test_events_of_the_cluster_under_the_cursor_are_read_once_it_rests(
    monkeypatch,
):
    monkeypatch.setattr("bricktop.app.PANEL_EVENTS_DEBOUNCE_SECONDS", 0.1)
    names = ("alpha", "beta", "gamma")
    client = StubClient(
        [cluster_row(f"c-{n}", m) for n, m in enumerate(names)],
        [],
        warehouses=[warehouse_row(name="zeta")],
    )
    client.events = [ClusterEventRow(now_ms(), "RESIZING", "workers 2->4", "")]
    clock = FakeClock(1000.0)
    app = make_app(client, clock=clock)
    async with app.run_test(size=(140, 40)) as pilot:
        await settled(app)
        await pilot.pause(0.2)
        assert client.event_requests == []

        await pilot.press("2")
        await eventually(lambda: client.event_requests == ["c-0"])
        await settled(app)
        assert "RESIZING workers 2->4" in _compute_panel(app)
        # Over a row on the way: only the row the cursor rests on is read. The
        # wait is longer than the pilot's spacing between two keys can be.
        monkeypatch.setattr("bricktop.app.PANEL_EVENTS_DEBOUNCE_SECONDS", 0.5)
        await pilot.press("down", "down")
        await eventually(lambda: len(client.event_requests) == 2)
        await settled(app)
        assert client.event_requests == ["c-0", "c-2"]
        monkeypatch.setattr("bricktop.app.PANEL_EVENTS_DEBOUNCE_SECONDS", 0.1)
        # Back within the hold, the events held are shown with no request.
        await pilot.press("ctrl+home")
        await pilot.pause()
        assert client.event_requests == ["c-0", "c-2"]
        assert "RESIZING workers 2->4" in _compute_panel(app)

        # Held longer than that, a tick reads them again; r reads at once.
        clock.now += PANEL_EVENTS_HOLD_SECONDS + 1
        app._tick()
        await settled(app)
        assert client.event_requests == ["c-0", "c-2", "c-0"]
        await refresh(pilot)
        assert client.event_requests == ["c-0", "c-2", "c-0", "c-0"]
        # A filter that leaves another cluster under the cursor reads that one.
        await pilot.press("/", *"gam")
        await eventually(lambda: len(client.event_requests) == 5)
        await settled(app)
        assert client.event_requests == ["c-0", "c-2", "c-0", "c-0", "c-2"]
        assert "RESIZING workers 2->4" in _compute_panel(app)

        # A warehouse has no events to read: not once the cursor rests on it,
        # nor on r.
        await pilot.press("escape", "ctrl+end")
        await pilot.pause(0.2)
        await refresh(pilot)
        assert len(client.event_requests) == 5
        assert "zeta" in _compute_panel(app)


@pytest.mark.asyncio
async def test_events_that_cannot_be_read_are_one_dim_line_and_no_error(caplog):
    client = StubClient()

    def fail(cluster_id: str, limit: int) -> list[ClusterEventRow]:
        client.event_requests.append(cluster_id)
        raise RuntimeError("no events today")

    client.fetch_cluster_events = fail
    app = make_app(client)
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        await pilot.press("2")
        await eventually(lambda: client.event_requests)
        await settled(app)
        # Held as events are, the failure is not read again on the next tick.
        app._tick()
        await settled(app)
        assert client.event_requests == ["0512-abc"]
        lines = _compute_panel(app).splitlines()
        tail = lines[lines.index("recent events") + 1 :]
        assert len(tail) == 1 and "could not be read" in tail[0]
        assert app.last_error == "" and toasts(app) == []
    # One line in the log, without a traceback.
    logged = [r for r in caplog.records if "no events today" in r.getMessage()]
    assert [(r.levelname, r.exc_info) for r in logged] == [("WARNING", None)]


def _shown(table: DataTable) -> list[str]:
    """The What and Name of each row of table, as the screen shows them."""
    rows = table_text(table).splitlines()[1:]
    return [" ".join(row.split()[:2]) for row in rows if row.strip()]


@pytest.mark.asyncio
async def test_now_tab_and_cards_show_what_needs_attention_and_what_runs():
    now = now_ms()
    failed = failed_run(
        1,
        run_name="load",
        end_time_ms=now - HOUR_MS,
        termination_code="RUN_EXECUTION_ERROR",
        # Longer than the pane is wide.
        termination_message="ValueError: bad input" + " in the next row" * 20,
    )
    long_ago = failed_run(2, end_time_ms=now - 30 * HOUR_MS)
    running = run_row(3, run_name="train", start_time_ms=now - 20 * MINUTE_MS)
    queued = run_row(
        4,
        "QUEUED",
        run_name="rollup",
        start_time_ms=now - 5 * MINUTE_MS,
        queue_reason="Max concurrent runs",
    )
    # Its job usually takes 40 minutes, so after 2h10m it runs long.
    rebuild = run_row(
        5, run_name="rebuild", job_id=77, start_time_ms=now - 130 * MINUTE_MS
    )
    usual = run_row(6, job_id=77, start_time_ms=now - DAY_MS)
    usual = ended_run(usual, "SUCCESS", end_time_ms=now - DAY_MS + 40 * MINUTE_MS)
    # With auto-stop off, as the helper leaves it.
    idle = idle_cluster(192 * MINUTE_MS, "c-1", name="adhoc")
    busy = cluster_row(
        "c-2", "shared", start_time_ms=now - 9 * HOUR_MS, last_activity_ms=now
    )
    stopped = cluster_row("c-3", "stopped", "TERMINATED")
    client = StubClient(
        [idle, busy, stopped],
        [failed, long_ago, running, queued, rebuild],
        warehouses=[warehouse_row(), warehouse_row("w-2", "other", creator=OTHER)],
    )
    client.job_runs[77] = [usual] * 5
    app = make_app(client)
    async with app.run_test(size=(140, 40)) as pilot:
        attention = app.query_one("#now-attention-table", DataTable)
        up = app.query_one("#now-running-table", DataTable)

        def cards() -> list[tuple[int, bool]]:
            """The value of each card, and whether it is shown as an alert."""
            ids = ("#card-runs", "#card-failed", "#card-idle", "#card-compute")
            found = [app.query_one(card, StatCard) for card in ids]
            return [(card.value, card.has_class("alert")) for card in found]

        # Once the history of its job has been read as well.
        await settled(app)
        await pilot.pause()
        assert _shown(attention) == ["run load", "run rebuild", "cluster adhoc"]
        text = table_text(attention)
        assert "RUN_EXECUTION_ERROR - ValueError: bad input" in text
        (adhoc,) = [line for line in text.splitlines() if "adhoc" in line]
        assert "3h ago" in adhoc and "idle 3h12m, auto-stop off" in adhoc
        (long,) = [line for line in text.splitlines() if "rebuild" in line]
        assert "2h ago" in long
        # A warning, in the colour of a hint there and on the Runs tab.
        why = attention.get_cell("run:5", "Why")
        assert (str(why), why.style) == ("running 2h10m, usually 40m", "yellow")
        runs = app.query_one("#runs-table", DataTable)
        assert runs.get_cell("5", "Duration").style == "yellow"
        # The reason is cut off at the edge of the pane: nothing scrolls sideways.
        assert attention.virtual_size.width > attention.size.width
        assert not attention.show_horizontal_scrollbar
        await eventually(lambda: app.focused is attention)
        await pilot.press("end")
        assert attention.scroll_x == 0
        # The newest run first, then the cluster that has been up the longest,
        # and the warehouse in scope last.
        assert _shown(up) == [
            "run rollup",
            "run train",
            "run rebuild",
            "cluster shared",
            "cluster adhoc",
            "warehouse reporting",
        ]
        text = table_text(up)
        assert "Max concurrent runs" in text
        assert text.split()[-6:] == ["RUNNING", "-", "-", "-", "/", "10m"]
        assert cards() == [(3, False), (1, True), (1, True), (3, False)]

        client.runs, client.clusters, client.warehouses = [running], [busy], []
        await refresh(pilot)
        assert cards() == [(1, False), (0, False), (0, False), (1, False)]
        # Warehouses that land after the clusters count at once, and add no
        # point: the sparkline has one for each of the two refreshes. Nor does
        # the read of a history add one to the cards of the runs.
        app._apply_warehouses([warehouse_row()], ME)
        assert cards()[-1] == (2, False)
        for card in ("#card-compute", "#card-runs"):
            points = app.query_one(f"{card} Sparkline", Sparkline).data
            assert sum(map(bool, points)) == 2, card


@pytest.mark.asyncio
@pytest.mark.parametrize(("flag", "reads"), [(True, 1), (False, 0)])
async def test_job_history_is_read_only_with_the_option_and_fails_quietly(
    flag, reads, caplog
):
    # A submitted run has a job id, but no job to read the history of.
    submitted = run_row(2, job_id=43, run_type="SUBMIT_RUN")
    client = StubClient(runs=[submitted, *sample_runs()])
    client.errors["fetch_job_runs"] = RuntimeError("no [/] history")
    clock = FakeClock(1000.0)
    app = make_app(client, clock=clock, flag_long_runs=flag)
    async with app.run_test(size=(140, 40), notifications=True):
        await settled(app)
        assert client.calls.count("fetch_job_runs") == reads
        assert (app.last_error, app._errors, toasts(app)) == ("", {}, [])
        # The read that failed is over, so the job is read again after its hold.
        clock.now += FAILED_HOLD_SECONDS + 1
        app._tick()
        await settled(app)
        assert client.calls.count("fetch_job_runs") == 2 * reads
    logged = [r for r in caplog.records if "no [/] history" in r.getMessage()]
    told = [(r.levelname, r.args[0]) for r in logged]
    assert told == [("WARNING", 42)] * 2 * reads


@pytest.mark.asyncio
async def test_a_batch_of_history_reads_started_before_another_is_read_too():
    client = StubClient(runs=[run_row(job, job_id=job) for job in range(1, 12)])
    app = make_app(client)
    async with app.run_test(size=(140, 40)):
        # Five a refresh: the first five, then two batches before either starts.
        await settled(app)
        app._read_histories()
        app._read_histories()
        await settled(app)
        assert client.calls.count("fetch_job_runs") == 11


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "focused"),
    [("FAILED", "#now-attention-table"), ("SUCCESS", "#now-running-table")],
)
async def test_now_tab_comes_up_with_the_focus_on_needs_attention_if_it_has_rows(
    result, focused
):
    ended = ended_run(run_row(1), result, end_time_ms=now_ms() - HOUR_MS)
    app = make_app(StubClient(runs=[ended, *sample_runs()]))
    async with app.run_test(size=(140, 40)) as pilot:
        table = app.query_one(focused, DataTable)
        compute = app.query_one("#compute-table", DataTable)
        await settled(app)
        # At the start the tab is up before its rows, later it comes up with them.
        await eventually(lambda: app.focused is table)
        await pilot.press("2")
        await eventually(lambda: app.focused is compute)
        await pilot.press("1")
        await eventually(lambda: app.focused is table)
        # A table with nothing to show says so, where its first row would be.
        line = app.query_one("#now-attention .empty-state", Static)
        assert line.display is (result == "SUCCESS")


@pytest.mark.asyncio
async def test_now_tab_leaves_the_focus_where_the_user_has_moved_the_cursor():
    client = StubClient()
    app = make_app(client)
    async with app.run_test(size=(140, 40)) as pilot:
        await settled(app)
        # Nothing needs attention, so the keys go to Running.
        await pilot.press("down")
        client.runs = [failed_run(1), *client.runs]
        await refresh(pilot)
        assert app.query_one("#now-attention-table", DataTable).row_count == 1
        assert app.focused is app.query_one("#now-running-table", DataTable)


@pytest.mark.asyncio
async def test_now_tab_waits_for_clusters_and_runs_then_says_why_it_is_empty():
    stopped = cluster_row(state="TERMINATED")
    client = StubClient([stopped], [])
    app = make_app(client)

    def line(pane: str) -> str:
        return str(app.query_one(f"#{pane} .empty-state", Static).visual)

    client.scanning.clear()
    try:
        async with app.run_test(size=(140, 40)) as pilot:
            compute = app.query_one("#compute-table", DataTable)
            await eventually(lambda: compute.row_count == 1)
            assert line("now-attention") == line("now-running") == "Loading..."
            client.scanning.set()
            await settled(app)
            mine = " in scope mine. Press m to widen the scope."
            assert line("now-attention") == f"Nothing needs attention{mine}"
            assert line("now-running") == f"Nothing is running{mine}"
            await pilot.press("m")
            assert line("now-running") == "Nothing is running in scope everyone."
    finally:
        client.scanning.set()


@pytest.mark.asyncio
async def test_m_cycles_the_scope_and_every_view_follows_it():
    mine, _ = sample_clusters()
    theirs = dataclasses.replace(
        mine, cluster_id="0512-xyz", name="their-cluster", creator=OTHER
    )
    (run,) = sample_runs()
    their_run = dataclasses.replace(run, run_id=7, run_name="their-run", creator=OTHER)
    # Long runs started before the window, so no list has them once they end.
    long_run = dataclasses.replace(
        run, run_id=8, run_name="backfill", start_time_ms=now_ms() - 4 * DAY_MS
    )
    their_long_run = dataclasses.replace(long_run, run_id=9, creator=OTHER)
    their_failure = ended_run(
        their_run,
        "FAILED",
        run_id=10,
        run_name="their-failure",
        end_time_ms=now_ms() - HOUR_MS,
    )
    # The user's own warehouse is stopped, so that it adds no line at the
    # start. The other one runs, so that coming into view on m would add a
    # line without the quiet reset.
    my_warehouse = warehouse_row("w-1", "bi", "STOPPED")
    their_warehouse = warehouse_row("w-2", "their-bi", "RUNNING", creator=OTHER)
    client = StubClient(
        [mine, theirs],
        [run, their_run, long_run, their_long_run, their_failure],
        warehouses=[my_warehouse, their_warehouse],
    )
    client.truncated = True
    client.finished[8] = dataclasses.replace(
        long_run, lifecycle_state="TERMINATED", end_time_ms=now_ms() - HOUR_MS
    )
    app = make_app(client, run_window_hours=24)
    async with app.run_test(size=(140, 40)) as pilot:
        scope = app.query_one("#header-scope", Static)
        feed = app.query_one("#now-activity-pane #activity-log", RichLog)
        note = app.query_one("#runs-truncated", Static)
        runs_table = app.query_one("#runs-table", DataTable)
        attention = app.query_one("#now-attention-table", DataTable)

        def counts() -> tuple[int, ...]:
            """Rows of the two tables, then the compute, run and failed cards."""
            tables = ("#compute-table", "#runs-table")
            cards = ("#card-compute", "#card-runs", "#card-failed")
            return (
                *(app.query_one(table, DataTable).row_count for table in tables),
                *(app.query_one(card, StatCard).value for card in cards),
            )

        def run_keys() -> list[str | None]:
            return [row.key.value for row in runs_table.ordered_rows]

        await settled(app)
        # A line each for the user's own cluster and two runs, all running.
        assert len(feed.lines) == 3
        assert "mine" in str(scope.visual)
        assert counts() == (2, 2, 1, 2, 0)
        assert attention.row_count == 0
        assert note.display

        # The long runs end and leave the lists. The one in scope is looked
        # up, once, and stays in the table.
        client.runs = [run, their_run, their_failure]
        for _ in range(2):
            await refresh(pilot)
            assert run_keys() == ["884213", "8"]
            assert counts() == (2, 2, 1, 1, 0)
        assert client.lookups == [8]
        # Its end gets a line.
        assert len(feed.lines) == 4

        # With no fetch getting through, the change shows the rows the app
        # kept, and the ones that come into view get no line. The long run
        # went with the tracker of the scope before.
        client.answering.clear()
        # No tag setting, so the key goes past tagged.
        await pilot.press("m")
        assert "everyone" in str(scope.visual)
        assert counts() == (4, 3, 3, 2, 1)
        assert "8" not in run_keys()
        # The failure of the other user is on the Now tab as well.
        assert [row.key.value for row in attention.ordered_rows] == ["run:10"]
        assert len(feed.lines) == 4

        # The refresh the change started finds a state change of a cluster and
        # one of a warehouse, which do get a line each, and a list of the
        # active runs that was not cut off.
        client.clusters = [mine, dataclasses.replace(theirs, state="RESIZING")]
        client.warehouses = [
            my_warehouse,
            dataclasses.replace(their_warehouse, state="STOPPING"),
        ]
        client.truncated = False
        client.answering.set()
        await settled(app)
        assert len(feed.lines) == 6
        assert not note.display
        assert counts() == (4, 3, 2, 2, 1)

        await pilot.press("m")
        assert "mine" in str(scope.visual)
        assert counts() == (2, 1, 1, 1, 0)
        assert attention.row_count == 0
        await settled(app)
        assert counts() == (2, 1, 1, 1, 0)
        assert client.lookups == [8]
        # The configured window was scanned at the start, on each r and on
        # each scope change.
        assert client.windows == [DAY_MS] * 5


@pytest.mark.asyncio
async def test_window_is_scanned_once_a_minute_or_on_r_and_active_runs_every_tick():
    client = StubClient()
    clock = [0.0]
    app = make_app(client, clock=lambda: clock[0])

    def counts() -> tuple[int, int]:
        """How often each query has been sent."""
        calls = client.calls
        return calls.count("fetch_recent_runs"), calls.count("fetch_active_runs")

    async def tick(seconds: float) -> tuple[int, int]:
        """Refresh at that time; how often each query has been sent by then."""
        clock[0] = seconds
        app._tick()
        await settled(app)
        return counts()

    # A tick while the first scan is in flight starts no other and shows no
    # runs until that one lands.
    client.scanning.clear()
    async with app.run_test(size=(140, 40)) as pilot:
        await eventually(lambda: counts() == (1, 0))
        assert await tick(5) == (1, 0)
        client.scanning.set()
        await eventually(lambda: app.query_one("#card-runs", StatCard).value == 1)
        # The run ends after the scan, so the scan held still has it as running.
        (run,) = client.runs
        ended = dataclasses.replace(run, lifecycle_state="TERMINATED")
        client.runs, client.finished[run.run_id] = [ended], ended

        assert await tick(10) == (1, 2)
        assert app.query_one("#card-runs", StatCard).value == 0
        assert await tick(WINDOW_RESCAN_SECONDS) == (1, 3)
        assert await tick(WINDOW_RESCAN_SECONDS + 1) == (2, 4)
        await refresh(pilot)
        assert counts() == (3, 5)
        assert client.lookups == [run.run_id]

        # Nor does a tick while a later scan is in flight, though the one held
        # is due by then. The one that lands is held from when it began.
        client.scanning.clear()
        clock[0] = 130
        app._tick()
        await eventually(lambda: counts() == (4, 5))
        assert await tick(140) == (4, 6)
        client.scanning.set()
        await eventually(lambda: counts() == (4, 7))
        assert await tick(190) == (4, 8)
        # A scan that failed is tried again on the next tick.
        client.errors["fetch_recent_runs"] = RuntimeError("timed out")
        assert await tick(191) == (5, 8)
        del client.errors["fetch_recent_runs"]
        assert await tick(192) == (6, 9)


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
    app = make_app()
    async with app.run_test(size=size) as pilot:
        header = app.query_one(HeaderBar)
        await settled(app)
        await pilot.pause()
        assert app.screen.classes == classes
        # A short screen has no room for the cards or for the feed of the Now tab.
        assert app.query_one("#stat-row").display is stats
        assert app.query_one("#now-activity-pane").display is stats
        # The header line as the screen shows it, after any cut.
        line = screen_text(app).splitlines()[0]
        assert header.user_name in line
        assert str(app.query_one("#header-scope", Static).visual) in line

        for key, name in [("2", "compute"), ("3", "runs")]:
            await pilot.press(key)
            await pilot.pause()
            table = app.query_one(f"#{name}-table-wrap")
            assert _detail_placement(app, name) == detail, name
            assert table.region.right <= size[0]
            if detail == "beside":
                # The stylesheet gives the table more room than an even split.
                panel = app.query_one(f"#{name}-detail")
                assert table.outer_size.width > 2 * panel.outer_size.width, name
