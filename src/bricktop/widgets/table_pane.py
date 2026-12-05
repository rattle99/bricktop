"""Generic table-with-detail pane used by the Clusters and Runs tabs.

The pane keeps the latest rows, each under a stable string key (the row's
id), and shows them through one view: an optional filter, then the order
given by ``sort_key``. The view is applied when new rows arrive and when the
filter changes. While the visible keys and their order stay the same, cells
are updated in place and a column grows with a value that no longer fits;
otherwise the table rows are rebuilt in the new order.

The DataTable cursor is a row index, so after a rebuild the pane puts it back
on the key it was on. When that row is no longer shown the cursor keeps its
index, clamped to the table. A rebuild also keeps the scroll offset.

Under the table sits a hidden one-line input. Text typed there filters the
rows at once: a row stays when the text is a case-insensitive substring of
its ``search_text``. Enter keeps the filter, Esc clears it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Generic, TypeVar

from rich.cells import cell_len
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import DataTable, Input, Static

R = TypeVar("R")

FILTER_PLACEHOLDER = "Filter: type text, Enter to keep, Esc to clear"


def _cell_width(value: object) -> int:
    return value.cell_len if isinstance(value, Text) else cell_len(str(value))


def _cursor_key(table: DataTable) -> str | None:
    if not table.is_valid_coordinate(table.cursor_coordinate):
        return None
    return table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value


def _cursor_in_view(table: DataTable) -> bool:
    """Whether the viewport shows the cursor row; every row is one line tall.

    A table in a hidden tab has no viewport, so the answer is False there.
    """
    header = table.header_height if table.show_header else 0
    top = table.scroll_offset.y
    bottom = top + table.scrollable_content_region.height - header
    return top <= table.cursor_row < bottom


class TablePane(Horizontal, Generic[R]):
    """Two-column horizontal layout: DataTable on the left, detail rail on the right.

    Subclasses must set ``COLUMNS``, ``css_class``, ``table_id``, ``detail_id``,
    and ``empty_label``; and override ``row_key``, ``cells``, and ``render_detail``.
    They may override ``sort_key`` to order the rows, ``search_text`` to let
    the filter find more than the cells show, and ``above_table`` to put
    widgets over the table.
    """

    # Also in force while the filter input has the focus: the pane is its ancestor.
    BINDINGS = [Binding("escape", "clear_filter", "Clear filter", show=False)]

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
        self._filter: Callable[[R], bool] | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id=f"{self.table_id}-wrap"):
            yield from self.above_table()
            table = DataTable(id=self.table_id, zebra_stripes=True, cursor_type="row")
            for label in self.COLUMNS:
                table.add_column(label, key=label)
            yield table
            # Without select_on_focus, / again goes on editing the text
            # instead of replacing it with the next key typed.
            box = Input(
                placeholder=FILTER_PLACEHOLDER,
                id=f"{self.table_id}-filter",
                compact=True,
                select_on_focus=False,
            )
            box.display = False
            yield box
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

    def sort_key(self, row: R) -> Any:
        """Return the key rows are ordered by; equal keys keep arrival order."""
        return 0

    def search_text(self, row: R) -> str:
        """Return the text the filter looks in: the plain text of the cells."""
        return " ".join(
            v.plain if isinstance(v, Text) else str(v) for v in self.cells(row)
        )

    def above_table(self) -> ComposeResult:
        """Return the widgets shown above the table; none by default."""
        return ()

    # ---- rows, filter and selection ----

    def update_rows(self, rows: list[R]) -> None:
        """Store the latest rows and show them."""
        self._rows = {self.row_key(r): r for r in rows}
        self._apply_view()

    def set_filter(self, predicate: Callable[[R], bool] | None) -> None:
        """Show only the rows predicate accepts; None shows every row."""
        self._filter = predicate
        self._apply_view()

    def selected_row(self) -> R | None:
        """Return the row under the cursor, or None when the table is empty."""
        key = _cursor_key(self.query_one(f"#{self.table_id}", DataTable))
        return self._rows.get(key) if key is not None else None

    # ---- filter input ----

    def open_filter(self) -> None:
        """Show the filter input and move the focus into it."""
        box = self.query_one(Input)
        box.display = True
        box.focus()

    def action_clear_filter(self) -> None:
        """Empty and hide the filter input, show every row, focus the table."""
        box = self.query_one(Input)
        if not box.display:
            return
        # The filter is removed right here, so the Changed message would only
        # remove it a second time.
        with self.prevent(Input.Changed):
            box.value = ""
        box.display = False
        self.set_filter(None)
        self.query_one(f"#{self.table_id}", DataTable).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        event.stop()
        needle = event.value.casefold()
        if not needle:
            self.set_filter(None)
            return
        self.set_filter(lambda row: needle in self.search_text(row).casefold())

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.query_one(f"#{self.table_id}", DataTable).focus()

    # ---- view ----

    def _apply_view(self) -> None:
        table = self.query_one(f"#{self.table_id}", DataTable)
        cursor_key = _cursor_key(table)
        keep = self._filter
        shown = [(k, r) for k, r in self._rows.items() if keep is None or keep(r)]
        shown.sort(key=lambda item: self.sort_key(item[1]))
        view = dict(shown)
        if list(view) == [row.key.value for row in table.ordered_rows]:
            self._update_cells(table, view)
        else:
            self._rebuild(table, view, cursor_key)
        self._refresh_selected_detail()

    def _update_cells(self, table: DataTable, view: dict[str, R]) -> None:
        columns = table.ordered_columns
        for key, row in view.items():
            for column, value in zip(columns, self.cells(row)):
                # For a cell that asks for a width update and is narrower than
                # its column the table measures the whole column again, which
                # adds up to seconds over a few hundred rows. So only a value
                # that outgrew its column asks. The column width lags behind
                # rows the table has not measured yet; there the old value
                # decides.
                old_width = _cell_width(table.get_cell(key, column.key))
                widen = _cell_width(value) > max(column.content_width, old_width)
                table.update_cell(key, column.key, value, update_width=widen)

    def _rebuild(
        self, table: DataTable, view: dict[str, R], cursor_key: str | None
    ) -> None:
        index = table.cursor_row
        offset = table.scroll_offset
        cursor_was_in_view = _cursor_in_view(table)
        table.clear()
        for key, row in view.items():
            table.add_row(*self.cells(row), key=key)
        if cursor_key in view:
            index = table.get_row_index(cursor_key)
        table.move_cursor(row=index, animate=False, scroll=False)
        # clear() scrolled to the top. Back at the old offset, the table only
        # scrolls again if the cursor row ended up outside the viewport.
        table.scroll_to(offset.x, offset.y, animate=False, force=True)
        if not cursor_was_in_view:
            # The user had scrolled away from the cursor (or the tab is
            # hidden), and after the next refresh the table scrolls a moved
            # cursor back into view. Undo that.
            table.call_after_refresh(
                table.scroll_to, offset.x, offset.y, animate=False, force=True
            )

    # ---- detail rail ----

    def on_data_table_row_highlighted(self) -> None:
        # A rebuild passes the cursor through other rows on its way, so the
        # row named by the event can be stale; the cursor itself is not.
        self._refresh_selected_detail()

    def _refresh_selected_detail(self) -> None:
        self._render_selected_into_rail(self.selected_row())

    def _render_selected_into_rail(self, row: R | None) -> None:
        try:
            target = self.query_one(f"#{self.detail_content_id}", Static)
        except Exception:  # noqa: BLE001
            return
        if row is None:
            target.update(f"[dim]{self.empty_label}[/dim]")
            return
        target.update(self.render_detail(row))
