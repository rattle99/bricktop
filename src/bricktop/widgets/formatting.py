"""Display helpers shared across widgets."""

from __future__ import annotations

import time
from collections.abc import Collection

from rich.text import Text

from bricktop.services.databricks import ClusterRow, RunLike, RunRow, WarehouseRow

# fmt_duration lives with the pure text helpers, so that the notices can use
# it; the widgets take it from here with the rest of their formatting.
from bricktop.services.text import UNNAMED, fmt_duration  # noqa: F401
from bricktop.summary import auto_stop, fmt_idle

DAY_SECONDS = 24 * 60 * 60

# The most a state cell shows of a reason; the detail panel has the rest.
REASON_WIDTH = 28

# The style of each state of a cluster or a warehouse.
STATE_STYLE = {
    "RUNNING": "bold green",
    "PENDING": "yellow",
    "RESTARTING": "yellow",
    "RESIZING": "yellow",
    "TERMINATING": "red",
    "TERMINATED": "dim",
    "ERROR": "bold red",
    "UNKNOWN": "dim",
    "STARTING": "yellow",
    "STOPPING": "red",
    "STOPPED": "dim",
    "DELETING": "red",
    "DELETED": "dim",
}

# The style of what is worth a look but is no failure, such as a long run.
HINT_STYLE = "yellow"

# The style of each idle level of a cluster or a warehouse.
IDLE_STYLE = {"warn": HINT_STYLE, "alert": "bold red"}

# The style of each lifecycle state and of each result of a run or a task.
LIFECYCLE_STYLE = {
    "RUNNING": "bold green",
    "PENDING": "yellow",
    "QUEUED": "yellow",
    "BLOCKED": "yellow",
    "WAITING_FOR_RETRY": "yellow",
    "TERMINATING": "red",
    "TERMINATED": "dim",
    "INTERNAL_ERROR": "bold red",
    "SKIPPED": "dim",
}

RESULT_STYLE = {
    "SUCCESS": "green",
    "FAILED": "bold red",
    "TIMEDOUT": "red",
    "CANCELED": "dim",
    "SUCCESS_WITH_FAILURES": "yellow",
    "UPSTREAM_FAILED": "red",
    "UPSTREAM_CANCELED": "dim",
    "EXCLUDED": "dim",
    "MAXIMUM_CONCURRENT_RUNS_REACHED": "yellow",
    "DISABLED": "dim",
}

# Before the name of a watched run, wherever a table shows one.
WATCH_MARK = "* "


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


def fmt_count(count: int, low: int | None, high: int | None) -> str:
    """Return count with the range it scales in, like "2 (1-4)", when it has one."""
    if low is not None and high is not None:
        return f"{count} ({low}-{high})"
    return str(count)


def fmt_workers(row: ClusterRow) -> str:
    return fmt_count(row.workers, row.min_workers, row.max_workers)


def fmt_size(row: ClusterRow | WarehouseRow) -> str:
    """The workers of a cluster; the size of a warehouse, its clusters while it runs.

    A running warehouse reads like "Small 1/2": one cluster now, two at most.
    """
    if isinstance(row, ClusterRow):
        return fmt_workers(row)
    if not row.is_alive:
        return row.size
    most = "" if row.max_clusters is None else f"/{row.max_clusters}"
    return f"{row.size} {row.clusters}{most}".strip()


def idle_cell(row: ClusterRow | WarehouseRow) -> Text:
    """Idle time against the auto-stop setting; "-" for compute not alive.

    A warehouse reports no idle time, so it shows "-" against its auto-stop.
    """
    if not row.is_alive:
        return cell("-")
    shown = f"{fmt_idle(row.idle_seconds)} / {auto_stop(row)}"
    return cell(shown, IDLE_STYLE.get(row.idle_level, ""))


def state_text(row: RunLike, with_reason: bool) -> Text:
    """The shown state of a run, or of a task of one, in the style of that state."""
    shown = row.shown_state
    styles = LIFECYCLE_STYLE if shown == row.lifecycle_state else RESULT_STYLE
    return state_cell(shown, styles.get(shown, ""), row.reason if with_reason else "")


def name_cell(row: RunRow, watched: Collection[int]) -> Text:
    """The name of a run as a cell, after WATCH_MARK when its id is in watched."""
    mark = WATCH_MARK if row.run_id in watched else ""
    return cell(f"{mark}{row.run_name or UNNAMED}")


def fmt_run_duration(row: RunRow) -> str:
    """How long the run has taken, then what its job usually takes when known."""
    took = fmt_duration(row.duration_seconds)
    usual = row.usual_seconds
    if usual is None:
        return took
    # The seconds of a median are noise: whole minutes, as an idle time has
    # them, unless that would say 0m.
    shown = fmt_duration(usual) if usual < 60 else fmt_idle(usual)
    return f"{took}, usually {shown}"


def why(row: RunRow) -> str:
    """Why the run failed or is waiting, in full; empty for any other run."""
    if row.is_failed:
        return join_texts(
            row.termination_code, row.termination_message, row.state_message
        )
    if row.is_waiting:
        return join_texts(row.queue_reason, row.state_message)
    return ""
