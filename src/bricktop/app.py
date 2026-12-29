"""BricktopApp: Textual App composition and the refresh tick."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from textual import work
from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.notifications import SeverityLevel
from textual.reactive import reactive
from textual.timer import Timer
from textual.widgets import DataTable, Footer, Static, TabbedContent, TabPane

from bricktop import clipboard, links, paths
from bricktop import config as cfg
from bricktop.activity import (
    ActivityEvent,
    StateDiffer,
    cluster_activity,
    cluster_labels,
    run_activity,
    run_labels,
    warehouse_activity,
    warehouse_labels,
)
from bricktop.notices import MAX_WATCHED, Notice, NoticeTracker
from bricktop.notify_command import run_command, split_command
from bricktop.scope import Scope, next_scope
from bricktop.screens.help import HelpScreen
from bricktop.screens.run_detail import RunDetailScreen
from bricktop.services.cli import is_cli_available
from bricktop.services.databricks import (
    ClusterEventRow,
    ClusterRow,
    RunRow,
    WarehouseRow,
)
from bricktop.services.durations import HISTORY_READ_RUNS, UsualDurations
from bricktop.services.events import HeldEvents
from bricktop.services.protocol import Client
from bricktop.services.run_detail import KeptDetails, RunDetail
from bricktop.services.runs import (
    WINDOW_RESCAN_SECONDS,
    RunLookups,
    RunsResult,
    RunTracker,
    WindowScan,
    combine_runs,
    look_up_runs,
    merge_runs,
)
from bricktop.services.text import short_error
from bricktop.summary import Summary, summarize
from bricktop.widgets.activity_pane import ActivityPane
from bricktop.widgets.compute_pane import RECENT_EVENTS, ComputePane
from bricktop.widgets.formatting import esc
from bricktop.widgets.header_bar import HeaderBar
from bricktop.widgets.now_pane import NowPane, NowTable
from bricktop.widgets.runs_pane import RunsPane
from bricktop.widgets.stat_cards import StatCardRow
from bricktop.widgets.table_pane import TablePane

log = logging.getLogger(__name__)

# How long the cursor of the Compute table rests on a cluster before its
# events are read for the panel, so that moving over several rows reads the
# last one only.
PANEL_EVENTS_DEBOUNCE_SECONDS = 0.3

# How long the events read for a cluster are shown again without a request.
PANEL_EVENTS_HOLD_SECONDS = 60

# Why a run has no detail when the client answers None.
NO_SUCH_RUN = "the workspace has no such run"

THEMES = (
    "textual-dark",
    "nord",
    "gruvbox",
    "tokyo-night",
    "dracula",
    "monokai",
    "ansi-dark",
    "ansi-light",
)


def _is_prod_host(host: str, patterns: list[str]) -> bool:
    if not host:
        return False
    h = host.lower()
    return any(p.lower() in h for p in patterns)


class BricktopApp(App):
    CSS_PATH = "bricktop.tcss"

    # The screen gets a class from each list by its size, and bricktop.tcss
    # fits the layout to split panes with them. No rule uses wide or tall:
    # they are there to end narrow and short.
    HORIZONTAL_BREAKPOINTS = [(0, "narrow"), (100, "wide")]
    VERTICAL_BREAKPOINTS = [(0, "short"), (24, "tall")]

    BINDINGS = [
        # First, which is where the footer has the Enter of a focused table.
        ("enter", "detail", "Detail"),
        ("q", "quit", "Quit"),
        ("question_mark", "help", "Help"),
        ("f", "freeze", "Freeze"),
        ("r", "refresh_now", "Refresh"),
        ("o", "open_selected", "Open"),
        ("y", "copy_link", "Copy link"),
        ("w", "watch", "Watch"),
        ("slash", "filter", "Filter"),
        ("m", "cycle_scope", "Scope"),
        ("plus,equals_sign", "bump_rate(1)", "Slower"),
        ("minus", "bump_rate(-1)", "Faster"),
        ("t", "cycle_theme", "Theme"),
        ("1", "show_tab('tab-now')", "Now"),
        ("2", "show_tab('tab-compute')", "Compute"),
        ("3", "show_tab('tab-runs')", "Runs"),
        ("4", "show_tab('tab-activity')", "Activity"),
    ]

    refresh_seconds: reactive[int] = reactive(cfg.DEFAULT_REFRESH_SECONDS)
    paused: reactive[bool] = reactive(False)
    last_error: reactive[str] = reactive("")

    def __init__(
        self,
        config: cfg.Config,
        client_factory: Callable[..., Client],
        config_path: Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        sign_in: str = "",
        demo: bool = False,
    ) -> None:
        super().__init__()
        self._config = config
        self._config_path = config_path
        self._client_factory = client_factory
        self._client: Client | None = None
        # The command that signs this session in; empty when it has a token.
        self._sign_in = sign_in
        # Over sample data: nothing is saved and no browser is opened.
        self._demo = demo
        self._connecting = False
        self._early_transport = ""
        self._host = config.workspace.host
        self._timer = None
        ui = config.ui
        # The user is unknown until the first fetch hands the name over.
        self._scope = Scope(ui.scope, "", ui.tag_prefix, ui.tag_user)
        # The fetch, each tracker and the Runs tab all go by this one value. It
        # stays the same while the app runs, so a worker may read it.
        self._run_window_ms = ui.run_window_ms
        self._run_tracker = RunTracker(self._run_window_ms)
        # The latest fetches as they came, whatever the scope; None before the
        # first. A scope change shows them again without waiting for a fetch.
        self._clusters: list[ClusterRow] | None = None
        self._warehouses: list[WarehouseRow] | None = None
        self._runs: RunsResult | None = None
        # The latest scan of the run window. The runs workers share it and can
        # overlap, and it has a lock of its own, so a worker may use it.
        self._window_scan = WindowScan(WINDOW_RESCAN_SECONDS, clock)
        # The clusters, the warehouses and the runs in scope as last shown. The
        # Now tab and the stat cards sum up all three; the fetch of feed events
        # goes by the clusters.
        self._cluster_rows: list[ClusterRow] = []
        self._warehouse_rows: list[WarehouseRow] = []
        self._run_rows: list[RunRow] = []
        self._cluster_differ: StateDiffer[ClusterRow] = StateDiffer(
            key=lambda r: r.cluster_id, state=lambda r: r.state
        )
        self._warehouse_differ: StateDiffer[WarehouseRow] = StateDiffer(
            key=lambda r: r.warehouse_id, state=lambda r: r.state
        )
        self._run_differ: StateDiffer[RunRow] = StateDiffer(
            key=lambda r: str(r.run_id), state=lambda r: r.shown_state
        )
        # The details of runs that had ended when they were loaded.
        self._details = KeptDetails()
        # Whether runs far longer than their job usually takes are flagged;
        # without it no history is read.
        self._flag_long_runs = ui.flag_long_runs
        # How long the runs of each job read usually take. It has a lock of its
        # own, so the worker that reads the histories may end its reads in it.
        self._usual = UsualDurations(clock)
        # The events of the Compute panel: those held for each cluster, and
        # the read under way.
        self._panel_events = HeldEvents(PANEL_EVENTS_HOLD_SECONDS, clock)
        # The wait for the cursor to rest before a read of panel events.
        self._panel_events_timer: Timer | None = None
        # What has been announced. It is fed what a fetch holds, never what
        # is on show, so a change of scope is no news to it.
        self._notices = NoticeTracker()
        # notify_command as arguments, split when the app starts; empty when
        # there is no command to run.
        self._notify_argv: list[str] = []
        self._error_toast_seen: set[str] = set()
        # What the banner says of each source (identity, clusters, runs,
        # setup) whose last attempt failed, the most recent failure last.
        self._errors: dict[str, str] = {}
        self.refresh_seconds = max(
            cfg.MIN_REFRESH_SECONDS,
            min(cfg.MAX_REFRESH_SECONDS, config.ui.refresh_seconds),
        )

    # composition

    def compose(self) -> ComposeResult:
        yield HeaderBar(id="header-bar")
        yield Static("", id="error-banner", markup=True)
        yield StatCardRow(id="stat-row")
        with TabbedContent(id="tabs", initial="tab-now"):
            with TabPane("Now", id="tab-now"):
                yield NowPane(id="now")
            with TabPane("Compute", id="tab-compute"):
                yield ComputePane(id="compute")
            with TabPane("Runs", id="tab-runs"):
                yield RunsPane(id="runs", window_ms=self._run_window_ms)
            with TabPane("Activity", id="tab-activity"):
                yield Vertical(ActivityPane(id="activity"), id="activity-wrap")
        yield Footer()

    def watch_last_error(self, _old: str, new: str) -> None:
        try:
            banner = self.query_one("#error-banner", Static)
        except Exception:  # noqa: BLE001
            return
        if new:
            details = f"see `bricktop doctor` or {esc(paths.LOG_FILE)} for details"
            # Without a client the error is a failed setup, which r tries again.
            if self._client is None and self._sign_in:
                # A session without a token gets out by signing in, so that
                # leads and the reason follows.
                steps = f"run `{esc(self._sign_in)}` in another terminal, then press r"
                if not is_cli_available():
                    steps = f"install the Databricks CLI first, then {steps}"
                banner.update(
                    f"[b red]! To sign in, {steps}[/]  [dim]{esc(new)}; {details}[/]"
                )
            else:
                retry = "press r to retry; " if self._client is None else ""
                banner.update(f"[b red]! {esc(new)}[/]  [dim]{retry}{details}[/]")
            banner.add_class("visible")
        else:
            banner.update("")
            banner.remove_class("visible")

    def on_mount(self) -> None:
        self.title = "bricktop"
        header = self.query_one(HeaderBar)
        header.user_name = "..."
        header.is_demo = self._demo
        header.scope = self._scope.name
        header.refresh_seconds = self.refresh_seconds
        self._show_host(self._config.workspace.host)
        self._split_notify_command()
        self._connect()

    def _show_host(self, host: str) -> None:
        self._host = host
        self.sub_title = host
        header = self.query_one(HeaderBar)
        header.workspace_host = host or "(no host)"
        header.is_prod = _is_prod_host(host, self._config.ui.prod_host_patterns)

    def _split_notify_command(self) -> None:
        """Split notify_command into its arguments, once for the session."""
        self._notify_argv, ignored = split_command(self._config.ui.notify_command)
        if ignored:
            log.warning("notify_command ignored: %s", ignored)
            self._toast(f"notify_command ignored: {ignored}", "warning")

    def _connect(self) -> None:
        """Start building the client, unless an attempt is already in flight."""
        if self._connecting:
            return
        self._connecting = True
        self._early_transport = ""
        self._build_client()

    def _on_transport_change(self, name: str) -> None:
        self._call_from_worker(self._apply_transport_change, name)

    def _apply_transport_change(self, name: str) -> None:
        if self._client is None:
            # Announced while the client is still being built. _apply_client
            # shows it, once there is a client host to show it next to.
            self._early_transport = name
            return
        try:
            self.notify(
                f"Active transport: {name}",
                title="bricktop",
                severity="information",
                timeout=6,
                markup=False,
            )
        except Exception:  # noqa: BLE001
            pass
        self.sub_title = f"{self._host} ({name})"

    # timer and tick

    def _reset_timer(self) -> None:
        if self._timer is not None:
            self._timer.stop()
        self._timer = self.set_interval(float(self.refresh_seconds), self._tick)

    def _tick(self) -> None:
        if self.paused or self._client is None:
            return
        self.refresh_now()

    def refresh_now(self, rescan_window: bool = False) -> None:
        """Start the fetches; rescan_window also scans the run window anew."""
        if self._client is None:
            return
        # Stat cards and the Now tab always need clusters, warehouses and runs,
        # so fetch all three every tick regardless of the active tab.
        self._fetch_me()
        self._fetch_clusters()
        self._fetch_warehouses()
        self._fetch_runs(
            self._scope, self._run_tracker, rescan_window, self._notices.watched
        )
        if self._active_tab() == "tab-activity":
            # Chosen and labelled here because a worker thread must not read
            # app state.
            labels = cluster_labels(self._cluster_rows)
            running = [
                (r.cluster_id, labels[r.cluster_id])
                for r in self._cluster_rows
                if r.state == "RUNNING"
            ][:10]
            self._fetch_feed_events(running)
        if self._panel_events_timer is None:
            # Not while the cursor is on its way: the wait ends in a read.
            self._load_panel_events()
        screen = self._detail_screen()
        if screen is not None and screen.run.is_active:
            # The tasks of the run on show move on as the rows underneath do.
            self._fetch_run_detail(screen.run_id)

    def _active_tab(self) -> str:
        try:
            return self.query_one(TabbedContent).active or ""
        except Exception:  # noqa: BLE001
            return ""

    def _detail_screen(self, on_top: bool = False) -> RunDetailScreen | None:
        """The detail screen of a run while it is open; on_top: while it is on top.

        Another screen, such as the help or the command palette, can be over
        it. The keys go to the screen on top, so whatever acts on a key asks
        for on_top.
        """
        # Not self.screen, which raises once a closing app has no screen left.
        stack = self.screen_stack
        screens = stack[-1:] if on_top else reversed(stack)
        return next((s for s in screens if isinstance(s, RunDetailScreen)), None)

    # worker entry points (run in threads; never touch widgets directly)

    def _shutting_down(self) -> bool:
        # exit() sets the return code at once; is_running covers a shutdown
        # that did not go through exit().
        return self.return_code is not None or not self.is_running

    def _call_from_worker(self, callback: Callable[..., None], *args: Any) -> None:
        """call_from_thread for a worker that may finish after the app has quit."""

        def apply() -> None:
            # Checked on the main thread too: the app can quit while this waits.
            if not self._shutting_down():
                callback(*args)

        if self._shutting_down():
            return
        try:
            self.call_from_thread(apply)
        except Exception:  # noqa: BLE001
            # The event loop can stop between the check above and the call.
            if not self._shutting_down():
                raise

    def _report_error(self, source: str, exc: BaseException) -> None:
        self.call_from_thread(self._apply_error, source, short_error(exc))

    @work(exclusive=True, thread=True, group="connect")
    def _build_client(self) -> None:
        try:
            client = self._client_factory(on_transport_change=self._on_transport_change)
        except Exception as exc:  # noqa: BLE001
            log.exception("client setup failed")
            self._call_from_worker(self._apply_setup_error, short_error(exc))
            return
        self._call_from_worker(self._apply_client, client)

    def _user_name(self) -> str | None:
        """Who the client is signed in as; None after reporting that it failed.

        For worker threads. The clients cache the name, so only the first
        call is a request.
        """
        assert self._client is not None
        try:
            return self._client.me()
        except Exception as exc:  # noqa: BLE001
            log.exception("me fetch failed")
            self._report_error("identity", exc)
            return None

    @work(exclusive=True, thread=True, group="me")
    def _fetch_me(self) -> None:
        name = self._user_name()
        if name is not None:
            self.call_from_thread(self._apply_me, name)

    @work(exclusive=True, thread=True, group="clusters")
    def _fetch_clusters(self) -> None:
        assert self._client is not None
        me = self._user_name()
        if me is None:
            return
        try:
            rows = self._client.fetch_all_purpose_clusters()
        except Exception as exc:  # noqa: BLE001
            log.exception("cluster fetch failed")
            self._report_error("clusters", exc)
            return
        self.call_from_thread(self._apply_clusters, rows, me)

    @work(exclusive=True, thread=True, group="warehouses")
    def _fetch_warehouses(self) -> None:
        assert self._client is not None
        me = self._user_name()
        if me is None:
            return
        try:
            rows = self._client.fetch_warehouses()
        except Exception as exc:  # noqa: BLE001
            # No banner and no toast: a workspace or a user that may not list
            # warehouses still has the clusters to see.
            log.warning("warehouse fetch failed: %s", short_error(exc))
            return
        self.call_from_thread(self._apply_warehouses, rows, me)

    @work(exclusive=True, thread=True, group="runs")
    def _fetch_runs(
        self,
        scope: Scope,
        tracker: RunTracker,
        rescan_window: bool,
        watched: frozenset[int],
    ) -> None:
        """Fetch the runs and settle the ones in scope through tracker.

        scope and tracker are the app's own as they were when the refresh
        began. rescan_window asks for a new scan of the window even when the
        one held is not due yet or another scan is in flight. watched holds
        the ids of the watched runs: each that neither the lists nor tracker
        has is looked up by id, and a lookup that raises is handed over with
        its reason.
        """
        client = self._client
        assert client is not None
        me = self._user_name()
        if me is None:
            return
        scope = dataclasses.replace(scope, me=me)
        try:
            # The window first: combine_runs needs the active runs to be the
            # later of the two.
            window = self._window_scan.get(
                lambda: client.fetch_recent_runs(self._run_window_ms), rescan_window
            )
            if window is None:
                # The first scan is still in flight, and the worker that
                # started it shows the runs once it lands.
                return
            result = combine_runs(window, client.fetch_active_runs())
            now_ms = int(time.time() * 1000)
            in_scope = [r for r in result.rows if scope.matches_run(r)]
            rows = tracker.settle(in_scope, client.fetch_run, now_ms)
        except Exception as exc:  # noqa: BLE001
            log.exception("runs fetch failed")
            self._report_error("runs", exc)
            return
        # A watched run that ended can be on neither list: it started before
        # the window, or the scan is not due yet.
        listed = {r.run_id for r in result.rows} | {r.run_id for r in rows}
        lookups = look_up_runs(sorted(watched - listed), client.fetch_run)
        for run_id, reason in lookups.unreadable.items():
            # The tracker gives the watch up once this keeps happening.
            log.warning("lookup of watched run %s failed: %s", run_id, reason)
        self.call_from_thread(self._apply_runs, result, rows, scope, lookups)

    # Not exclusive: due() never hands out a job being read, so batches never
    # overlap, and a batch cancelled before its thread starts would leave its
    # jobs marked as being read for good.
    @work(thread=True, group="job-runs")
    def _fetch_job_runs(self, reads: list[tuple[int, float]]) -> None:
        """Read the history of each job in reads, paired with when its read began.

        Each read is ended in the usual durations, one that raised as failed;
        then the runs on show are shown again with what is usual now.
        """
        assert self._client is not None
        for job_id, began in reads:
            runs: list[RunRow] | None = None
            try:
                runs = self._client.fetch_job_runs(job_id, HISTORY_READ_RUNS)
            except Exception as exc:  # noqa: BLE001
                # No banner and no toast: the runs show without the flag.
                reason = short_error(exc)
                log.warning("history read of job %s failed: %s", job_id, reason)
            self._usual.end(job_id, runs, began)
        self.call_from_thread(self._apply_job_runs)

    @work(exclusive=True, thread=True, group="feed-events")
    def _fetch_feed_events(self, running: list[tuple[str, str]]) -> None:
        """Fetch the events of each (cluster id, feed label) pair in running."""
        assert self._client is not None
        events: list[ActivityEvent] = []
        for cid, label in running:
            try:
                raw = self._client.fetch_cluster_events(cid, limit=10)
            except Exception as exc:  # noqa: BLE001
                # No banner and no toast: the feed goes on without them.
                reason = short_error(exc)
                log.warning("events fetch of cluster %s failed: %s", cid, reason)
                continue
            for r in raw:
                events.append(
                    ActivityEvent(
                        timestamp_ms=r.timestamp_ms,
                        key=cid,
                        entity=label,
                        kind="CLUSTER",
                        summary=r.line,
                    )
                )
        if events:
            self.call_from_thread(self._apply_feed_events, events)

    @work(exclusive=True, thread=True, group="panel-events")
    def _fetch_panel_events(self, cluster_id: str, began: float) -> None:
        """Read the latest events of one cluster; a failure is told as None."""
        assert self._client is not None
        events: tuple[ClusterEventRow, ...] | None = None
        try:
            events = tuple(
                self._client.fetch_cluster_events(cluster_id, limit=RECENT_EVENTS)
            )
        except Exception as exc:  # noqa: BLE001
            # Like the events of the Activity feed: no banner and no toast.
            reason = short_error(exc)
            log.warning("events fetch of cluster %s failed: %s", cluster_id, reason)
        self.call_from_thread(self._apply_panel_events, cluster_id, events, began)

    @work(exclusive=True, thread=True, group="detail")
    def _fetch_run_detail(self, run_id: int) -> None:
        assert self._client is not None
        detail: RunDetail | None = None
        # Why there is no detail, for the screen to say.
        reason = NO_SUCH_RUN
        try:
            detail = self._client.fetch_run_detail(run_id)
        except Exception as exc:  # noqa: BLE001
            log.exception("run detail fetch failed")
            reason = short_error(exc)
        self.call_from_thread(self._apply_run_detail, run_id, detail, reason)

    # Not exclusive: the command of one notice must not cancel another's.
    @work(thread=True, group="notify")
    def _run_notify_command(self, argv: list[str]) -> None:
        """Run the user's command for one notice; a failure is told, not raised."""
        reason = run_command(argv)
        if reason:
            log.warning("notify_command failed: %s", reason)
            # The command can outlive the app by its whole timeout.
            self._call_from_worker(self._apply_notify_failure, reason)

    # appliers (main thread)

    def _apply_client(self, client: Client) -> None:
        self._connecting = False
        self._client = client
        self._set_error("setup", None)
        self._show_host(client.host or self._config.workspace.host)
        # The auto client starts on the CLI when the SDK client cannot be built,
        # and says so through active_transport instead of the callback.
        transport = self._early_transport
        if getattr(client, "active_transport", None) == "cli":
            transport = "cli"
        if transport:
            self._apply_transport_change(transport)
        self._reset_timer()
        self.refresh_now()

    def _set_error(self, source: str, text: str | None) -> None:
        """Keep text as the error of source; None drops it, for a success.

        The banner shows the most recent of the errors kept, so a source that
        succeeds takes no error off it but its own.
        """
        # Dropped first, so that a source failing again is the most recent.
        self._errors.pop(source, None)
        if text is not None:
            self._errors[source] = text
        self.last_error = next(reversed(self._errors.values()), "")

    def _apply_setup_error(self, message: str) -> None:
        self._connecting = False
        self._set_error("setup", f"setup: {message}")

    def _apply_error(self, source: str, message: str) -> None:
        reason = message.rstrip(".")
        self._set_error(
            source, f"Could not refresh {source}: {reason}. Showing the last data."
        )
        key = f"{source}::{message}"
        if key in self._error_toast_seen:
            return
        self._error_toast_seen.add(key)
        try:
            self.notify(
                message,
                title=f"{source} fetch failed",
                severity="error",
                timeout=10,
                markup=False,
            )
        except Exception:  # noqa: BLE001
            pass

    def _apply_me(self, user_name: str) -> None:
        self._set_error("identity", None)
        if not user_name:
            return
        self.query_one(HeaderBar).user_name = user_name

    def _apply_clusters(self, rows: list[ClusterRow], me: str) -> None:
        self._set_error("clusters", None)
        self._scope = dataclasses.replace(self._scope, me=me)
        self._clusters = rows
        self._show_clusters(rows)
        ours = self._notice_scopes()
        self._announce(
            self._notices.for_clusters(
                r for r in rows if any(s.matches_cluster(r) for s in ours)
            )
        )

    def _show_clusters(self, fetched: list[ClusterRow]) -> None:
        """Put the clusters of fetched that are in scope on every view of them."""
        rows = [r for r in fetched if self._scope.matches_cluster(r)]
        self._cluster_rows = rows
        self._show_compute()

        now_ms = int(time.time() * 1000)
        labels = cluster_labels(rows)
        transitions = self._cluster_differ.diff(rows)
        events = [
            e
            for t in transitions
            if (e := cluster_activity(t, labels[t.key], now_ms)) is not None
        ]
        if events:
            self._apply_feed_events(events)
        self.query_one(StatCardRow).push_clusters(self._show_summary())

    def _apply_warehouses(self, rows: list[WarehouseRow], me: str) -> None:
        self._scope = dataclasses.replace(self._scope, me=me)
        self._warehouses = rows
        self._show_warehouses(rows)

    def _show_warehouses(self, fetched: list[WarehouseRow]) -> None:
        """Put the warehouses of fetched that are in scope on every view of them."""
        rows = [r for r in fetched if self._scope.matches_cluster(r)]
        self._warehouse_rows = rows
        self._show_compute()

        now_ms = int(time.time() * 1000)
        labels = warehouse_labels(rows)
        transitions = self._warehouse_differ.diff(rows)
        events = [
            e
            for t in transitions
            if (e := warehouse_activity(t, labels[t.key], now_ms)) is not None
        ]
        if events:
            self._apply_feed_events(events)
        self.query_one(StatCardRow).show_warehouses(self._show_summary())

    def _show_compute(self) -> None:
        """Put the clusters and the warehouses in scope on the Compute tab.

        With none to show before the clusters have come once, the pane gets
        no scope, so that its empty line says they are loading rather than
        that there are none.
        """
        rows = [*self._cluster_rows, *self._warehouse_rows]
        scope = None if self._clusters is None and not rows else self._scope.name
        self.query_one(ComputePane).update_rows(rows, scope)

    def _apply_runs(
        self,
        result: RunsResult,
        rows: list[RunRow],
        scope: Scope,
        lookups: RunLookups,
    ) -> None:
        """Take a fetch of the runs: rows are those of result in scope, settled.

        lookups holds what looking the watched runs up by id brought.
        """
        self._set_error("runs", None)
        if scope.name != self._scope.name:
            # Fetched for the scope before a change. The refresh that change
            # started brings the rows of this one.
            return
        self._scope = scope
        self._runs = result
        self.query_one(RunsPane).show_truncated(result.truncated)
        self._show_runs(rows)
        if self._flag_long_runs:
            self._read_histories()
        ours = self._notice_scopes()
        # The whole fetch, since the scope on screen may leave out a run of
        # those two, and the settled rows over it: only they have a long run
        # that has ended, which the tracker looked up. The watched runs are
        # anyone's.
        fetched = merge_runs(merge_runs(result.rows, rows), lookups.found)
        # A watch dropped while the fetch was under way is no longer here.
        watched = self._notices.watched
        notices = self._notices.for_runs(
            (
                r
                for r in fetched
                if r.run_id in watched or any(s.matches_run(r) for s in ours)
            ),
            gone=lookups.gone,
            unreadable=lookups.unreadable,
        )
        if self._notices.watched != watched:
            self._show_watched()
        self._announce(notices)

    def _read_histories(self) -> None:
        """Start reading the histories due of the jobs of the active runs on show."""
        # Newest run first: the runs on show come in that order.
        active = (r for r in self._run_rows if r.is_active)
        due = self._usual.due(r.job_id for r in active if r.job_id is not None)
        if due:
            self._fetch_job_runs([(job, self._usual.begin(job)) for job in due])

    def _apply_job_runs(self) -> None:
        """Show the runs on show again, with the usual durations just read."""
        self._show_runs(self._run_rows, fetched=False)

    def _with_usual(self, row: RunRow) -> RunRow:
        """row with the usual duration held for its job when it is active.

        A run that is not active, or of no job, has none: RunRow.is_long
        relies on that.
        """
        usual = None
        if row.is_active and row.job_id is not None:
            usual = self._usual.usual(row.job_id)
        if usual == row.usual_seconds:
            return row
        return dataclasses.replace(row, usual_seconds=usual)

    def _show_runs(self, rows: list[RunRow], fetched: bool = True) -> None:
        """Put rows, the runs in scope, on every view of them.

        Every path that shows runs comes here, so each active run carries the
        usual duration of its job alike. fetched says that rows come from a
        fetch, which adds a point to the cards of the runs; showing the runs
        again with what is usual adds none.
        """
        rows = [self._with_usual(r) for r in rows]
        self._run_rows = rows
        self.query_one(RunsPane).update_rows(rows, self._scope.name)

        now_ms = int(time.time() * 1000)
        labels = run_labels(rows)
        transitions = self._run_differ.diff(rows)
        events = [
            e
            for t in transitions
            if (e := run_activity(t, labels[t.key], now_ms)) is not None
        ]
        if events:
            self._apply_feed_events(events)
        summary = self._show_summary()
        if fetched:
            self.query_one(StatCardRow).push_runs(summary)

    def _show_summary(self) -> Summary:
        """Sum up the rows in scope as of now and show that on the Now tab.

        The tab waits until the clusters and the runs have each come once:
        a sum of one kind alone would say, for one, that nothing failed
        before any run has been read. The warehouses count as none until they
        come: a user who may not list them would wait for ever.

        Returned for the stat cards: the caller pushes those of its own kind
        of rows, so each card gets one point per fetch of its data.
        """
        now_ms = int(time.time() * 1000)
        summary = summarize(
            self._cluster_rows,
            self._run_rows,
            now_ms,
            warehouses=self._warehouse_rows,
        )
        if self._clusters is not None and self._runs is not None:
            self.query_one(NowPane).update_summary(summary, self._scope.name)
        return summary

    def _notice_scopes(self) -> list[Scope]:
        """Scope mine and scope tagged, with the user and tag settings in use.

        Notices are for the work those two match, whatever scope is on screen.
        """
        names = ("mine", "tagged")
        return [dataclasses.replace(self._scope, name=name) for name in names]

    def _announce(self, notices: list[Notice]) -> None:
        """Tell the notices of one fetch: a toast each, one bell, the command."""
        for notice in notices:
            self.notify(
                notice.message,
                title="bricktop",
                severity=notice.severity,
                timeout=10,
                markup=False,
            )
            if self._notify_argv:
                # One more argument and no shell, so nothing in a name is run.
                self._run_notify_command([*self._notify_argv, notice.message])
        if notices:
            self.bell()

    def _apply_notify_failure(self, reason: str) -> None:
        """Say that notify_command failed, the first time in a session only."""
        if "notify_command" in self._error_toast_seen:
            return
        self._error_toast_seen.add("notify_command")
        self._toast(f"notify_command failed: {reason}", "warning")

    def _apply_feed_events(self, events: list[ActivityEvent]) -> None:
        for feed in ("#activity", "#now-activity-pane"):
            self.query_one(feed, ActivityPane).merge(events)

    def _apply_panel_events(
        self,
        cluster_id: str,
        events: tuple[ClusterEventRow, ...] | None,
        began: float,
    ) -> None:
        """Keep the events read for a cluster; show them if it is still selected.

        events is None when the read failed. A read that began before the one
        held for the cluster is dropped: a thread worker cannot be cancelled.
        """
        if not self._panel_events.end(cluster_id, events, began):
            return
        pane = self.query_one(ComputePane)
        row = pane.selected_cluster()
        if row is not None and row.cluster_id == cluster_id:
            pane.show_events(cluster_id, self._panel_events.shown(cluster_id))

    def _load_panel_events(self, force: bool = False) -> None:
        """Read the events of the selected cluster, unless held or being read.

        Only while the Compute tab is showing; force reads them regardless.
        """
        if self._client is None or self._active_tab() != "tab-compute":
            return
        row = self.query_one(ComputePane).selected_cluster()
        if row is None:
            return
        cid = row.cluster_id
        if not self._panel_events.due(cid, force):
            return
        self._fetch_panel_events(cid, self._panel_events.begin(cid))

    def _panel_events_wait_over(self) -> None:
        self._panel_events_timer = None
        self._load_panel_events()

    def _cluster_selected(self) -> None:
        """Show what is held for the selected cluster; read the rest once it rests."""
        if self._panel_events_timer is not None:
            self._panel_events_timer.stop()
            self._panel_events_timer = None
        if self._active_tab() != "tab-compute":
            return
        pane = self.query_one(ComputePane)
        row = pane.selected_cluster()
        if row is None:
            return
        cid = row.cluster_id
        # Events held too long stay on show until the new ones come.
        pane.show_events(cid, self._panel_events.shown(cid))
        if self._panel_events.due(cid):
            self._panel_events_timer = self.set_timer(
                PANEL_EVENTS_DEBOUNCE_SECONDS, self._panel_events_wait_over
            )

    def _apply_run_detail(
        self, run_id: int, detail: RunDetail | None, reason: str
    ) -> None:
        """Hand a loaded detail to the screen of its run, if that is still open.

        Without a detail the screen is told reason, which says why there is
        none. That stays out of the banner and the toasts: only this screen
        asked for the run.
        """
        screen = self._detail_screen()
        if screen is None or screen.run_id != run_id:
            return
        if detail is None:
            screen.show_failure(reason)
            return
        # The header says what is usual, as the row the screen was opened on.
        detail = dataclasses.replace(detail, run=self._with_usual(detail.run))
        self._details.keep(run_id, detail)
        screen.show_detail(detail)

    # actions

    def action_quit(self) -> None:
        if not self._demo:
            self._persist_ui_state()
        self.exit()

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def action_freeze(self) -> None:
        self.paused = not self.paused
        self.query_one(HeaderBar).paused = self.paused

    def action_refresh_now(self) -> None:
        if self._client is None:
            # A successful attempt starts the first refresh itself.
            self._connect()
        else:
            # First, so the refresh finds the read under way and starts no other.
            self._load_panel_events(force=True)
            self.refresh_now(rescan_window=True)

    def action_bump_rate(self, delta: int) -> None:
        self.query_one(HeaderBar).bump(delta)

    def action_cycle_theme(self) -> None:
        try:
            i = THEMES.index(self.theme)
        except ValueError:
            i = -1
        self.theme = THEMES[(i + 1) % len(THEMES)]

    def action_cycle_scope(self) -> None:
        scope = self._scope
        name = next_scope(scope.name, bool(scope.tag_prefix or scope.tag_user))
        self._scope = dataclasses.replace(scope, name=name)
        self.query_one(HeaderBar).scope = name
        # A new one, not the old one emptied: a fetch still under way keeps
        # feeding the tracker it started with.
        self._run_tracker = RunTracker(self._run_window_ms)
        # Rows that only come into view are no news for the activity feed.
        self._cluster_differ.reset(quiet=True)
        self._warehouse_differ.reset(quiet=True)
        self._run_differ.reset(quiet=True)
        if self._warehouses is not None:
            self._show_warehouses(self._warehouses)
        if self._clusters is not None:
            self._show_clusters(self._clusters)
        if self._runs is not None:
            self._show_runs([r for r in self._runs.rows if self._scope.matches_run(r)])
        # A run that ended after the held scan is left out of the combined
        # rows, and the new tracker cannot look it up, so the window is
        # scanned again.
        self.refresh_now(rescan_window=True)

    def action_show_tab(self, tab_id: str) -> None:
        tabs = self.query_one(TabbedContent)
        focused = self.focused
        if (
            tabs.active != tab_id
            and focused is not None
            and tabs.active_pane in focused.ancestors
        ):
            # Hiding the focused table would hand the focus to a shown sibling,
            # a kept filter input, and focusing it switches back to its tab.
            self.set_focus(None)
        tabs.active = tab_id

    def on_tabbed_content_tab_activated(
        self, event: TabbedContent.TabActivated
    ) -> None:
        """Give the focus to the table of the tab that came up, if it has one."""
        # The pane showing now: after two quick switches that is not the pane
        # of the event, and focusing a hidden table switches back to its tab.
        showing = event.tabbed_content.active_pane
        if showing is None:
            return
        if showing.id == "tab-now":
            # Two tables: the pane knows which of them the focus belongs on.
            self.query_one(NowPane).focus_table()
            return
        for pane in showing.query(TablePane):
            pane.focus_table()
        if showing.id == "tab-compute":
            self._cluster_selected()

    def on_compute_pane_cluster_selected(self) -> None:
        self._cluster_selected()

    def action_detail(self) -> None:
        """Enter with the focus off the tables: the row of the tab that is showing."""
        tab = self._active_tab()
        if tab == "tab-now":
            self._enter(self.query_one(NowPane).selected_row())
        elif tab == "tab-runs":
            self._enter(self.query_one(RunsPane).selected_row())

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """Enter on a table that has the focus, or a click on its cursor row."""
        panes = (n for n in event.data_table.ancestors if isinstance(n, TablePane))
        pane = next(panes, None)
        # Not the Compute tab: its panel shows the row already.
        if isinstance(pane, (RunsPane, NowTable)):
            self._enter(pane.selected_row())

    def _enter(self, row: ClusterRow | WarehouseRow | RunRow | None) -> None:
        """Open the detail of a run; show compute on the Compute tab."""
        # Only from the main screen: a second Enter can be on its way here
        # while the detail screen of the first one comes up.
        if row is None or self.screen is not self.default_screen:
            return
        if isinstance(row, (ClusterRow, WarehouseRow)):
            self.action_show_tab("tab-compute")
            pane = self.query_one(ComputePane)
            pane.move_cursor_to(pane.row_key(row))
            return
        # An active run is loaded anew: it moves on, and a run that had ended
        # is active again after a repair.
        kept = None if row.is_active else self._details.get(row.run_id)
        watching = row.run_id in self._notices.watched
        self.push_screen(RunDetailScreen(row, kept, watching))
        if kept is None:
            self._fetch_run_detail(row.run_id)

    def action_watch(self) -> None:
        """Watch the selected run, or stop watching it."""
        row = self._selected_row()
        if row is None:
            return
        if not isinstance(row, RunRow):
            self._toast("Only runs can be watched", "warning")
            return
        what = f"run {row.run_id}"
        change = self._notices.toggle_watch(row)
        if change == "watched":
            self._toast(f"Watching {what}: you will be told when it ends")
        elif change == "unwatched":
            self._toast(f"No longer watching {what}")
        elif change == "ended":
            self._toast(f"Not watched: {what} has ended ({row.shown_state})", "warning")
        else:
            full = f"Not watched: {MAX_WATCHED} runs are watched already"
            self._toast(full, "warning")
        self._show_watched()

    def _show_watched(self) -> None:
        """Mark the watched runs on every view of them, at once."""
        watched = self._notices.watched
        for pane in (self.query_one(RunsPane), *self.query(NowTable)):
            pane.watched = watched
            pane.redraw()
        screen = self._detail_screen()
        if screen is not None:
            screen.show_watching(screen.run_id in watched)

    def action_reload_detail(self) -> None:
        """r in the detail screen: load its run again, kept or not."""
        screen = self._detail_screen(on_top=True)
        if screen is not None:
            self._fetch_run_detail(screen.run_id)

    def action_open_selected(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        what, url = self._page_of(row)
        if url is None:
            self._toast(f"No page to open for {what}", "warning")
            return
        if self._demo:
            # The sample workspace has no pages to show.
            self._toast(f"Demo: would open {url}")
            return
        try:
            self.open_url(url)
        except Exception:  # noqa: BLE001
            # Whatever the launcher of this platform raises must not end the app.
            log.exception("opening the browser failed")
            self._toast("Could not open the browser", "error")
            return
        # open_url does not say whether a browser came up, so neither does this.
        self._toast(f"Opening {what} in the browser")

    def action_copy_link(self) -> None:
        row = self._selected_row()
        if row is None:
            return
        what, url = self._page_of(row)
        if url is None:
            self._toast(f"No page to copy for {what}", "warning")
            return
        # Some terminals ignore the escape sequence Textual copies with, so the
        # native helper is given the text as well.
        self.copy_to_clipboard(url)
        clipboard.copy(url)
        self._toast(f"Copied the link of {what}")

    def action_filter(self) -> None:
        # While the filter input has the focus, Textual keeps /, + and - in the
        # binding chain (they have no character it would drop them for), but
        # no single-key binding fires: they are not priority bindings, so they
        # are only checked when the Key event bubbles up to the App, and the
        # input stops every printable Key event and types it instead.
        tab = self._active_tab()
        if tab == "tab-compute":
            self.query_one(ComputePane).open_filter()
        elif tab == "tab-runs":
            self.query_one(RunsPane).open_filter()

    def _selected_row(self) -> ClusterRow | WarehouseRow | RunRow | None:
        """The row under the cursor of the Now, Compute or Runs tab, if showing.

        On the Now tab that is the cursor of the table NowPane.selected_row
        picks. Without such a row a toast says why, and None is returned.
        While the detail screen is on top it is the run on show there.
        """
        screen = self._detail_screen(on_top=True)
        if screen is not None:
            return screen.run
        tab = self._active_tab()
        pane: NowPane | ComputePane | RunsPane
        if tab == "tab-now":
            pane = self.query_one(NowPane)
        elif tab == "tab-compute":
            pane = self.query_one(ComputePane)
        elif tab == "tab-runs":
            pane = self.query_one(RunsPane)
        else:
            self._toast("Select a row on the Now, Compute or Runs tab first", "warning")
            return None
        row = pane.selected_row()
        if row is None:
            self._toast("No row is selected", "warning")
        return row

    def _page_of(
        self, row: ClusterRow | WarehouseRow | RunRow
    ) -> tuple[str, str | None]:
        """How a toast names the row, and the URL of its page or None."""
        if isinstance(row, ClusterRow):
            return f"cluster {row.cluster_id}", links.cluster_url(row, self._host)
        if isinstance(row, WarehouseRow):
            what = f"warehouse {row.warehouse_id}"
            return what, links.warehouse_url(row, self._host)
        return f"run {row.run_id}", links.run_url(row)

    def _toast(self, message: str, severity: SeverityLevel = "information") -> None:
        # Never as markup: most of these messages carry workspace text.
        self.notify(message, severity=severity, markup=False)

    # header messages

    def on_header_bar_refresh_interval_changed(
        self, event: HeaderBar.RefreshIntervalChanged
    ) -> None:
        self.refresh_seconds = event.seconds
        self._reset_timer()

    def on_header_bar_pause_toggled(self, event: HeaderBar.PauseToggled) -> None:
        self.paused = event.paused

    # persistence

    def _persist_ui_state(self) -> None:
        try:
            self._config.ui.refresh_seconds = int(self.refresh_seconds)
            self._config.ui.scope = self._scope.name
            cfg.save_ui(self._config.ui, self._config_path)
        except Exception:  # noqa: BLE001
            log.exception("persisting ui state failed")


def run(
    config: cfg.Config,
    client_factory: Callable[..., Client],
    config_path: Path | None = None,
    sign_in: str = "",
    demo: bool = False,
    **run_options: Any,
) -> None:
    """Run the app, then end the process; run_options go to App.run_async."""
    app = BricktopApp(
        config=config,
        client_factory=client_factory,
        config_path=config_path,
        sign_in=sign_in,
        demo=demo,
    )

    async def run_then_exit() -> None:
        await app.run_async(**run_options)
        # Textual runs thread workers on the default executor of the event
        # loop. asyncio.run() joins those threads when it closes the loop and
        # concurrent.futures joins them again at interpreter exit, so a request
        # still in flight would hold the shell until it timed out. Textual has
        # restored the terminal by now and the requests only read, so the
        # process ends here, before both joins. That skips the exit handlers
        # too, hence the log and the streams are flushed by hand.
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)

    # App.run() is this same asyncio.run() on every Python bricktop supports.
    asyncio.run(run_then_exit())
