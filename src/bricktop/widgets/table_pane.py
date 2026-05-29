"""Generic table-with-detail pane used by the Clusters and Jobs tabs.

Diff-update protocol: each row has a stable string key (the row's id). On
every refresh, rows that disappeared are removed from the table, surviving
rows have their cells updated in place, and new rows are appended. Stable
keys mean the user's cursor selection is preserved across refresh ticks
even as the table churns.
"""

from __future__ import annotations

from typing import Any, Generic, TypeVar

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import DataTable, Static

R = TypeVar("R")


class TablePane(Horizontal, Generic[R]):
    """Two-column horizontal layout: DataTable on the left, detail rail on the right.

    Subclasses must set ``COLUMNS``, ``css_class``, ``table_id``, ``detail_id``,
    and ``empty_label``; and override ``row_key``, ``cells``, and ``render_detail``.
    """

    COLUMNS: tuple[str, ...] = ()
    css_class: str = ""
    table_id: str = ""
    detail_id: str = ""
    detail_content_id: str = ""
    empty_label: str = "No selection"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if self.css_class:
            self.add_class(self.css_class)
        self._rows: dict[str, R] = {}

    def compose(self) -> ComposeResult:
        with Vertical(id=f"{self.table_id}-wrap"):
            table = DataTable(id=self.table_id, zebra_stripes=True, cursor_type="row")
            for label in self.COLUMNS:
                table.add_column(label, key=label)
            yield table
        with VerticalScroll(id=self.detail_id):
            yield Static(self.empty_label, id=self.detail_content_id, markup=True)

    def on_mount(self) -> None:
        self._render_selected_into_rail(None)

    # ---- subclass hooks ----

    def row_key(self, row: R) -> str:
        raise NotImplementedError

    def cells(self, row: R) -> tuple:
        raise NotImplementedError

    def render_detail(self, row: R | None) -> str:
        raise NotImplementedError

    # ---- diff-update entry point ----

    def update_rows(self, rows: list[R]) -> None:
        table = self.query_one(f"#{self.table_id}", DataTable)
        new = {self.row_key(r): r for r in rows}
        old_keys = set(self._rows)
        new_keys = set(new)

        for gone in old_keys - new_keys:
            self._rows.pop(gone, None)
            try:
                table.remove_row(gone)
            except Exception:  # noqa: BLE001
                pass

        for key, row in new.items():
            cells = self.cells(row)
            if key in old_keys:
                for col_idx, value in enumerate(cells):
                    table.update_cell(key, self.COLUMNS[col_idx], value)
            else:
                table.add_row(*cells, key=key)
            self._rows[key] = row

        self._refresh_selected_detail()

    # ---- detail rail ----

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        key = event.row_key.value if event.row_key else None
        self._render_selected_into_rail(self._rows.get(key) if key else None)

    def _refresh_selected_detail(self) -> None:
        table = self.query_one(f"#{self.table_id}", DataTable)
        try:
            key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        except Exception:  # noqa: BLE001
            key = None
        self._render_selected_into_rail(self._rows.get(key) if key else None)

    def _render_selected_into_rail(self, row: R | None) -> None:
        try:
            target = self.query_one(f"#{self.detail_content_id}", Static)
        except Exception:  # noqa: BLE001
            return
        if row is None:
            target.update(f"[dim]{self.empty_label}[/dim]")
            return
        target.update(self.render_detail(row))
