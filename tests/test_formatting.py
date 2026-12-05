"""Start times as the Runs table and its detail panel show them."""

from __future__ import annotations

import time

import pytest

from bricktop.widgets.formatting import fmt_ago, fmt_started

SECOND_MS = 1000
MINUTE_MS = 60 * SECOND_MS
HOUR_MS = 60 * MINUTE_MS
DAY_MS = 24 * HOUR_MS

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
    ],
)
def test_fmt_ago_shows_the_largest_whole_unit(age_ms: int, shown: str):
    assert fmt_ago(START_MS, START_MS + age_ms) == shown


def test_fmt_ago_of_an_unknown_start_is_a_dash():
    assert fmt_ago(None) == "-"
    assert fmt_ago(None, START_MS) == "-"


@pytest.mark.parametrize("ahead_ms", [1, 5 * MINUTE_MS, 2 * DAY_MS])
def test_fmt_ago_of_a_start_in_the_future_is_zero_seconds(ahead_ms: int):
    assert fmt_ago(START_MS + ahead_ms, START_MS) == "0s ago"


def test_fmt_ago_measures_from_the_current_time_by_default():
    now_ms = int(time.time() * 1000)
    assert fmt_ago(now_ms - 12 * MINUTE_MS) == "12m ago"
    assert fmt_ago(now_ms + HOUR_MS) == "0s ago"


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


def test_fmt_started_of_an_unknown_start_is_a_dash():
    assert fmt_started(None) == "-"
    assert fmt_started(None, START_MS) == "-"


def test_fmt_started_measures_from_the_current_time_by_default(set_zone):
    set_zone("UTC0")
    start_ms = int(time.time() * 1000) - 3 * DAY_MS
    stamp = time.strftime("%Y-%m-%d %H:%M", time.gmtime(start_ms / 1000))
    assert fmt_started(start_ms) == f"3d ago ({stamp})"
