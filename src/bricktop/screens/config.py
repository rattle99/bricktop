"""Setup modal for the workspace URL and an optional Personal Access Token.

prompt_for_config shows it on its own, before or without the main app.
"""

from __future__ import annotations

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static


class ConfigScreen(ModalScreen[dict | None]):
    """Returns {'host': str, 'token': str} on save, None on cancel.

    The token may be empty: the session then signs in without one.
    """

    DEFAULT_CSS = ""
    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(
        self,
        initial_host: str = "",
        initial_token: str = "",
        title: str = "Configure Databricks workspace",
    ) -> None:
        super().__init__()
        self._initial_host = initial_host
        self._initial_token = initial_token
        self._title = title

    def compose(self) -> ComposeResult:
        with Vertical(id="config-card"):
            yield Static(f"[b]{self._title}[/b]", id="config-title", markup=True)
            yield Static(
                "[dim]Workspace URL, e.g. https://dbc-xxxxxxxx.cloud.databricks.com[/dim]",
                markup=True,
            )
            yield Label("Workspace URL")
            yield Input(
                value=self._initial_host,
                placeholder="https://dbc-xxxxxxxx.cloud.databricks.com",
                id="host-input",
            )
            yield Static("", id="config-message", markup=False)
            yield Label("Personal Access Token (optional)")
            yield Input(
                value=self._initial_token,
                placeholder="dapi...",
                password=True,
                id="token-input",
            )
            yield Static(
                "[dim]Empty: sign in with the Databricks CLI "
                "(databricks auth login).[/dim]",
                markup=True,
            )
            with Horizontal(id="config-buttons"):
                yield Button("Save", variant="primary", id="save-btn")
                yield Button("Cancel", variant="default", id="cancel-btn")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "save-btn":
            self._save()
        elif event.button.id == "cancel-btn":
            self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "token-input":
            self._save()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _save(self) -> None:
        host_input = self.query_one("#host-input", Input)
        host = host_input.value.strip()
        token = self.query_one("#token-input", Input).value.strip()
        if not host:
            self.query_one("#config-message", Static).update("Enter the workspace URL.")
            host_input.focus()
            return
        self.dismiss({"host": host, "token": token})


class _PromptApp(App[dict | None]):
    """One-shot app whose only job is the ConfigScreen; exits with its answer."""

    # Textual finds it next to this file, and the stylesheet is one level up.
    CSS_PATH = "../bricktop.tcss"

    def __init__(self, initial_host: str = "", initial_token: str = "") -> None:
        super().__init__()
        self._initial_host = initial_host
        self._initial_token = initial_token

    def on_mount(self) -> None:
        self.push_screen(
            ConfigScreen(
                initial_host=self._initial_host, initial_token=self._initial_token
            ),
            self.exit,
        )


def prompt_for_config(initial_host: str = "", initial_token: str = "") -> dict | None:
    """Run the setup dialog on its own; None when it was cancelled."""
    return _PromptApp(initial_host, initial_token).run()
