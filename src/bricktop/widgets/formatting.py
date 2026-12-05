"""Display helpers shared across widgets."""

from __future__ import annotations

from rich.text import Text

from bricktop.services.databricks import ClusterRow


def esc(value: object) -> str:
    """Return value as text that is safe to interpolate into a markup string."""
    if value is None:
        return ""
    # textual.markup.escape only guards closed lower-case tags: "[PROD] x"
    # would still lose its prefix and "x [/" would still raise. The tokenizer
    # takes any bracket as a tag unless a backslash precedes it.
    text = str(value).replace("[", "\\[")
    if text.endswith("\\"):
        # A trailing backslash would escape the bracket of the tag that
        # follows, and markup cannot escape a backslash; a zero-width space
        # keeps the two apart.
        text += "\u200b"
    return text


def cell(text: str, style: str = "") -> Text:
    """Return text as a table cell: shown literally, cropped instead of wrapped."""
    return Text(text, style=style, no_wrap=True)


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


def fmt_workers(row: ClusterRow) -> str:
    if row.min_workers is not None and row.max_workers is not None:
        return f"{row.workers} ({row.min_workers}-{row.max_workers})"
    return str(row.workers)
