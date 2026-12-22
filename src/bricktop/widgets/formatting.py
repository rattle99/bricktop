"""Display helpers shared across widgets."""

from __future__ import annotations

import time

from rich.text import Text

from bricktop.services.databricks import ClusterRow

DAY_SECONDS = 24 * 60 * 60

# The most a state cell shows of a reason; the detail panel has the rest.
REASON_WIDTH = 28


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


def state_cell(state: str, style: str, reason: str) -> Text:
    """Return state as a table cell, with the reason after it in dim style.

    A reason longer than REASON_WIDTH is cut to that width, "..." included.
    A reason that only repeats the state is left out.
    """
    if not reason or reason == state:
        return cell(state, style)
    if len(reason) > REASON_WIDTH:
        reason = reason[: REASON_WIDTH - 3] + "..."
    # Each part carries its own style: a style on the cell as a whole would
    # colour the reason too.
    text = cell("")
    text.append(state, style)
    text.append(f" {reason}", "dim")
    return text


def short_user(user: str) -> str:
    """Return the part of a user's address before the "@"; a bare name whole."""
    return user.split("@")[0]


def join_texts(*texts: str) -> str:
    """Return the texts that say something as one line, a repeated one once."""
    lines = (" ".join(text.split()) for text in texts)
    return " - ".join(dict.fromkeys(line for line in lines if line))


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


def fmt_ago(start_ms: int | None, now_ms: int | None = None) -> str:
    """Return the time since start_ms in its largest whole unit, like "12m ago"."""
    if start_ms is None:
        return "-"
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    # A start ahead of the local clock is clock skew, so it reads as just now.
    seconds = max(0, now_ms - start_ms) // 1000
    if seconds < 60:
        return f"{seconds}s ago"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < DAY_SECONDS:
        return f"{seconds // 3600}h ago"
    return f"{seconds // DAY_SECONDS}d ago"


def fmt_started(start_ms: int | None, now_ms: int | None = None) -> str:
    """Return fmt_ago with the local clock time added, like "12m ago (14:02:10)"."""
    if start_ms is None:
        return "-"
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    # Once the start is a day old a clock time alone no longer says which day.
    days_old = now_ms - start_ms >= DAY_SECONDS * 1000
    clock = time.strftime(
        "%Y-%m-%d %H:%M" if days_old else "%H:%M:%S", time.localtime(start_ms / 1000)
    )
    return f"{fmt_ago(start_ms, now_ms)} ({clock})"


def fmt_window(window_ms: int) -> str:
    """Return a run window as the interface names it, like "24 hours" or "3 days".

    Whole days from 48 hours up, hours otherwise.
    """
    hours = window_ms // 3_600_000
    if hours >= 48 and hours % 24 == 0:
        return f"{hours // 24} days"
    return "1 hour" if hours == 1 else f"{hours} hours"


def fmt_workers(row: ClusterRow) -> str:
    if row.min_workers is not None and row.max_workers is not None:
        return f"{row.workers} ({row.min_workers}-{row.max_workers})"
    return str(row.workers)
