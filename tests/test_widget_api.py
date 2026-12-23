"""Guard against accidentally shadowing Textual lifecycle methods.

Earlier we shipped a `TablePane._render(self, row)` that overrode Textual's
`Widget._render(self)` (no args) and crashed the renderer. This test asserts
that none of the methods defined directly on our widget subclasses collide
with names already provided by their Textual base classes. Subclass extension
points (`compose`, `on_mount`, `watch_*`, `on_*`, `action_*`, `compute_*`,
`validate_*`, and the documented hooks `row_key`, `cells`, `render_detail`,
`update_rows`) are allowed.
"""

from __future__ import annotations

from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import DataTable, Static

from bricktop.app import BricktopApp
from bricktop.screens.config import ConfigScreen
from bricktop.screens.help import HelpScreen
from bricktop.screens.run_detail import RunDetailScreen
from bricktop.widgets.activity_pane import ActivityPane
from bricktop.widgets.clusters_pane import ClustersPane
from bricktop.widgets.header_bar import FitStatic, HeaderBar
from bricktop.widgets.now_pane import AttentionPane, NowPane, NowTable, RunningPane
from bricktop.widgets.runs_pane import RunsPane
from bricktop.widgets.stat_cards import StatCard, StatCardRow
from bricktop.widgets.table_pane import PaneTable, TablePane

ALLOWED_PREFIXES = ("compose", "on_", "watch_", "action_", "compute_", "validate_")

# Documented subclass hooks on TablePane that downstream panes implement.
TABLE_PANE_HOOKS = {"row_key", "cells", "render_detail", "update_rows"}


def _our_methods(cls: type) -> set[str]:
    """Names defined directly on `cls` (not inherited)."""
    return {
        name
        for name, attr in vars(cls).items()
        if callable(attr) and not name.startswith("__")
    }


def _base_reserved_names() -> set[str]:
    bases = (
        Widget,
        Horizontal,
        Vertical,
        VerticalScroll,
        Grid,
        Static,
        DataTable,
        ModalScreen,
    )
    out: set[str] = set()
    for b in bases:
        out |= set(dir(b))
    return out


BASE_NAMES = _base_reserved_names()


def _check(cls: type, allowed_extras: set[str] = frozenset()) -> list[str]:
    bad: list[str] = []
    for name in _our_methods(cls):
        if name.startswith(ALLOWED_PREFIXES):
            continue
        if name in allowed_extras:
            continue
        if name in BASE_NAMES:
            bad.append(name)
    return bad


def test_table_pane_does_not_shadow_textual_widget_methods():
    assert _check(TablePane, TABLE_PANE_HOOKS) == []
    assert _check(PaneTable) == []


def test_clusters_pane_does_not_shadow_textual_widget_methods():
    assert _check(ClustersPane, TABLE_PANE_HOOKS) == []


def test_runs_pane_does_not_shadow_textual_widget_methods():
    assert _check(RunsPane, TABLE_PANE_HOOKS) == []


def test_now_panes_do_not_shadow_textual_widget_methods():
    assert _check(NowPane) == []
    for table in (NowTable, AttentionPane, RunningPane):
        assert _check(table, TABLE_PANE_HOOKS) == [], table


def test_activity_pane_does_not_shadow_textual_widget_methods():
    assert _check(ActivityPane, {"merge"}) == []


def test_stat_cards_do_not_shadow_textual_widget_methods():
    assert _check(StatCard, {"push"}) == []
    assert _check(StatCardRow, {"push_clusters", "push_runs"}) == []


def test_header_bar_does_not_shadow_textual_widget_methods():
    extras = {"bump", "toggle_pause"}
    assert _check(HeaderBar, extras) == []
    assert _check(FitStatic) == []


def test_screens_do_not_shadow_textual_methods():
    assert _check(ConfigScreen) == []
    assert _check(HelpScreen) == []
    assert _check(RunDetailScreen) == []


def test_app_does_not_shadow_textual_app_methods():
    from textual.app import App

    app_base = set(dir(App))
    ours = _our_methods(BricktopApp)
    bad = [
        name
        for name in ours
        if name in app_base and not name.startswith(ALLOWED_PREFIXES)
    ]
    assert bad == [], f"BricktopApp shadows App methods: {bad}"
