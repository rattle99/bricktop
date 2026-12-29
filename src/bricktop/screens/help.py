"""Help overlay: keybindings cheat sheet."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Static

HELP_BODY = """[b]bricktop[/b]  keyboard

  [b]?[/b]           Toggle this help
  [b]f[/b]           Freeze / unfreeze polling
  [b]+ / -[/b]       Adjust refresh interval (2 to 60s)
  [b]r[/b]           Force refresh now / retry a failed setup
  [b]Enter[/b]       Show the detail of a run, or a Now tab
              cluster or warehouse on the Compute tab
  [b]o[/b]           Open selected cluster, warehouse or run
  [b]y[/b]           Copy link to cluster, warehouse or run
  [b]w[/b]           Watch the selected run until it ends
  [b]/[/b]           Filter Compute or Runs rows; Esc clears
  [b]m[/b]           Cycle scope: mine / tagged / everyone
  [b]t[/b]           Cycle theme
  [b]1..4[/b]        Jump to Now / Compute / Runs / Activity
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
