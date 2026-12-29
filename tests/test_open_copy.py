"""The o and y keys: open the page of the selected row, copy its link.

The outside fixture stands in for the browser and for both ways to the
clipboard in every test of this module, so none of them reaches the real ones.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import pytest
from textual.widgets import DataTable

from bricktop import clipboard
from bricktop.app import BricktopApp
from bricktop.screens.help import HELP_BODY
from tests.helpers import (
    HOST,
    StubClient,
    cluster_row,
    failed_run,
    make_app,
    run_row,
    settled,
    toasts,
    warehouse_row,
)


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


@pytest.mark.asyncio
async def test_o_opens_and_y_copies_the_selected_row_of_either_tab(outside):
    app = make_app(StubClient(warehouses=[warehouse_row("3f1c")]))
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        # A tab without a table has no row to act on, which they only say.
        await pilot.press("4", "o", "y")
        await pilot.pause()
        assert len(toasts(app)) == 2
        assert outside.untouched

        await pilot.press("2", "o")
        # The warehouse runs, so it comes before the cluster that does not.
        app.query_one("#compute-table", DataTable).move_cursor(row=1)
        await pilot.press("o", "y", "3", "o", "y")
        await pilot.pause()
        assert outside.opened == [
            f"{HOST}/compute/clusters/0512-abc",
            f"{HOST}/sql/warehouses/3f1c",
            f"{HOST}/#job/42/run/884213",
        ]
        # y copies the page o opens.
        assert outside.terminal == outside.native == outside.opened[1:]
        # Each says what it did, and to which row.
        ids = ["0512-abc", "warehouse 3f1c", "warehouse 3f1c", "884213", "884213"]
        for row_id, toast in zip(ids, toasts(app)[2:], strict=True):
            assert row_id in toast, toast


@pytest.mark.asyncio
async def test_o_on_the_now_tab_opens_the_row_of_the_table_that_has_the_focus(outside):
    app = make_app(StubClient(runs=[failed_run(1), run_row(2)]))
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        # The focus starts on Needs attention, which has a row. Tab moves it to
        # Running, and from the tab bar neither table has it.
        await pilot.press("o", "tab", "o", "shift+tab", "shift+tab", "o")
        await pilot.pause()
        assert outside.opened == [f"{HOST}/#job/42/run/{n}" for n in (1, 2, 1)]


@pytest.mark.asyncio
async def test_o_and_y_without_a_web_page_or_a_row_only_say_so(outside):
    # No host to find a cluster page on, and a run page that is no web URL.
    cluster = cluster_row("0512-[/id]")
    run = run_row(run_page_url="javascript:alert(1)")
    app = make_app(StubClient([cluster], [run], host=""), host="")
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        await pilot.press("2", "y", "o", "3", "y", "o")
        # A filter that hides every row leaves none selected.
        await pilot.press("slash", "z", "z", "enter", "o", "y")
        await pilot.pause()
        # The toasts show the id as it is.
        no_cluster_link, no_cluster_page, no_run_link, no_run_page, *no_row = toasts(
            app
        )
        assert "0512-[/id]" in no_cluster_link and "0512-[/id]" in no_cluster_page
        assert "884213" in no_run_link and "884213" in no_run_page
        assert len(no_row) == 2
    assert outside.untouched


@pytest.mark.asyncio
async def test_browser_that_cannot_be_started_does_not_end_the_app(
    outside, monkeypatch, caplog
):
    def open_url(_app: BricktopApp, _url: str) -> None:
        raise OSError("no browser here")

    monkeypatch.setattr(BricktopApp, "open_url", open_url)
    app = make_app()
    async with app.run_test(size=(140, 40), notifications=True) as pilot:
        await settled(app)
        await pilot.press("3", "o")
        await pilot.pause()
        assert app.is_running and app.return_code is None
        assert len(toasts(app)) == 1
    assert outside.untouched
    failures = [r for r in caplog.records if r.name == "bricktop.app"]
    assert [r.getMessage() for r in failures] == ["opening the browser failed"]
    assert failures[0].exc_info is not None


def test_help_lists_the_open_and_copy_keys():
    keys = dict(re.findall(r"^  \[b\](.+?)\[/b\] +(.+)$", HELP_BODY, flags=re.M))
    # The line of a key the help already had still parses the same way.
    assert {"o", "y", "q"} <= set(keys)
