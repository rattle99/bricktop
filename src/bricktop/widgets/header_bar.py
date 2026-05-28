"""Custom header — workspace identity + interactive refresh control.

The refresh control is btop-inspired: a `[-]` button, a static showing the
current interval, and a `[+]` button. Bounded 2s..60s. Posts a
``RefreshIntervalChanged`` message on every change; the App resets its
``set_interval`` timer in response.
"""

from __future__ import annotations

from dataclasses import dataclass

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Button, Static

PROD_COLOR = "bold red"
NONPROD_COLOR = "yellow"


class HeaderBar(Static):
    """Single-row header showing identity and refresh controls."""

    DEFAULT_CSS = ""

    workspace_host: reactive[str] = reactive("…")
    user_name: reactive[str] = reactive("…")
    is_prod: reactive[bool] = reactive(False)
    refresh_seconds: reactive[int] = reactive(10)
    paused: reactive[bool] = reactive(False)
    min_seconds: int = 2
    max_seconds: int = 60

    @dataclass
    class RefreshIntervalChanged(Message):
        seconds: int

    @dataclass
    class PauseToggled(Message):
        paused: bool

    def compose(self) -> ComposeResult:
        with Horizontal(id="header-row"):
            yield Static(self._left_text(), id="header-left", markup=True)
            yield Static("", id="header-spacer")
            yield Button("⏸", id="pause-btn", variant="default")
            yield Button("-", id="rate-minus", variant="default")
            yield Static("10s", id="rate-display")
            yield Button("+", id="rate-plus", variant="default")

    def _left_text(self) -> str:
        env_label = (
            f"[{PROD_COLOR}]PROD[/]"
            if self.is_prod
            else f"[{NONPROD_COLOR}]non-prod[/]"
        )
        return (
            f"[b]bricktop[/b] · ws: [b]{self.workspace_host}[/b]"
            f" · {self.user_name} · {env_label}"
        )

    def on_mount(self) -> None:
        self._refresh_left()
        self._refresh_rate()
        self._refresh_pause()

    def watch_workspace_host(self, _old: str, _new: str) -> None:
        self._refresh_left()

    def watch_user_name(self, _old: str, _new: str) -> None:
        self._refresh_left()

    def watch_is_prod(self, _old: bool, _new: bool) -> None:
        self._refresh_left()

    def watch_refresh_seconds(self, _old: int, _new: int) -> None:
        self._refresh_rate()

    def watch_paused(self, _old: bool, _new: bool) -> None:
        self._refresh_pause()

    def _refresh_left(self) -> None:
        if self.is_mounted:
            self.query_one("#header-left", Static).update(self._left_text())

    def _refresh_rate(self) -> None:
        if self.is_mounted:
            self.query_one("#rate-display", Static).update(f"{self.refresh_seconds}s")

    def _refresh_pause(self) -> None:
        if self.is_mounted:
            btn = self.query_one("#pause-btn", Button)
            btn.label = "▶" if self.paused else "⏸"

    # --- mutators ---

    def bump(self, delta: int) -> None:
        new = max(self.min_seconds, min(self.max_seconds, self.refresh_seconds + delta))
        if new != self.refresh_seconds:
            self.refresh_seconds = new
            self.post_message(self.RefreshIntervalChanged(new))

    def toggle_pause(self) -> None:
        self.paused = not self.paused
        self.post_message(self.PauseToggled(self.paused))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "rate-plus":
            self.bump(1)
        elif event.button.id == "rate-minus":
            self.bump(-1)
        elif event.button.id == "pause-btn":
            self.toggle_pause()
