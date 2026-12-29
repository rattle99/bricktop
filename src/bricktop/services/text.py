"""Workspace text made safe for the terminal bricktop draws in, and durations.

Whoever can name a run, a cluster or a warehouse can put an escape sequence in
that name. Imports nothing from the widgets or Textual, so the transports, the
notices and the summary can use it.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any, TypeVar

R = TypeVar("R")

# What a cluster, a warehouse or a run without a name is shown as.
UNNAMED = "(unnamed)"

# What a terminal obeys instead of showing. Neither Rich nor Textual drops ESC,
# so a name could clear the screen and the colours of a notebook traceback
# would repaint the card. In turn: a CSI sequence; an OSC string up to its BEL
# or ST, and no further than its line, so one left open costs only that; any
# other escape; the control characters but newline and tab.
_NOT_SHOWN = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]?"
    r"|\x1b\][^\x07\x1b\n]*(?:\x07|\x1b\\)?"
    r"|\x1b[ -/]*[0-~]?"
    r"|[\x00-\x08\x0b-\x1f\x7f-\x9f]"
)

# isprintable counts these out, but they are kept.
_KEPT = str.maketrans("", "", "\n\t")


def printable(text: str) -> str:
    """text without its escape sequences and control characters.

    text itself when it has none.
    """
    # Most text has none, and isprintable is far quicker than the pattern.
    if text.isprintable() or text.translate(_KEPT).isprintable():
        return text
    shown, removed = _NOT_SHOWN.subn("", text)
    return shown if removed else text


def short_error(exc: BaseException) -> str:
    """Trim a long SDK exception to the first sentence for the UI banner.

    The name of its type when it has no text, as a bare TimeoutError() has.
    """
    # An API error can quote workspace text, such as a name.
    text = printable(str(exc)).strip().replace("\n", " ")
    if not text:
        # An empty reason would read as no failure at all.
        return type(exc).__name__
    # SDK errors often append a Config dump after the first sentence.
    cut = text.find(". ")
    if 0 < cut < 200:
        return text[:cut].strip()
    return text[:240]


def fmt_duration(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    if seconds < 60:
        return f"{seconds}s"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m}m{s:02d}s"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}h{m:02d}m"
    d, h = divmod(h, 24)
    return f"{d}d{h:02d}h"


def _printable_value(value: Any) -> Any:
    """A str made printable, or a tuple with its strings made so; else value."""
    if isinstance(value, str):
        return printable(value)
    if isinstance(value, tuple):
        items = tuple(_printable_value(item) for item in value)
        return value if items == value else items
    return value


def printable_row(row: R) -> R:
    """A frozen row dataclass with its text made printable; row itself when it was.

    raw, the SDK object the row was made from, is passed on as it is.
    """
    changed: dict[str, Any] = {}
    for field in dataclasses.fields(row):
        if field.name == "raw":
            continue
        value = getattr(row, field.name)
        shown = _printable_value(value)
        if shown is not value:
            changed[field.name] = shown
    return dataclasses.replace(row, **changed) if changed else row
