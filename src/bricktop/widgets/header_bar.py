"""Top header bar: workspace identity, the scope and a refresh-rate control.

The refresh control mirrors the btop convention: a minus button, a static
display of the current interval, and a plus button. Bounded 2s..60s. Posts a
RefreshIntervalChanged message on every change; the app resets its
set_interval timer in response.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.content import Content
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import Button, Static

from bricktop.widgets.formatting import esc

PROD_COLOR = "bold red"
NONPROD_COLOR = "yellow"
DEMO_COLOR = "bold magenta"

PAUSE_LABEL = "||"
PLAY_LABEL = "|>"


def host_forms(host: str) -> tuple[str, str, str]:
    """Return host, then without its scheme, then only its first label."""
    bare = host.partition("://")[2] or host
    # The first label names the workspace; the rest is the cloud's domain.
    return host, bare, bare.split(".", 1)[0] or bare


class FitStatic(Static):
    """A one-line Static that shows the first of its texts that fits its width."""

    def __init__(self, *texts: str, **kwargs: Any) -> None:
        super().__init__(texts[-1], **kwargs)
        self._texts = texts

    def set_texts(self, *texts: str) -> None:
        self._texts = texts
        self._fit()

    def on_resize(self) -> None:
        self._fit()

    def _fit(self) -> None:
        width = self.content_size.width
        fits = (t for t in self._texts if Content.from_markup(t).cell_length <= width)
        # The width comes from the stylesheet, not from the text.
        self.update(next(fits, self._texts[-1]), layout=False)


class HeaderBar(Static):
    workspace_host: reactive[str] = reactive("...")
    user_name: reactive[str] = reactive("...")
    is_prod: reactive[bool] = reactive(False)
    is_demo: reactive[bool] = reactive(False)
    scope: reactive[str] = reactive("mine")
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

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)

    def compose(self) -> ComposeResult:
        with Horizontal(id="header-row"):
            # The spacer of the row as well: it takes the free width and is
            # cut off there, so the scope and the controls stay in view.
            yield FitStatic(*self._left_texts(), id="header-left", markup=True)
            yield Static(self._scope_text(), id="header-scope", markup=False)
            yield Button(PAUSE_LABEL, id="pause-btn", variant="default")
            yield Button("-", id="rate-minus", variant="default")
            yield Static("10s", id="rate-display")
            yield Button("+", id="rate-plus", variant="default")

    def _left_texts(self) -> tuple[str, ...]:
        """The left text, then the same with ever shorter hosts.

        The host gives way first, so the user and the badge stay in view.
        """
        return tuple(self._left_text(h) for h in host_forms(self.workspace_host))

    def _left_text(self, host: str) -> str:
        if self.is_demo:
            env = f"[{DEMO_COLOR}]DEMO[/]"
        elif self.is_prod:
            env = f"[{PROD_COLOR}]PROD[/]"
        else:
            env = f"[{NONPROD_COLOR}]non-prod[/]"
        return (
            f"[b]bricktop[/b]  ws: [b]{esc(host)}[/b]"
            f"  {esc(self.user_name)}  {env}"
        )

    def _scope_text(self) -> str:
        return f"scope: {self.scope}"

    def on_mount(self) -> None:
        self._refresh_left()
        self._refresh_scope()
        self._refresh_rate()
        self._refresh_pause()

    def watch_workspace_host(self, _old: str, _new: str) -> None:
        self._refresh_left()

    def watch_user_name(self, _old: str, _new: str) -> None:
        self._refresh_left()

    def watch_is_prod(self, _old: bool, _new: bool) -> None:
        self._refresh_left()

    def watch_is_demo(self, _old: bool, _new: bool) -> None:
        self._refresh_left()

    def watch_scope(self, _old: str, _new: str) -> None:
        self._refresh_scope()

    def watch_refresh_seconds(self, _old: int, _new: int) -> None:
        self._refresh_rate()

    def watch_paused(self, _old: bool, _new: bool) -> None:
        self._refresh_pause()

    def _refresh_left(self) -> None:
        if self.is_mounted:
            self.query_one("#header-left", FitStatic).set_texts(*self._left_texts())

    def _refresh_scope(self) -> None:
        if self.is_mounted:
            self.query_one("#header-scope", Static).update(self._scope_text())

    def _refresh_rate(self) -> None:
        if self.is_mounted:
            self.query_one("#rate-display", Static).update(f"{self.refresh_seconds}s")

    def _refresh_pause(self) -> None:
        if self.is_mounted:
            btn = self.query_one("#pause-btn", Button)
            btn.label = PLAY_LABEL if self.paused else PAUSE_LABEL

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
