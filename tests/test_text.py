"""Tests for the text made printable before it reaches the terminal."""

from __future__ import annotations

import pytest

from bricktop.services.text import printable, printable_row, short_error
from tests.helpers import run_row


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("\x1b[1;31mred\x1b[0m", "red"),
        ("\x1b]0;title\x07name", "name"),
        ("\x1bcname", "name"),
        ("bell\x07 and C1\x9b", "bell and C1"),
        ("one\ntwo\tthree", "one\ntwo\tthree"),
    ],
)
def test_printable_drops_what_a_terminal_would_obey(text, shown):
    assert printable(text) == shown
    # Text with nothing to drop is not copied, nor is a row of such text.
    assert printable(shown) is shown
    row = run_row(run_name=shown)
    assert printable_row(row) is row


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (RuntimeError("Not found.\nConfig: host=https://dbc.example. "), "Not found"),
        # A first sentence too long to be one is cut at the cap instead.
        (
            RuntimeError("x" * 210 + ". Config: " + "y" * 100),
            "x" * 210 + ". Config: " + "y" * 20,
        ),
        # Without text, the type names it: an empty reason would be no failure.
        (TimeoutError(), "TimeoutError"),
    ],
)
def test_short_error_keeps_the_first_sentence_up_to_a_cap(error, shown):
    assert short_error(error) == shown
