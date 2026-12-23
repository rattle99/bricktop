"""Idle time against the auto-stop setting: the level, the cell and the panel."""

from __future__ import annotations

import dataclasses

import pytest
from rich.text import Text
from textual.content import Content

from bricktop.services.databricks import ClusterRow
from bricktop.widgets.clusters_pane import ClustersPane
from tests.helpers import FIXED_MS, cluster_row, panel

# Idle time is measured against the clock; a limit is tested to the second.
pytestmark = pytest.mark.usefixtures("clock_stands_still")

MINUTE = 60
HOUR = 60 * MINUTE
DAY = 24 * HOUR

IDLE_COLUMN = ClustersPane.COLUMNS.index("Idle")


def _cluster(
    state: str = "RUNNING", idle: int | None = None, auto_stop: int | None = None
) -> ClusterRow:
    """A cluster idle for so many seconds, with auto-stop set to so many minutes.

    It started three days ago: activity from before then leaves it no idle time.
    """
    return cluster_row(
        state=state,
        start_time_ms=FIXED_MS - 3 * DAY * 1000,
        last_activity_ms=None if idle is None else FIXED_MS - idle * 1000,
        autotermination_minutes=auto_stop,
    )


@pytest.mark.parametrize(
    ("minutes", "seconds"),
    [(None, None), (0, None), (-1, None), (1, 60), (60, 3600), (10_000, 600_000)],
)
def test_auto_stop_seconds(minutes, seconds):
    assert _cluster(auto_stop=minutes).auto_stop_seconds == seconds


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
        # Auto-stop off and no idle time known, none reported or only from
        # before the start: a warning.
        ("RUNNING", None, None, "warn"),
        ("RUNNING", None, 0, "warn"),
        ("RESIZING", None, None, "warn"),
        ("RUNNING", 4 * DAY, None, "warn"),
        # Auto-stop on: never an alert, the workspace stops the cluster itself.
        ("RUNNING", 12 * MINUTE, 60, ""),
        ("RUNNING", 60 * MINUTE + 1, 60, ""),
        ("RUNNING", 3 * DAY, 60, ""),
        ("RESTARTING", 11 * MINUTE, 10, ""),
        ("RUNNING", 45 * MINUTE, 120, ""),
        ("RUNNING", None, 60, ""),
        ("RESIZING", None, 10, ""),
        ("RUNNING", 4 * DAY, 60, ""),
    ],
)
def test_idle_level(state, idle, auto_stop, level):
    assert _cluster(state, idle, auto_stop).idle_level == level


def test_uptime_counts_from_the_last_start():
    assert _cluster("RUNNING").uptime_seconds == 3 * DAY
    row = dataclasses.replace(
        _cluster("RUNNING"), last_restarted_ms=FIXED_MS - 10 * MINUTE * 1000
    )

    assert row.uptime_seconds == 10 * MINUTE


def _ago(seconds: int | None) -> int | None:
    return None if seconds is None else FIXED_MS - seconds * 1000


@pytest.mark.parametrize(
    ("start", "restart", "activity", "idle"),
    [
        # Activity since the current start, or at it: the time since then.
        (3 * DAY, None, 2 * HOUR, 2 * HOUR),
        (3 * DAY, None, 3 * DAY, 3 * DAY),
        (3 * DAY, 10 * MINUTE, 5 * MINUTE, 5 * MINUTE),
        # Activity from before the current start says nothing about this run,
        # also when it falls between the first start and a restart.
        (3 * DAY, None, 3 * DAY + 1, None),
        (3 * DAY, 10 * MINUTE, 2 * HOUR, None),
        # The start unknown: the time since the activity, however long.
        (None, None, 4 * DAY, 4 * DAY),
        (3 * DAY, None, None, None),
    ],
)
def test_idle_time_counts_only_activity_since_the_current_start(
    start, restart, activity, idle
):
    row = cluster_row(
        start_time_ms=_ago(start),
        last_restarted_ms=_ago(restart),
        last_activity_ms=_ago(activity),
    )

    assert row.idle_seconds == idle


@pytest.mark.parametrize(
    ("row", "shown", "style"),
    [
        # Not alive: no idle time to hold against anything.
        (_cluster("TERMINATED", 2 * HOUR, 60), "-", ""),
        (_cluster("TERMINATED", None, 0), "-", ""),
        (_cluster("PENDING", None, None), "-", ""),
        # Auto-stop on: no colour, even past the limit.
        (_cluster("RUNNING", 12 * MINUTE, 60), "12m / 60m", ""),
        (_cluster("RUNNING", 60 * MINUTE, 60), "1h00m / 60m", ""),
        (_cluster("RUNNING", 75 * MINUTE, 60), "1h15m / 60m", ""),
        (_cluster("RUNNING", None, 60), "- / 60m", ""),
        (_cluster("RUNNING", 4 * DAY, 60), "- / 60m", ""),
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
        (_cluster("RUNNING", 4 * DAY, None), "- / off", "yellow"),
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
        (_cluster("RUNNING", 75 * MINUTE, 60), "idle: 1h15m", "", "auto-stop: 60m"),
        (_cluster("RUNNING", None, 60), "idle: -", "", "auto-stop: 60m"),
        (_cluster("RUNNING", 4 * DAY, 60), "idle: -", "", "auto-stop: 60m"),
        (_cluster("RUNNING", 12 * MINUTE, 0), "idle: 12m00s", "", "auto-stop: off"),
        (
            _cluster("RUNNING", 45 * MINUTE, None),
            "idle: 45m00s",
            "bold red",
            "auto-stop: off",
        ),
        (_cluster("RUNNING", None, None), "idle: -", "yellow", "auto-stop: off"),
        (_cluster("RUNNING", None, 0), "idle: -", "yellow", "auto-stop: off"),
        (_cluster("RUNNING", 4 * DAY, 0), "idle: -", "yellow", "auto-stop: off"),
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
    uptime_line, idle_line, auto_stop_line = panel(ClustersPane(), row)[-3:]

    assert uptime_line.plain.startswith("uptime: ")
    assert (idle_line.plain, _style(idle_line)) == (idle, style)
    # The line takes the colour of the cell.
    assert _style(idle_line) == made.style
    assert (auto_stop_line.plain, _style(auto_stop_line)) == (auto_stop, "")
