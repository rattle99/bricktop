"""Activity tab — merged stream of cluster events + run state transitions.

Entity-name colour is derived from a hash so a single entity's lines form
a visual "lane" in the scrollback.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import RichLog, Static

ENTITY_PALETTE = [
    "cyan",
    "magenta",
    "yellow",
    "green",
    "blue",
    "bright_cyan",
    "bright_magenta",
    "bright_yellow",
    "bright_green",
    "bright_blue",
]


@dataclass(frozen=True)
class ActivityEvent:
    timestamp_ms: int
    entity: str
    kind: str  # e.g., "CLUSTER", "RUN"
    summary: str

    def key(self) -> tuple[int, str, str, str]:
        return (self.timestamp_ms, self.entity, self.kind, self.summary)


def _entity_color(entity: str) -> str:
    return ENTITY_PALETTE[hash(entity) % len(ENTITY_PALETTE)]


def _fmt_time(ms: int) -> str:
    if ms <= 0:
        ms = int(time.time() * 1000)
    return time.strftime("%H:%M:%S", time.localtime(ms / 1000))


class ActivityPane(VerticalScroll):
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.add_class("activity-pane")
        self._seen: set[tuple[int, str, str, str]] = set()

    def compose(self) -> ComposeResult:
        yield Static(
            "[b]Activity[/b]  [dim]· merged events, newest first[/dim]",
            id="activity-header",
            markup=True,
        )
        yield RichLog(
            id="activity-log", highlight=False, markup=True, wrap=False, max_lines=2000
        )

    def merge(self, events: list[ActivityEvent]) -> None:
        if not events:
            return
        log = self.query_one("#activity-log", RichLog)
        # Sort oldest first so the newest ends up at the bottom of RichLog
        # (RichLog appends downward).
        fresh = [e for e in events if e.key() not in self._seen]
        fresh.sort(key=lambda e: e.timestamp_ms)
        for e in fresh:
            self._seen.add(e.key())
            ts = _fmt_time(e.timestamp_ms)
            color = _entity_color(e.entity)
            line = Text.assemble(
                (f"{ts} ", "dim"),
                (f"[{e.kind}] ", "dim"),
                (e.entity, color),
                "  ",
                e.summary,
            )
            log.write(line)
