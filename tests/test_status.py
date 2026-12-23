"""Tests for the core of the status command: its answer and its one-line reason."""

from __future__ import annotations

import pytest

from bricktop.scope import Scope
from bricktop.status import one_line_reason, status_answer
from tests.helpers import DAY_MS, HOST, StubClient

CONFIGURED = "https://dbc-a.example"


@pytest.mark.parametrize(
    ("reason", "line"),
    [
        ("request failed:\n  Not\tFound ", "request failed: Not Found"),
        # Cut to the cap, the dots included.
        ("x" * 300, "x" * 197 + "..."),
    ],
)
def test_reason_is_one_line_single_spaced_and_capped(reason, line):
    assert one_line_reason(reason) == line


@pytest.mark.parametrize(
    ("client_host", "truncated", "host"),
    [
        (HOST, False, HOST),
        # A client that reports no host leaves the configured one.
        ("", True, CONFIGURED),
    ],
)
def test_answer_has_the_host_and_whether_a_list_of_runs_was_cut_off(
    client_host, truncated, host
):
    client = StubClient(host=client_host)
    client.truncated = truncated
    scope = Scope("mine", "", "", "")

    answer = status_answer(lambda: client, scope, DAY_MS, CONFIGURED)

    assert (answer.host, answer.truncated) == (host, truncated)
