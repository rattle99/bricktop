"""Stat cards along the top of the screen — value + sparkline of history."""

from __future__ import annotations

from collections import deque

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import Sparkline, Static

HISTORY_LEN = 30


class StatCard(Vertical):
    """A single stat box: title, big value, sparkline below."""

    DEFAULT_CSS = ""

    value: reactive[int] = reactive(0)

    def __init__(self, title: str, *, accent: str = "$primary", **kwargs) -> None:
        super().__init__(**kwargs)
        self._title = title
        self._accent = accent
        self._history: deque[float] = deque([0] * HISTORY_LEN, maxlen=HISTORY_LEN)
        self.add_class("stat-card")

    def compose(self) -> ComposeResult:
        yield Static(self._title, classes="stat-title")
        yield Static("0", classes="stat-value", id="value")
        yield Sparkline(list(self._history), id="spark")

    def push(self, v: int) -> None:
        self.value = int(v)
        self._history.append(float(v))
        if self.is_mounted:
            self.query_one("#value", Static).update(str(self.value))
            self.query_one("#spark", Sparkline).data = list(self._history)


class StatCardRow(Horizontal):
    """The four canonical cards. Exposes `push_*` setters."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.add_class("stat-row")

    def compose(self) -> ComposeResult:
        yield StatCard("Clusters", id="card-clusters")
        yield StatCard("Active runs", id="card-runs")
        yield StatCard("Workers", id="card-workers")
        yield StatCard("Failed (1h)", id="card-failed")

    def push_clusters(self, v: int) -> None:
        self.query_one("#card-clusters", StatCard).push(v)

    def push_runs(self, v: int) -> None:
        self.query_one("#card-runs", StatCard).push(v)

    def push_workers(self, v: int) -> None:
        self.query_one("#card-workers", StatCard).push(v)

    def push_failed(self, v: int) -> None:
        self.query_one("#card-failed", StatCard).push(v)
