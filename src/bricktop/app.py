"""BricktopApp — Textual App composition and the refresh tick."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from textual import work
from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.reactive import reactive
from textual.widgets import Footer, Static, TabbedContent, TabPane

from bricktop import config as cfg
from bricktop import paths
from bricktop.screens.config import ConfigScreen
from bricktop.screens.help import HelpScreen
from bricktop.services.databricks import ClusterRow, DatabricksClient, RunRow
from bricktop.widgets.activity_pane import ActivityEvent, ActivityPane
from bricktop.widgets.clusters_pane import ClustersPane
from bricktop.widgets.dashboard import DashboardPane
from bricktop.widgets.header_bar import HeaderBar
from bricktop.widgets.jobs_pane import JobsPane
from bricktop.widgets.stat_cards import StatCardRow

log = logging.getLogger(__name__)

ONE_HOUR_MS = 60 * 60 * 1000


def _is_prod_host(host: str, patterns: list[str]) -> bool:
    if not host:
        return False
    h = host.lower()
    return any(p.lower() in h for p in patterns)


def _short_error(exc: BaseException) -> str:
    """Trim a long SDK exception down to its first sentence for the UI."""
    text = str(exc).strip().replace("\n", " ")
    # SDK errors often pack a giant Config dump after a period — cut at the first
    # period followed by a space, but keep at least 200 chars so meaningful detail
    # survives.
    cut = text.find(". ")
    if 0 < cut < 200:
        return text[:cut].strip()
    return text[:240]


class BricktopApp(App):
    CSS_PATH = "bricktop.tcss"

    BINDINGS = [
        ("q", "quit", "Quit"),
        ("question_mark", "help", "Help"),
        ("f", "freeze", "Freeze"),
        ("r", "refresh_now", "Refresh"),
        ("plus,equals_sign", "bump_rate(1)", "Slower"),
        ("minus", "bump_rate(-1)", "Faster"),
        ("t", "cycle_theme", "Theme"),
        ("1", "show_tab('tab-dashboard')", "Dashboard"),
        ("2", "show_tab('tab-clusters')", "Clusters"),
        ("3", "show_tab('tab-jobs')", "Jobs"),
        ("4", "show_tab('tab-activity')", "Activity"),
    ]

    refresh_seconds: reactive[int] = reactive(cfg.DEFAULT_REFRESH_SECONDS)
    paused: reactive[bool] = reactive(False)
    last_error: reactive[str] = reactive("")

    def __init__(
        self,
        config: cfg.Config,
        client_factory=DatabricksClient,
        client_kwargs: dict[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self._config = config
        self._client_factory = client_factory
        self._client_kwargs = client_kwargs or {}
        self._client: DatabricksClient | None = None
        self._timer = None
        # Snapshots for activity diffing
        self._prev_cluster_states: dict[str, str] = {}
        self._prev_run_states: dict[int, str] = {}
        self.refresh_seconds = max(
            cfg.MIN_REFRESH_SECONDS,
            min(cfg.MAX_REFRESH_SECONDS, config.ui.refresh_seconds),
        )

    # --- composition ---

    def compose(self) -> ComposeResult:
        yield HeaderBar(id="header-bar")
        yield Static("", id="error-banner", markup=True)
        yield StatCardRow(id="stat-row")
        with TabbedContent(id="tabs", initial="tab-dashboard"):
            with TabPane("Dashboard", id="tab-dashboard"):
                yield DashboardPane(id="dashboard")
            with TabPane("Clusters", id="tab-clusters"):
                yield ClustersPane(id="clusters")
            with TabPane("Jobs", id="tab-jobs"):
                yield JobsPane(id="jobs")
            with TabPane("Activity", id="tab-activity"):
                yield Vertical(ActivityPane(id="activity"), id="activity-wrap")
        yield Footer()

    def watch_last_error(self, _old: str, new: str) -> None:
        try:
            banner = self.query_one("#error-banner", Static)
        except Exception:  # noqa: BLE001
            return
        if new:
            banner.update(
                f"[b red]⚠ {new}[/]  [dim]see `bricktop doctor` "
                f"or {paths.LOG_FILE} for details[/]"
            )
            banner.add_class("visible")
        else:
            banner.update("")
            banner.remove_class("visible")

    def on_mount(self) -> None:
        self.title = "bricktop"
        self.sub_title = self._config.workspace.host
        header = self.query_one(HeaderBar)
        header.workspace_host = self._config.workspace.host or "(no host)"
        header.user_name = "…"
        header.is_prod = _is_prod_host(
            self._config.workspace.host, self._config.ui.prod_host_patterns
        )
        header.refresh_seconds = self.refresh_seconds

        factory_kwargs = {**self._client_kwargs}
        if "on_transport_change" in self._client_factory.__init__.__code__.co_varnames:
            factory_kwargs["on_transport_change"] = self._on_transport_change
        self._client = self._client_factory(
            host=self._config.workspace.host or None,
            token=self._config.workspace.token or None,
            **factory_kwargs,
        )
        self._reset_timer()
        # Kick an immediate fetch so the UI doesn't sit empty for `refresh_seconds`
        self.refresh_now()

    def _on_transport_change(self, name: str) -> None:
        self.call_from_thread(self._apply_transport_change, name)

    def _apply_transport_change(self, name: str) -> None:
        try:
            self.notify(
                f"Active transport: {name}",
                title="bricktop",
                severity="information",
                timeout=6,
            )
        except Exception:  # noqa: BLE001
            pass
        self.sub_title = f"{self._config.workspace.host} · {name}"

    # --- timer / tick ---

    def _reset_timer(self) -> None:
        if self._timer is not None:
            self._timer.stop()
        self._timer = self.set_interval(float(self.refresh_seconds), self._tick)

    def _tick(self) -> None:
        if self.paused or self._client is None:
            return
        self.refresh_now()

    def refresh_now(self) -> None:
        if self._client is None:
            return
        self._fetch_me()
        # Dashboard reads clusters + runs and a synthetic activity diff.
        # Clusters / Jobs / Activity reuse the same workers via the shared store
        # logic in `_update_*` handlers.
        active = self._active_tab()
        # Always fetch clusters + runs (stat cards + dashboard need both regardless
        # of the active tab).
        self._fetch_clusters()
        self._fetch_runs()
        if active == "tab-activity":
            # On the activity tab, eagerly fetch events for each running cluster.
            self._fetch_events_for_running_clusters()

    def _active_tab(self) -> str:
        try:
            return self.query_one(TabbedContent).active or ""
        except Exception:  # noqa: BLE001
            return ""

    # --- workers (run in threads; never touch widgets directly) ---

    def _report_error(self, scope: str, exc: BaseException) -> None:
        """Thread-safe: surface a worker exception as a toast and a sticky banner."""
        msg = _short_error(exc)
        self.call_from_thread(self._apply_error, scope, msg)

    @work(exclusive=True, thread=True, group="me")
    def _fetch_me(self) -> None:
        assert self._client is not None
        try:
            name = self._client.me()
        except Exception as exc:  # noqa: BLE001
            log.exception("me fetch failed")
            self._report_error("me", exc)
            return
        self.call_from_thread(self._apply_me, name)

    @work(exclusive=True, thread=True, group="clusters")
    def _fetch_clusters(self) -> None:
        assert self._client is not None
        try:
            rows = self._client.fetch_all_purpose_clusters()
        except Exception as exc:  # noqa: BLE001
            log.exception("cluster fetch failed")
            self._report_error("clusters", exc)
            return
        self.call_from_thread(self._apply_clusters, rows)

    @work(exclusive=True, thread=True, group="runs")
    def _fetch_runs(self) -> None:
        assert self._client is not None
        try:
            rows = self._client.fetch_my_runs()
        except Exception as exc:  # noqa: BLE001
            log.exception("runs fetch failed")
            self._report_error("runs", exc)
            return
        self.call_from_thread(self._apply_runs, rows)

    @work(exclusive=True, thread=True, group="events")
    def _fetch_events_for_running_clusters(self) -> None:
        assert self._client is not None
        running_ids = [
            cid for cid, st in self._prev_cluster_states.items() if st == "RUNNING"
        ]
        events: list[ActivityEvent] = []
        for cid in running_ids[:10]:  # cap fan-out
            try:
                raw = self._client.fetch_cluster_events(cid, limit=10)
            except Exception:  # noqa: BLE001
                continue
            for r in raw:
                events.append(
                    ActivityEvent(
                        timestamp_ms=int(r.get("timestamp_ms") or 0),
                        entity=cid[-12:],
                        kind="CLUSTER",
                        summary=f"{r.get('type', '')} {r.get('details', '')}".strip(),
                    )
                )
        if events:
            self.call_from_thread(self._apply_events, events)

    # --- appliers (main thread) ---

    _ERROR_TOAST_SEEN: set[str] = set()  # class-level cache to throttle duplicates

    def _apply_error(self, scope: str, message: str) -> None:
        self.last_error = f"{scope}: {message}"
        # Toast once per distinct message per run — avoid spamming every tick.
        key = f"{scope}::{message}"
        if key not in self._ERROR_TOAST_SEEN:
            self._ERROR_TOAST_SEEN.add(key)
            try:
                self.notify(
                    message, title=f"{scope} fetch failed", severity="error", timeout=10
                )
            except Exception:  # noqa: BLE001
                pass

    def _apply_me(self, user_name: str) -> None:
        if user_name:
            self.query_one(HeaderBar).user_name = user_name
            # Successful me() implies connectivity — clear any sticky error.
            if self.last_error:
                self.last_error = ""

    def _apply_clusters(self, rows: list[ClusterRow]) -> None:
        # Stat cards: count any cluster that is alive (RUNNING, RESIZING, RESTARTING)
        alive = [r for r in rows if r.is_alive]
        total_workers = sum(r.workers for r in alive)
        cards = self.query_one(StatCardRow)
        cards.push_clusters(len(alive))
        cards.push_workers(total_workers)

        # Tab updates
        self.query_one(ClustersPane).update_rows(rows)
        self.query_one(DashboardPane).update_clusters(rows)

        # Diff for activity
        events = self._diff_cluster_states(rows)
        if events:
            self._apply_events(events)

    def _apply_runs(self, rows: list[RunRow]) -> None:
        active = [r for r in rows if r.is_active]
        now_ms = int(time.time() * 1000)
        failed_recent = [
            r
            for r in rows
            if r.result_state in {"FAILED", "TIMEDOUT", "INTERNAL_ERROR"}
            and r.end_time_ms
            and now_ms - r.end_time_ms <= ONE_HOUR_MS
        ]
        cards = self.query_one(StatCardRow)
        cards.push_runs(len(active))
        cards.push_failed(len(failed_recent))

        self.query_one(JobsPane).update_rows(rows)
        self.query_one(DashboardPane).update_runs(rows)

        events = self._diff_run_states(rows)
        if events:
            self._apply_events(events)

    def _apply_events(self, events: list[ActivityEvent]) -> None:
        self.query_one("#activity", ActivityPane).merge(events)
        self.query_one(DashboardPane).merge_activity(events)

    # --- diffing for activity feed ---

    def _diff_cluster_states(self, rows: list[ClusterRow]) -> list[ActivityEvent]:
        out: list[ActivityEvent] = []
        new_states = {r.cluster_id: r.state for r in rows}
        now_ms = int(time.time() * 1000)
        for cid, state in new_states.items():
            prev = self._prev_cluster_states.get(cid)
            if prev is None:
                # Only emit "first seen" for things that are transient (not always-on
                # TERMINATED entries the user has had forever).
                if state in {"PENDING", "RUNNING", "RESTARTING"}:
                    out.append(
                        ActivityEvent(
                            timestamp_ms=now_ms,
                            entity=cid[-12:],
                            kind="CLUSTER",
                            summary=f"first seen as {state}",
                        )
                    )
            elif prev != state:
                out.append(
                    ActivityEvent(
                        timestamp_ms=now_ms,
                        entity=cid[-12:],
                        kind="CLUSTER",
                        summary=f"{prev} → {state}",
                    )
                )
        self._prev_cluster_states = new_states
        return out

    def _diff_run_states(self, rows: list[RunRow]) -> list[ActivityEvent]:
        out: list[ActivityEvent] = []
        new_states = {r.run_id: r.lifecycle_state for r in rows}
        now_ms = int(time.time() * 1000)
        for rid, state in new_states.items():
            prev = self._prev_run_states.get(rid)
            label = f"run {rid}"
            if prev is None:
                if state in {"PENDING", "RUNNING", "QUEUED"}:
                    out.append(
                        ActivityEvent(
                            timestamp_ms=now_ms,
                            entity=label,
                            kind="RUN",
                            summary=f"first seen as {state}",
                        )
                    )
            elif prev != state:
                out.append(
                    ActivityEvent(
                        timestamp_ms=now_ms,
                        entity=label,
                        kind="RUN",
                        summary=f"{prev} → {state}",
                    )
                )
        self._prev_run_states = new_states
        return out

    # --- actions ---

    def action_quit(self) -> None:
        self._persist_ui_state()
        self.exit()

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def action_freeze(self) -> None:
        self.paused = not self.paused
        self.query_one(HeaderBar).paused = self.paused

    def action_refresh_now(self) -> None:
        self.refresh_now()

    def action_bump_rate(self, delta: int) -> None:
        self.query_one(HeaderBar).bump(delta)

    def action_cycle_theme(self) -> None:
        themes = [
            "textual-dark",
            "nord",
            "gruvbox",
            "tokyo-night",
            "dracula",
            "monokai",
        ]
        try:
            i = themes.index(self.theme)
        except ValueError:
            i = -1
        self.theme = themes[(i + 1) % len(themes)]

    def action_show_tab(self, tab_id: str) -> None:
        self.query_one(TabbedContent).active = tab_id

    # --- header messages ---

    def on_header_bar_refresh_interval_changed(
        self, event: HeaderBar.RefreshIntervalChanged
    ) -> None:
        self.refresh_seconds = event.seconds
        self._reset_timer()

    def on_header_bar_pause_toggled(self, event: HeaderBar.PauseToggled) -> None:
        self.paused = event.paused

    # --- persistence ---

    def _persist_ui_state(self) -> None:
        try:
            self._config.ui.refresh_seconds = int(self.refresh_seconds)
            cfg.save(self._config)
        except Exception:  # noqa: BLE001
            log.exception("persisting ui state failed")


def run(
    config: cfg.Config,
    client_factory=DatabricksClient,
    client_kwargs: dict[str, Any] | None = None,
) -> None:
    app = BricktopApp(
        config=config, client_factory=client_factory, client_kwargs=client_kwargs
    )
    app.run()


def prompt_for_config(initial_host: str = "", initial_token: str = "") -> dict | None:
    """One-shot modal: run a tiny Textual app whose only job is the ConfigScreen."""
    captured: dict[str, Any] = {}

    class _PromptApp(App):
        def on_mount(self) -> None:
            def _done(result: dict | None) -> None:
                if result:
                    captured.update(result)
                self.exit()

            self.push_screen(
                ConfigScreen(initial_host=initial_host, initial_token=initial_token),
                _done,
            )

    _PromptApp().run()
    return captured or None


def cfg_path_arg(arg: str | None) -> Path | None:
    return Path(arg).expanduser() if arg else None
