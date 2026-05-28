"""Help overlay — keybindings cheat sheet."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Static

HELP_BODY = """[b]bricktop[/b]  ·  keyboard

  [b]?[/b]           Toggle this help
  [b]/[/b]           Filter current view
  [b]:[/b]           Command palette
  [b]Enter[/b]       Drill into selected row
  [b]Esc[/b]         Back / close modal
  [b][[/b] [b]][/b]         Cycle drill-down tabs
  [b]Tab[/b]         Next tab
  [b]1..4[/b]        Jump to Dashboard / Clusters / Jobs / Activity
  [b]s[/b]           Cycle sort
  [b]a[/b]           Toggle terminated/succeeded
  [b]f[/b]           Freeze refresh
  [b]+ / -[/b]       Adjust refresh interval (2–60s)
  [b]r[/b]           Force refresh now
  [b]t[/b]           Cycle theme
  [b]q[/b]           Quit

[dim]Press Esc to close.[/dim]
"""


class HelpScreen(ModalScreen[None]):
    BINDINGS = [("escape,question_mark,q", "dismiss", "Close")]

    def compose(self) -> ComposeResult:
        with Vertical(id="help-card"):
            yield Static(HELP_BODY, id="help-body", markup=True)

    def action_dismiss(self) -> None:
        self.dismiss(None)
