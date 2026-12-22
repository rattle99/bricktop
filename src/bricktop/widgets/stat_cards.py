"""Stat cards: title, big value, sparkline of recent history.

The four cards count the four lists of a Summary. The two that count runs
get a point per fetch of the runs and the two that count clusters a point per
fetch of the clusters, so each sparkline moves at the pace of its own data.
"""

from __future__ import annotations

from collections import deque
from typing import Any

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.widgets import Sparkline, Static

from bricktop.summary import Summary

HISTORY_LEN = 30


class StatCard(Vertical):
    value: reactive[int] = reactive(0)

    def __init__(self, title: str, *, alerts: bool = False, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._title = title
        # Whether a value above zero is bad news: the card then has class alert.
        self._alerts = alerts
        self._history: deque[float] = deque([0] * HISTORY_LEN, maxlen=HISTORY_LEN)
        self.add_class("stat-card")

    def compose(self) -> ComposeResult:
        yield Static(self._title, classes="stat-title")
        yield Static("0", classes="stat-value", id="value")
        yield Sparkline(list(self._history), id="spark")

    def push(self, v: int) -> None:
        self.value = int(v)
        self._history.append(float(v))
        self.set_class(self._alerts and self.value > 0, "alert")
        if self.is_mounted:
            self.query_one("#value", Static).update(str(self.value))
            self.query_one("#spark", Sparkline).data = list(self._history)


class StatCardRow(Horizontal):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.add_class("stat-row")

    def compose(self) -> ComposeResult:
        yield StatCard("Running", id="card-runs")
        yield StatCard("Failed (24h)", id="card-failed", alerts=True)
        yield StatCard("Idle", id="card-idle", alerts=True)
        yield StatCard("Clusters up", id="card-clusters")

    def push_runs(self, summary: Summary) -> None:
        """Push the cards that count runs: Running and Failed."""
        self.query_one("#card-runs", StatCard).push(len(summary.running))
        self.query_one("#card-failed", StatCard).push(len(summary.failed))

    def push_clusters(self, summary: Summary) -> None:
        """Push the cards that count clusters: Idle and Clusters up."""
        self.query_one("#card-idle", StatCard).push(len(summary.idle))
        self.query_one("#card-clusters", StatCard).push(len(summary.up))
