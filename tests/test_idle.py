"""Idle time against the auto-stop setting: the level, the cell and the panel."""

from __future__ import annotations

import dataclasses
import time

import pytest
from rich.text import Text
from textual.content import Content

from bricktop.services.databricks import IDLE_ALERT_SECONDS, ClusterRow
from bricktop.widgets.clusters_pane import ClustersPane

NOW_MS = 1_700_000_000_000
MINUTE = 60
HOUR = 60 * MINUTE
DAY = 24 * HOUR

IDLE_COLUMN = ClustersPane.COLUMNS.index("Idle")


@pytest.fixture(autouse=True)
def clock_stands_still(monkeypatch):
    """Idle time is measured against the clock; a limit is tested to the second."""
    monkeypatch.setattr(time, "time", lambda: NOW_MS / 1000)


def _cluster(
    state: str = "RUNNING", idle: int | None = None, auto_stop: int | None = None
) -> ClusterRow:
    """A cluster idle for so many seconds, with auto-stop set to so many minutes."""
    return ClusterRow(
        cluster_id="0512-abc",
        name="eng-shared",
        state=state,
        workers=2,
        min_workers=None,
        max_workers=None,
        dbr="14.3.x-scala2.12",
        node_type="i3.xlarge",
        creator="me@example.com",
        start_time_ms=NOW_MS - 3 * DAY * 1000,
        last_restarted_ms=None,
        last_activity_ms=None if idle is None else NOW_MS - idle * 1000,
        source="UI",
        raw=None,
        autotermination_minutes=auto_stop,
    )


def test_row_built_without_the_setting_has_auto_stop_off():
    given = dataclasses.asdict(_cluster(auto_stop=60))
    del given["autotermination_minutes"]

    row = ClusterRow(**given)

    assert row.autotermination_minutes is None
    assert (row.auto_stop_seconds, row.idle_level) == (None, "warn")


@pytest.mark.parametrize(
    ("minutes", "seconds"),
    [(None, None), (0, None), (-1, None), (1, 60), (60, 3600), (10_000, 600_000)],
)
def test_auto_stop_seconds(minutes, seconds):
    assert _cluster(auto_stop=minutes).auto_stop_seconds == seconds


def test_idle_alert_threshold_is_thirty_minutes():
    assert IDLE_ALERT_SECONDS == 30 * MINUTE


@pytest.mark.parametrize(
    ("state", "idle", "auto_stop", "level"),
    [
        # A cluster that is not alive costs nothing, whatever it carries.
        ("TERMINATED", 2 * HOUR, None, ""),
        ("TERMINATED", None, 0, ""),
        ("TERMINATED", 2 * HOUR, 60, ""),
        ("TERMINATING", 2 * HOUR, 0, ""),
        ("PENDING", None, None, ""),
        ("ERROR", 2 * HOUR, 0, ""),
        ("UNKNOWN", None, 0, ""),
        # Auto-stop off: an alert from 30 minutes of idle time on.
        ("RUNNING", 0, None, ""),
        ("RUNNING", 12 * MINUTE, None, ""),
        ("RUNNING", 30 * MINUTE - 1, None, ""),
        ("RUNNING", 30 * MINUTE, None, "alert"),
        ("RUNNING", 30 * MINUTE + 1, None, "alert"),
        ("RUNNING", 3 * DAY, None, "alert"),
        # Zero switches auto-stop off just as a missing value does.
        ("RUNNING", 30 * MINUTE - 1, 0, ""),
        ("RUNNING", 30 * MINUTE, 0, "alert"),
        ("RESIZING", 45 * MINUTE, 0, "alert"),
        ("RESTARTING", 45 * MINUTE, None, "alert"),
        # Auto-stop off and no idle time reported: a warning.
        ("RUNNING", None, None, "warn"),
        ("RUNNING", None, 0, "warn"),
        ("RESIZING", None, None, "warn"),
        # Auto-stop on: an alert only once the idle time is beyond the limit.
        ("RUNNING", 12 * MINUTE, 60, ""),
        ("RUNNING", 60 * MINUTE - 1, 60, ""),
        ("RUNNING", 60 * MINUTE, 60, ""),
        ("RUNNING", 60 * MINUTE + 1, 60, "alert"),
        ("RUNNING", 3 * HOUR, 60, "alert"),
        ("RESTARTING", 11 * MINUTE, 10, "alert"),
        # The 30 minutes do not count for a cluster that stops by itself.
        ("RUNNING", 45 * MINUTE, 120, ""),
        ("RUNNING", 12 * MINUTE, 10, "alert"),
        # Auto-stop on and no idle time reported: the cluster still stops.
        ("RUNNING", None, 60, ""),
        ("RESIZING", None, 10, ""),
    ],
)
def test_idle_level(state, idle, auto_stop, level):
    assert _cluster(state, idle, auto_stop).idle_level == level


def test_idle_time_is_never_longer_than_uptime():
    # Restarted ten minutes ago, still carrying the activity time of before.
    row = dataclasses.replace(
        _cluster("RUNNING", 2 * HOUR, 60), last_restarted_ms=NOW_MS - 10 * MINUTE * 1000
    )

    assert row.idle_seconds == row.uptime_seconds == 10 * MINUTE
    assert row.idle_level == ""


@pytest.mark.parametrize(
    ("row", "shown", "style"),
    [
        # Not alive: no idle time to hold against anything.
        (_cluster("TERMINATED", 2 * HOUR, 60), "-", ""),
        (_cluster("TERMINATED", None, 0), "-", ""),
        (_cluster("PENDING", None, None), "-", ""),
        # Auto-stop on.
        (_cluster("RUNNING", 12 * MINUTE, 60), "12m / 60m", ""),
        (_cluster("RUNNING", 60 * MINUTE, 60), "1h00m / 60m", ""),
        (_cluster("RUNNING", 60 * MINUTE + 1, 60), "1h00m / 60m", "bold red"),
        (_cluster("RUNNING", 75 * MINUTE, 60), "1h15m / 60m", "bold red"),
        (_cluster("RUNNING", None, 60), "- / 60m", ""),
        (_cluster("RUNNING", 12 * MINUTE, 10_000), "12m / 10000m", ""),
        # Auto-stop off.
        (_cluster("RUNNING", 12 * MINUTE, None), "12m / off", ""),
        (_cluster("RUNNING", 12 * MINUTE, 0), "12m / off", ""),
        (_cluster("RUNNING", 30 * MINUTE - 1, 0), "29m / off", ""),
        (_cluster("RUNNING", 30 * MINUTE, 0), "30m / off", "bold red"),
        (_cluster("RESIZING", 45 * MINUTE, None), "45m / off", "bold red"),
        (_cluster("RUNNING", 2 * DAY + 3 * HOUR, 0), "2d03h / off", "bold red"),
        (_cluster("RUNNING", None, None), "- / off", "yellow"),
        (_cluster("RESTARTING", None, 0), "- / off", "yellow"),
        # Below an hour the idle time is in whole minutes.
        (_cluster("RUNNING", 0, 60), "0m / 60m", ""),
        (_cluster("RUNNING", 45, 60), "0m / 60m", ""),
        (_cluster("RUNNING", 12 * MINUTE + 59, 60), "12m / 60m", ""),
        (_cluster("RUNNING", 59 * MINUTE + 59, 60), "59m / 60m", ""),
    ],
)
def test_idle_cell_sets_idle_time_against_auto_stop(row, shown, style):
    made = ClustersPane().cells(row)[IDLE_COLUMN]

    assert isinstance(made, Text)
    assert (made.plain, made.style, made.spans) == (shown, style, [])
    assert made.no_wrap is True


def _panel(row: ClusterRow) -> list[Content]:
    return Content.from_markup(ClustersPane().render_detail(row)).split("\n")


def _style(line: Content) -> str:
    """The one style that covers the whole line, or "" for a line without any."""
    if not line.spans:
        return ""
    (span,) = line.spans
    assert (span.start, span.end) == (0, len(line.plain))
    return str(span.style)


@pytest.mark.parametrize(
    ("row", "idle", "style", "auto_stop"),
    [
        (_cluster("RUNNING", 12 * MINUTE, 60), "idle: 12m00s", "", "auto-stop: 60m"),
        (
            _cluster("RUNNING", 75 * MINUTE, 60),
            "idle: 1h15m",
            "bold red",
            "auto-stop: 60m",
        ),
        (_cluster("RUNNING", None, 60), "idle: -", "", "auto-stop: 60m"),
        (_cluster("RUNNING", 12 * MINUTE, 0), "idle: 12m00s", "", "auto-stop: off"),
        (
            _cluster("RUNNING", 45 * MINUTE, None),
            "idle: 45m00s",
            "bold red",
            "auto-stop: off",
        ),
        (_cluster("RUNNING", None, None), "idle: -", "yellow", "auto-stop: off"),
        (_cluster("RUNNING", None, 0), "idle: -", "yellow", "auto-stop: off"),
        # A cluster that is not alive keeps both lines, in no colour, and has
        # no idle time, as in the cell.
        (_cluster("TERMINATED", 2 * HOUR, 60), "idle: -", "", "auto-stop: 60m"),
        (_cluster("TERMINATED", None, 0), "idle: -", "", "auto-stop: off"),
    ],
)
def test_panel_ends_with_the_idle_line_and_the_auto_stop_line(
    row, idle, style, auto_stop
):
    made = ClustersPane().cells(row)[IDLE_COLUMN]
    uptime_line, idle_line, auto_stop_line = _panel(row)[-3:]

    assert uptime_line.plain.startswith("uptime: ")
    assert (idle_line.plain, _style(idle_line)) == (idle, style)
    # The line takes the colour of the cell.
    assert _style(idle_line) == made.style
    assert (auto_stop_line.plain, _style(auto_stop_line)) == (auto_stop, "")
