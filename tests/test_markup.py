"""Workspace text that looks like markup must be displayed literally."""

from __future__ import annotations

import functools
import time
from pathlib import Path

import pytest
from rich.text import Text
from textual.content import Content
from textual.widgets import DataTable, RichLog, Static

from bricktop import config as cfg
from bricktop.app import BricktopApp
from bricktop.services.databricks import ClusterEventRow, ClusterRow, RunRow
from bricktop.services.runs import RunsResult
from bricktop.widgets.clusters_pane import ClustersPane
from bricktop.widgets.formatting import esc
from bricktop.widgets.runs_pane import RunsPane

CLUSTER_ID = "0512-[/id]"
CLUSTER_NAME = "etl [/prod] [b]x"
RUN_ID = 884213
RUN_NAME = "[agent] nightly"
RUN_URL = "https://dbc.example/#job/42/run/884213?tag=[/x]"
USER_NAME = "a[b]c"


def _cluster(cluster_id: str, name: str, age_hours: int, **fields: str) -> ClusterRow:
    now_ms = int(time.time() * 1000)
    values = {
        "dbr": "14.3.x-scala2.12",
        "node_type": "i3.xlarge",
        "creator": "me@example.com",
        "source": "UI",
        **fields,
    }
    return ClusterRow(
        cluster_id=cluster_id,
        name=name,
        state="RUNNING",
        workers=2,
        min_workers=None,
        max_workers=None,
        start_time_ms=now_ms - age_hours * 3600 * 1000,
        last_restarted_ms=None,
        last_activity_ms=now_ms - 60_000,
        raw=None,
        **values,
    )


def _clusters() -> list[ClusterRow]:
    return [
        _cluster("0512-abc", "eng-shared", age_hours=4),
        _cluster(
            CLUSTER_ID,
            CLUSTER_NAME,
            age_hours=1,
            dbr="14.3 [/dbr]",
            node_type="[/node]",
            creator=USER_NAME,
            source="[/src]",
        ),
    ]


def _run(run_id: int, run_name: str, age_minutes: int, **fields: str) -> RunRow:
    now_ms = int(time.time() * 1000)
    values = {
        "cluster_id": "0512-abc",
        "trigger": "PERIODIC",
        "run_page_url": "https://dbc.example/#job/42/run/1",
        "creator": "me@example.com",
        **fields,
    }
    return RunRow(
        run_id=run_id,
        job_id=42,
        run_name=run_name,
        job_name=run_name,
        lifecycle_state="RUNNING",
        result_state="",
        start_time_ms=now_ms - age_minutes * 60 * 1000,
        end_time_ms=None,
        setup_ms=12_000,
        execution_ms=2_000_000,
        cleanup_ms=0,
        raw=None,
        **values,
    )


def _runs() -> list[RunRow]:
    return [
        _run(1, "nightly-etl", age_minutes=34),
        _run(
            RUN_ID,
            RUN_NAME,
            age_minutes=5,
            cluster_id=CLUSTER_ID,
            trigger="[/trig]",
            run_page_url=RUN_URL,
            creator="x[/]y@example.com",
        ),
    ]


class StubClient:
    def __init__(self, host: str, **kwargs) -> None:  # noqa: ARG002
        self._host = host

    @property
    def host(self) -> str:
        return self._host

    def me(self) -> str:
        return USER_NAME

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        return _clusters()

    def fetch_runs(self) -> RunsResult:
        return RunsResult(_runs())

    def fetch_run(self, run_id: int) -> RunRow | None:  # noqa: ARG002
        return None

    def fetch_cluster_events(  # noqa: ARG002
        self, cluster_id: str, limit: int = 20
    ) -> list[ClusterEventRow]:
        return []


class EventsStubClient(StubClient):
    def fetch_cluster_events(  # noqa: ARG002
        self, cluster_id: str, limit: int = 20
    ) -> list[ClusterEventRow]:
        return [
            ClusterEventRow(
                timestamp_ms=1_700_000_000_000,
                type="EDITED",
                details=f"by {USER_NAME}",
                cluster_id=cluster_id,
            )
        ]


def _app(
    host: str = "https://dbc.example", client: type[StubClient] = StubClient
) -> BricktopApp:
    # A long interval keeps refresh ticks out of the test: a successful tick
    # clears last_error. The rows have several creators, hence the scope.
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host=host, token="t"),
        ui=cfg.UiCfg(refresh_seconds=60, scope="everyone"),
    )
    return BricktopApp(config=config, client_factory=functools.partial(client, host))


async def _settle(pilot, app: BricktopApp) -> None:  # noqa: ANN001
    """Wait until the first fetch of user, clusters and runs has been applied."""
    for _ in range(50):
        await pilot.pause(0.1)
        if (
            app.query_one("#header-bar").user_name == USER_NAME
            and app.query_one("#clusters-table", DataTable).row_count
            and app.query_one("#runs-table", DataTable).row_count
        ):
            return
    raise AssertionError("the first refresh never landed")


def _plain(cell: object) -> str:
    # DataTable parses a bare str cell as markup, so a workspace value has to
    # arrive as Text.
    assert isinstance(cell, Text), f"cell would be parsed as markup: {cell!r}"
    return cell.plain


def _column(table: DataTable, index: int) -> list[str]:
    return [_plain(table.get_row_at(row)[index]) for row in range(table.row_count)]


def _shown(table: DataTable) -> str:
    return "\n".join(table.render_line(y).text for y in range(table.size.height))


def _text(widget: Static) -> str:
    return str(widget.visual)


@pytest.mark.parametrize(
    "value",
    [
        "plain",
        CLUSTER_NAME,
        RUN_NAME,
        USER_NAME,
        "clusters: bad [/] thing",
        "[PROD] etl",
        "[Errno 61] Connection refused",
        "[$primary] x",
        "[] [ ] [/]",
        "half [open",
        "half [/",
        "\\[b] and \\\\[/b]",
        "]",
    ],
)
def test_esc_keeps_text_literal_inside_markup(value: str):
    rendered = Content.from_markup(f"[b]{esc(value)}[/b] tail")
    assert rendered.plain == f"{value} tail"


def test_esc_accepts_any_value():
    assert esc(None) == ""
    assert esc("") == ""
    assert esc(42) == "42"
    assert esc(Path("[b]x")) == "\\[b]x"


def test_esc_trailing_backslash_does_not_swallow_the_next_tag():
    value = "logs\\"
    rendered = Content.from_markup(esc(value) + "[dim] tail[/]")
    assert rendered.plain.replace("\u200b", "") == value + " tail"


@pytest.mark.asyncio
async def test_bracketed_names_show_literally_in_tables_and_details():
    app = _app()
    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(pilot, app)

        dash_clusters = app.query_one("#dash-clusters-table", DataTable)
        assert _column(dash_clusters, 0) == ["eng-shared", CLUSTER_NAME]
        assert CLUSTER_NAME in _shown(dash_clusters)
        dash_runs = app.query_one("#dash-runs-table", DataTable)
        assert _column(dash_runs, 1) == ["nightly-etl", RUN_NAME]
        assert RUN_NAME in _shown(dash_runs)

        await pilot.press("2")
        await pilot.pause()
        clusters = app.query_one(ClustersPane)
        table = clusters.query_one("#clusters-table", DataTable)
        assert _plain(table.get_cell(CLUSTER_ID, "Name")) == CLUSTER_NAME
        assert _plain(table.get_cell(CLUSTER_ID, "Creator")) == USER_NAME
        assert CLUSTER_NAME in _shown(table)
        table.move_cursor(row=table.get_row_index(CLUSTER_ID))
        await pilot.pause()
        lines = _text(clusters.query_one("#cluster-detail-content", Static)).split("\n")
        assert lines[0] == CLUSTER_NAME
        assert f"id: {CLUSTER_ID}" in lines
        assert "DBR: 14.3 [/dbr]" in lines
        assert "node: [/node]" in lines
        assert f"creator: {USER_NAME}" in lines
        assert "source: [/src]" in lines

        await pilot.press("3")
        await pilot.pause()
        runs = app.query_one(RunsPane)
        table = runs.query_one("#runs-table", DataTable)
        key = str(RUN_ID)
        assert _plain(table.get_cell(key, "Run")) == RUN_NAME
        assert _plain(table.get_cell(key, "Trigger")) == "[/trig]"
        assert _plain(table.get_cell(key, "Creator")) == "x[/]y"
        assert RUN_NAME in _shown(table)
        table.move_cursor(row=table.get_row_index(key))
        await pilot.pause()
        lines = _text(runs.query_one("#run-detail-content", Static)).split("\n")
        assert lines[0] == RUN_NAME
        assert f"run_id: {RUN_ID}" in lines
        assert f"cluster: {CLUSTER_ID}" in lines
        assert "trigger: [/trig]" in lines
        assert "creator: x[/]y@example.com" in lines
        assert lines[-1] == RUN_URL


@pytest.mark.asyncio
async def test_header_shows_bracketed_host_and_user_literally():
    host = "https://dbc.example/[/b]"
    app = _app(host=host)
    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(pilot, app)
        left = _text(app.query_one("#header-left", Static))
        assert left == f"bricktop  ws: {host}  {USER_NAME}  non-prod"


@pytest.mark.asyncio
async def test_error_banner_shows_bracketed_message_literally():
    app = _app()
    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(pilot, app)
        app.last_error = "clusters: bad [/] thing"
        await pilot.pause()
        banner = app.query_one("#error-banner", Static)
        assert banner.has_class("visible")
        assert _text(banner).startswith("! clusters: bad [/] thing  see ")


@pytest.mark.asyncio
async def test_toasts_show_bracketed_text_literally():
    app = _app()
    # run_test leaves the toast rack out unless notifications are requested.
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _settle(pilot, app)
        app._apply_error("clusters", "bad [/] thing")
        app._apply_transport_change("c[b]li")
        await pilot.pause()
        toasts = [str(toast.render()) for toast in app.query("Toast")]
        assert any("bad [/] thing" in toast for toast in toasts)
        assert any("Active transport: c[b]li" in toast for toast in toasts)


@pytest.mark.asyncio
async def test_activity_feed_shows_bracketed_names_literally():
    app = _app(client=EventsStubClient)
    async with app.run_test(size=(140, 40)) as pilot:
        await _settle(pilot, app)
        # Cluster events are fetched only while the Activity tab is showing.
        await pilot.press("4")
        await pilot.press("r")
        expected = {
            f"[CLUSTER] {CLUSTER_NAME}  first seen as RUNNING",
            f"[CLUSTER] {CLUSTER_NAME}  EDITED by {USER_NAME}",
            f"[RUN] {RUN_NAME}  first seen as RUNNING",
        }
        # The feed on the Activity tab and the one on the dashboard.
        for pane in ("#activity", "#dash-activity-pane"):
            log = app.query_one(f"{pane} #activity-log", RichLog)
            lines: set[str] = set()
            for _ in range(50):
                # Drop the leading "HH:MM:SS " stamp.
                lines = {line.text[9:] for line in log.lines}
                if expected <= lines:
                    break
                await pilot.pause(0.1)
            assert expected <= lines
