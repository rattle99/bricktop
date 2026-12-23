"""The core of the status command: ask the workspace once, in time, sum it up.

Imports nothing from the widgets or Textual.
"""

from __future__ import annotations

import dataclasses
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from bricktop.scope import Scope
from bricktop.services.protocol import Client
from bricktop.services.runs import combine_runs
from bricktop.services.text import printable
from bricktop.summary import Summary, summarize

T = TypeVar("T")

# How long `status` waits for the workspace. A status bar would rather show a
# placeholder than hang.
STATUS_TIMEOUT_SECONDS = 10

# One line in a status bar or a script's log, never a traceback.
_MAX_REASON = 200


class StatusError(Exception):
    """Why status has no answer; code 1 for a local cause, 2 for the workspace."""

    def __init__(self, reason: str, code: int) -> None:
        super().__init__(reason)
        self.code = code


def one_line_reason(reason: str) -> str:
    # An API error can quote workspace text, such as a name.
    line = " ".join(printable(reason).split())
    return line if len(line) <= _MAX_REASON else line[: _MAX_REASON - 3] + "..."


@dataclass(frozen=True)
class StatusAnswer:
    """What the workspace holds in scope, summarized.

    host is the one the client reports, else the configured one; user is
    who the client is signed in as; truncated says that a list of runs was
    cut off; now_ms is when the summary was made.
    """

    summary: Summary
    host: str
    user: str
    truncated: bool
    now_ms: int


def status_answer(
    factory: Callable[[], Client], scope: Scope, window_ms: int, host: str
) -> StatusAnswer:
    """For the worker thread: what the workspace holds in scope, summarized."""
    try:
        client = factory()
    except Exception as exc:  # noqa: BLE001
        raise StatusError(f"client setup failed: {exc}", 2) from exc
    try:
        me = client.me()
        clusters = client.fetch_all_purpose_clusters()
        # The window first: combine_runs needs the active runs to be the
        # later of the two.
        window = client.fetch_recent_runs(window_ms)
        runs = combine_runs(window, client.fetch_active_runs())
    except Exception as exc:  # noqa: BLE001
        raise StatusError(f"request failed: {exc}", 2) from exc
    scope = dataclasses.replace(scope, me=me)
    now_ms = int(time.time() * 1000)
    summary = summarize(
        [c for c in clusters if scope.matches_cluster(c)],
        [r for r in runs.rows if scope.matches_run(r)],
        now_ms,
    )
    return StatusAnswer(summary, client.host or host, me, runs.truncated, now_ms)


def in_time(task: Callable[[], T], seconds: float) -> T:
    """task's result, or a StatusError once seconds have passed.

    task runs in a daemon thread: a request that hangs cannot be cancelled,
    and that thread does not hold the process at exit.
    """
    outcome: dict[str, Any] = {}

    def work() -> None:
        try:
            outcome["result"] = task()
        except BaseException as exc:  # noqa: BLE001
            outcome["error"] = exc

    thread = threading.Thread(target=work, name="bricktop-status", daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise StatusError(f"timed out after {seconds:g}s", 2)
    if "error" in outcome:
        raise outcome["error"]
    return outcome["result"]
