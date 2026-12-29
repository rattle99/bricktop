"""Workspace text that looks like markup must be displayed literally."""

from __future__ import annotations

from pathlib import Path

import pytest
from rich.text import Text
from textual.content import Content
from textual.widgets import DataTable, Static

from bricktop.services.databricks import ClusterEventRow, ClusterRow, RunRow
from bricktop.widgets.compute_pane import ComputePane
from bricktop.widgets.formatting import esc
from bricktop.widgets.runs_pane import RunsPane
from tests.helpers import (
    FIXED_MS,
    StubClient,
    cluster_row,
    failed_run,
    feed_lines,
    make_app,
    now_ms,
    panel,
    refresh,
    run_row,
    settled,
    table_text,
    warehouse_row,
)

CLUSTER_ID = "0512-[/id]"
CLUSTER_NAME = "etl [/prod] [b]x"
WAREHOUSE_ID = "3f1c-[/id]"
WAREHOUSE_NAME = "bi [/prod] [b]x"
RUN_ID = 884213
RUN_NAME = "[agent] nightly"
WAITS_FOR = "[/q] no slot"
FAILED_ID = 884214
FAILED_NAME = "[agent] load"
WHY = "[/why] bad [input]"
RUN_URL = "https://dbc.example/#job/42/run/884213?tag=[/x]"
USER_NAME = "a[b]c"
RUN_CREATOR = "x[/]y@example.com"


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
        # A trailing backslash must not swallow the tag that follows.
        "logs\\",
    ],
)
def test_esc_keeps_text_literal_inside_markup(value: str):
    rendered = Content.from_markup(f"[b]{esc(value)}[/b] tail")
    assert rendered.plain.replace("\u200b", "") == f"{value} tail"


@pytest.mark.parametrize(
    ("value", "escaped"),
    [(None, ""), ("", ""), (42, "42"), (Path("[b]x"), "\\[b]x")],
)
def test_esc_accepts_any_value(value: object, escaped: str):
    assert esc(value) == escaped


def _cluster() -> ClusterRow:
    return cluster_row(
        CLUSTER_ID,
        CLUSTER_NAME,
        dbr="14.3 [/dbr]",
        node_type="[/node]",
        creator=USER_NAME,
        source="[/src]",
        start_time_ms=now_ms() - 60 * 60 * 1000,
    )


def _run() -> RunRow:
    return run_row(
        RUN_ID,
        "QUEUED",
        run_name=RUN_NAME,
        queue_reason=WAITS_FOR,
        cluster_id=CLUSTER_ID,
        trigger="[/trig]",
        run_page_url=RUN_URL,
        creator=RUN_CREATOR,
        start_time_ms=now_ms() - 5 * 60 * 1000,
    )


def test_detail_panels_show_bracketed_values_literally():
    clusters = [str(line) for line in panel(ComputePane(), _cluster())]
    assert clusters[0] == CLUSTER_NAME
    for value in (CLUSTER_ID, "14.3 [/dbr]", "[/node]", USER_NAME, "[/src]"):
        assert value in "\n".join(clusters)
    runs = [str(line) for line in panel(RunsPane(), _run())]
    assert (runs[0], runs[-1]) == (RUN_NAME, RUN_URL)
    for value in (str(RUN_ID), CLUSTER_ID, "[/trig]", RUN_CREATOR):
        assert value in "\n".join(runs)


def _plain(cell: object) -> str:
    # DataTable parses a bare str cell as markup, so a workspace value has to
    # arrive as Text; and as text that is cropped, never wrapped.
    assert isinstance(cell, Text), f"cell would be parsed as markup: {cell!r}"
    assert cell.no_wrap, f"cell would wrap: {cell!r}"
    return cell.plain


@pytest.mark.asyncio
async def test_workspace_text_shows_literally_in_the_app():
    host = "https://dbc.example/[/b]"
    failed = failed_run(FAILED_ID, run_name=FAILED_NAME, termination_message=WHY)
    client = StubClient([_cluster()], [_run(), failed], host=host, me=USER_NAME)
    client.warehouses = [warehouse_row(WAREHOUSE_ID, WAREHOUSE_NAME)]
    client.events = [ClusterEventRow(FIXED_MS, "EDITED", f"by {USER_NAME}", "")]
    # The rows have several creators, hence the scope; and the Compute table
    # has a column of creators only when it is roomy, hence the width.
    app = make_app(client, host=host, scope="everyone")
    async with app.run_test(size=(200, 40)) as pilot:
        await settled(app)
        await pilot.pause()
        left = str(app.query_one("#header-left", Static).visual)
        assert host in left and USER_NAME in left

        table = app.query_one("#now-attention-table", DataTable)
        key = f"run:{FAILED_ID}"
        assert _plain(table.get_cell(key, "Name")) == FAILED_NAME
        assert _plain(table.get_cell(key, "Why")) == WHY
        for shown in (FAILED_NAME, WHY):
            assert shown in table_text(table)
        table = app.query_one("#now-running-table", DataTable)
        assert _plain(table.get_cell(f"run:{RUN_ID}", "Name")) == RUN_NAME
        assert _plain(table.get_cell(f"run:{RUN_ID}", "Note")) == WAITS_FOR
        assert _plain(table.get_cell(f"cluster:{CLUSTER_ID}", "Name")) == CLUSTER_NAME
        key = f"warehouse:{WAREHOUSE_ID}"
        assert _plain(table.get_cell(key, "Name")) == WAREHOUSE_NAME
        for shown in (RUN_NAME, WAITS_FOR, CLUSTER_NAME):
            assert shown in table_text(table)

        await pilot.press("2")
        await pilot.pause()
        table = app.query_one("#compute-table", DataTable)
        assert _plain(table.get_cell(CLUSTER_ID, "Name")) == CLUSTER_NAME
        assert _plain(table.get_cell(CLUSTER_ID, "Creator")) == USER_NAME
        assert _plain(table.get_cell(key, "Name")) == WAREHOUSE_NAME
        assert CLUSTER_NAME in table_text(table)

        await pilot.press("3")
        await pilot.pause()
        table = app.query_one("#runs-table", DataTable)
        key = str(RUN_ID)
        assert _plain(table.get_cell(key, "Run")) == RUN_NAME
        assert _plain(table.get_cell(key, "Trigger")) == "[/trig]"
        assert _plain(table.get_cell(key, "Creator")) == "x[/]y"
        assert RUN_NAME in table_text(table)

        # Cluster events are fetched only while the Activity tab is showing.
        await pilot.press("4")
        await refresh(pilot)
        await pilot.pause()
        expected = {
            f"[CLUSTER] {CLUSTER_NAME}  first seen as RUNNING",
            f"[CLUSTER] {CLUSTER_NAME}  EDITED by {USER_NAME}",
            f"[WAREHOUSE] {WAREHOUSE_NAME}  first seen as RUNNING",
            f"[RUN] {RUN_NAME}  first seen as QUEUED",
        }
        # The feed on the Activity tab and the one on the Now tab.
        for pane in ("#activity", "#now-activity-pane"):
            assert set(feed_lines(app, pane)) == expected, pane
