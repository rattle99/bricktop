"""Start times and the run window as the Runs tab shows them."""

from __future__ import annotations

import pytest

from bricktop.widgets.formatting import fmt_ago, fmt_started, fmt_window
from tests.helpers import DAY_MS, HOUR_MS, MINUTE_MS, SECOND_MS

# 2026-01-03 14:02:10 UTC
START_MS = 1_767_448_930_000


@pytest.mark.parametrize(
    ("age_ms", "shown"),
    [
        (0, "0s ago"),
        (SECOND_MS - 1, "0s ago"),
        (45 * SECOND_MS, "45s ago"),
        (59 * SECOND_MS, "59s ago"),
        (MINUTE_MS - 1, "59s ago"),
        (60 * SECOND_MS, "1m ago"),
        (12 * MINUTE_MS, "12m ago"),
        (59 * MINUTE_MS, "59m ago"),
        (HOUR_MS - 1, "59m ago"),
        (60 * MINUTE_MS, "1h ago"),
        (3 * HOUR_MS, "3h ago"),
        (23 * HOUR_MS, "23h ago"),
        (DAY_MS - 1, "23h ago"),
        (24 * HOUR_MS, "1d ago"),
        (2 * DAY_MS, "2d ago"),
        (400 * DAY_MS, "400d ago"),
        # A start in the future is clock skew: it reads as just now.
        (-1, "0s ago"),
        (-5 * MINUTE_MS, "0s ago"),
        (-2 * DAY_MS, "0s ago"),
    ],
)
def test_fmt_ago_shows_the_largest_whole_unit(age_ms: int, shown: str):
    assert fmt_ago(START_MS, START_MS + age_ms) == shown


@pytest.mark.parametrize("fmt", [fmt_ago, fmt_started])
def test_unknown_start_is_a_dash(fmt):
    assert fmt(None) == "-"
    assert fmt(None, START_MS) == "-"


@pytest.mark.parametrize(
    ("age_ms", "shown"),
    [
        (45 * SECOND_MS, "45s ago (14:02:10)"),
        (12 * MINUTE_MS, "12m ago (14:02:10)"),
        (DAY_MS - 1, "23h ago (14:02:10)"),
        (DAY_MS, "1d ago (2026-01-03 14:02)"),
        (2 * DAY_MS, "2d ago (2026-01-03 14:02)"),
        (-5 * MINUTE_MS, "0s ago (14:02:10)"),
    ],
)
def test_fmt_started_adds_the_clock_time_and_the_date_after_a_day(
    set_zone, age_ms: int, shown: str
):
    set_zone("UTC0")
    assert fmt_started(START_MS, START_MS + age_ms) == shown


def test_fmt_started_shows_the_clock_of_the_local_zone(set_zone):
    set_zone("AHEAD-10")
    assert fmt_started(START_MS, START_MS + 12 * MINUTE_MS) == "12m ago (00:02:10)"
    assert fmt_started(START_MS, START_MS + 2 * DAY_MS) == "2d ago (2026-01-04 00:02)"


@pytest.mark.parametrize(
    ("hours", "shown"),
    [
        (1, "1 hour"),
        (47, "47 hours"),
        (48, "2 days"),
        (50, "50 hours"),
        (168, "7 days"),
    ],
)
def test_fmt_window_shows_whole_days_from_48_hours_and_hours_otherwise(hours, shown):
    assert fmt_window(hours * HOUR_MS) == shown
