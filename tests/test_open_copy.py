"""The o and y keys: open the selected row in the browser, copy its id.

The outside fixture stands in for the browser and for both ways to the
clipboard in every test of this module, so none of them reaches the real ones.
"""

from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass, field

import pytest
from textual.widgets import DataTable, TabbedContent

from bricktop import clipboard
from bricktop import config as cfg
from bricktop.app import BricktopApp
from bricktop.screens.help import HELP_BODY
from bricktop.services.databricks import ClusterRow, RunRow
from bricktop.services.runs import RunsResult
from bricktop.widgets.header_bar import HeaderBar
from tests import test_app

HOST = "https://dbc.example"
RUN_URL = "https://dbc.example/#job/42/run/884213"
OTHER_TAB = "Select a row on the Clusters or Runs tab first"


@dataclass
class Outside:
    """What the app sent to the browser, the terminal and the native helper."""

    opened: list[str] = field(default_factory=list)
    terminal: list[str] = field(default_factory=list)
    native: list[str] = field(default_factory=list)

    @property
    def untouched(self) -> bool:
        return not (self.opened or self.terminal or self.native)


@pytest.fixture(autouse=True)
def outside(monkeypatch) -> Outside:
    seen = Outside()
    monkeypatch.setattr(
        BricktopApp, "open_url", lambda _app, url: seen.opened.append(url)
    )
    monkeypatch.setattr(
        BricktopApp, "copy_to_clipboard", lambda _app, text: seen.terminal.append(text)
    )
    monkeypatch.setattr(clipboard, "copy", seen.native.append)
    return seen


class RowsStubClient(test_app.StubClient):
    """Reports the sample rows, or the ones it is given, on the host it is given."""

    def __init__(
        self,
        clusters: list[ClusterRow] | None = None,
        runs: list[RunRow] | None = None,
        host: str = HOST,
    ) -> None:
        super().__init__()
        self._clusters = test_app._sample_clusters() if clusters is None else clusters
        self._runs = test_app._sample_runs() if runs is None else runs
        self._host = host

    @property
    def host(self) -> str:
        return self._host

    def fetch_all_purpose_clusters(self) -> list[ClusterRow]:
        return self._clusters

    def fetch_runs(self) -> RunsResult:
        return RunsResult(self._runs)


def _app(client: RowsStubClient | None = None) -> BricktopApp:
    client = client or RowsStubClient()
    config = cfg.Config(
        workspace=cfg.WorkspaceCfg(host=client.host, token="t"),
        ui=cfg.UiCfg(refresh_seconds=60),
    )
    return BricktopApp(config=config, client_factory=lambda **_: client)


async def _first_refresh(app: BricktopApp, rows: bool = True) -> None:
    """Wait for the first answers of the client; for its rows, if it has any."""
    header = app.query_one(HeaderBar)
    await test_app._eventually(lambda: header.user_name == "me@example.com")
    if rows:
        clusters = app.query_one("#clusters-table", DataTable)
        runs = app.query_one("#runs-table", DataTable)
        await test_app._eventually(lambda: clusters.row_count and runs.row_count)


async def _press(pilot, *keys: str) -> None:  # noqa: ANN001
    """Press the keys one by one, then let the toasts they caused show up."""
    for key in keys:
        await pilot.press(key)
    await pilot.pause()


def _toasts(app: BricktopApp) -> list[str]:
    return [str(toast.render()) for toast in app.query("Toast")]


@pytest.mark.asyncio
async def test_o_on_the_runs_tab_opens_the_page_of_the_run(outside):
    app = _app()
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _first_refresh(app)
        await _press(pilot, "3", "o")
        assert app.query_one(TabbedContent).active == "tab-runs"
        assert outside.opened == [RUN_URL]
        assert _toasts(app) == ["Opening run 884213 in the browser"]
    assert outside.terminal == outside.native == []


@pytest.mark.asyncio
async def test_o_on_the_clusters_tab_opens_the_page_of_the_selected_cluster(outside):
    app = _app()
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _first_refresh(app)
        await _press(pilot, "2", "o")
        assert app.query_one(TabbedContent).active == "tab-clusters"
        assert outside.opened == [f"{HOST}/compute/clusters/0512-abc"]
        assert _toasts(app) == ["Opening cluster 0512-abc in the browser"]

        app.query_one("#clusters-table", DataTable).move_cursor(row=1)
        await _press(pilot, "o")
        assert outside.opened[1:] == [f"{HOST}/compute/clusters/0512-def"]
    assert outside.terminal == outside.native == []


@pytest.mark.asyncio
async def test_y_copies_the_id_of_the_selected_row_on_both_tabs(outside):
    app = _app()
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _first_refresh(app)
        await _press(pilot, "2", "y")
        assert outside.terminal == outside.native == ["0512-abc"]
        assert _toasts(app) == ["Copied 0512-abc"]

        app.query_one("#clusters-table", DataTable).move_cursor(row=1)
        await _press(pilot, "y")
        assert outside.terminal == outside.native == ["0512-abc", "0512-def"]

        await _press(pilot, "3", "y")
        assert outside.terminal == outside.native == ["0512-abc", "0512-def", "884213"]
        assert _toasts(app)[-1] == "Copied 884213"
    assert outside.opened == []


@pytest.mark.asyncio
@pytest.mark.parametrize("tab_key", ["1", "4"])
async def test_o_and_y_on_a_tab_without_a_table_only_say_so(outside, tab_key):
    app = _app()
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _first_refresh(app)
        await _press(pilot, tab_key, "o", "y")
        assert _toasts(app) == [OTHER_TAB, OTHER_TAB]
    assert outside.untouched


@pytest.mark.asyncio
@pytest.mark.parametrize("tab_key", ["2", "3"])
async def test_o_and_y_with_nothing_selected_only_say_so(outside, tab_key):
    app = _app(RowsStubClient(clusters=[], runs=[]))
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _first_refresh(app, rows=False)
        await _press(pilot, tab_key, "o", "y")
        assert _toasts(app) == ["No row is selected", "No row is selected"]
    assert outside.untouched


@pytest.mark.asyncio
@pytest.mark.parametrize("run_page_url", ["", "javascript:alert(1)", "file:///x"])
async def test_o_on_a_run_without_a_web_page_opens_nothing(outside, run_page_url):
    (run,) = test_app._sample_runs()
    run = dataclasses.replace(run, run_page_url=run_page_url)
    app = _app(RowsStubClient(runs=[run]))
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _first_refresh(app)
        await _press(pilot, "3", "o")
        assert _toasts(app) == ["No page to open for run 884213"]
    assert outside.untouched


@pytest.mark.asyncio
async def test_o_on_a_cluster_opens_nothing_when_there_is_no_host(outside):
    app = _app(RowsStubClient(host=""))
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _first_refresh(app)
        await _press(pilot, "2", "o")
        assert _toasts(app) == ["No page to open for cluster 0512-abc"]
    assert outside.untouched


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("host", "opened", "open_toast"),
    [
        (
            HOST,
            [f"{HOST}/compute/clusters/0512-%5B%2Fid%5D"],
            "Opening cluster 0512-[/id] in the browser",
        ),
        ("", [], "No page to open for cluster 0512-[/id]"),
    ],
)
async def test_toasts_show_a_bracketed_id_literally(outside, host, opened, open_toast):
    cluster, _ = test_app._sample_clusters()
    cluster = dataclasses.replace(cluster, cluster_id="0512-[/id]")
    app = _app(RowsStubClient(clusters=[cluster], host=host))
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _first_refresh(app)
        await _press(pilot, "2", "y", "o")
        assert _toasts(app) == ["Copied 0512-[/id]", open_toast]
    assert outside.terminal == outside.native == ["0512-[/id]"]
    assert outside.opened == opened


@pytest.mark.asyncio
async def test_browser_that_cannot_be_started_does_not_end_the_app(
    outside, monkeypatch, caplog
):
    def open_url(_app: BricktopApp, _url: str) -> None:
        raise OSError("no browser here")

    monkeypatch.setattr(BricktopApp, "open_url", open_url)
    app = _app()
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await _first_refresh(app)
        await _press(pilot, "3", "o")
        assert app.is_running and app.return_code is None
        assert _toasts(app) == ["Could not open the browser"]
    assert outside.untouched
    failures = [r for r in caplog.records if r.name == "bricktop.app"]
    assert [r.getMessage() for r in failures] == ["opening the browser failed"]
    assert failures[0].exc_info is not None


@pytest.mark.asyncio
async def test_footer_lists_the_open_and_copy_keys():
    app = _app()
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        assert app.active_bindings["o"].binding.description == "Open"
        assert app.active_bindings["y"].binding.description == "Copy id"
        footer = {key.key: key.description for key in app.query("FooterKey")}
        assert footer["o"] == "Open"
        assert footer["y"] == "Copy id"


def test_help_lists_the_open_and_copy_keys():
    keys = dict(re.findall(r"^  \[b\](.+?)\[/b\] +(.+)$", HELP_BODY, flags=re.M))
    assert keys["o"] == "Open selected cluster or run in browser"
    assert keys["y"] == "Copy id of selected cluster or run"
    # The line of a key the help already had still parses the same way.
    assert keys["q"] == "Quit"
