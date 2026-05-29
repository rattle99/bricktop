"""Activity pane: merged stream of cluster events and run state transitions.

Entity names are colored by a hash so each entity's lines form a visible
lane in the scrollback.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import RichLog, Static

ENTITY_PALETTE = (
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
)


@dataclass(frozen=True)
class ActivityEvent:
    timestamp_ms: int
    entity: str
    kind: str
    summary: str


def _entity_color(entity: str) -> str:
    return ENTITY_PALETTE[hash(entity) % len(ENTITY_PALETTE)]


def _fmt_time(ms: int) -> str:
    if ms <= 0:
        ms = int(time.time() * 1000)
    return time.strftime("%H:%M:%S", time.localtime(ms / 1000))


class ActivityPane(VerticalScroll):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.add_class("activity-pane")
        self._seen: set[tuple[int, str, str, str]] = set()

    def compose(self) -> ComposeResult:
        yield Static(
            "[b]Activity[/b]  [dim]merged events, newest at the bottom[/dim]",
            id="activity-header",
            markup=True,
        )
        yield RichLog(
            id="activity-log",
            highlight=False,
            markup=True,
            wrap=False,
            max_lines=2000,
        )

    def merge(self, events: list[ActivityEvent]) -> None:
        if not events:
            return
        log = self.query_one("#activity-log", RichLog)
        # Sort oldest first; RichLog appends downward, so newest lands at the bottom.
        fresh = [e for e in events if self._tuple(e) not in self._seen]
        fresh.sort(key=lambda e: e.timestamp_ms)
        for e in fresh:
            self._seen.add(self._tuple(e))
            line = Text.assemble(
                (f"{_fmt_time(e.timestamp_ms)} ", "dim"),
                (f"[{e.kind}] ", "dim"),
                (e.entity, _entity_color(e.entity)),
                "  ",
                e.summary,
            )
            log.write(line)

    @staticmethod
    def _tuple(e: ActivityEvent) -> tuple[int, str, str, str]:
        return (e.timestamp_ms, e.entity, e.kind, e.summary)
