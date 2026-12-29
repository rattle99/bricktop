"""Generic table pane, detail panel optional, used by the Compute, Runs and Now tabs.

The pane keeps the latest rows, each under a stable string key (the row's
id), and shows them through one view: an optional filter, then the order
given by ``sort_key``. The view is applied when new rows arrive and when the
filter changes. While the visible keys and their order stay the same, cells
are updated in place and a column grows with a value that no longer fits;
otherwise the table rows are rebuilt in the new order.

The DataTable cursor is a row index, so after a rebuild the pane puts it back
on the key it was on. When that row is no longer shown the cursor keeps its
index, clamped to the table. A rebuild also keeps the scroll offset. The
cursor only follows a key once the user has moved it, with the keys or the
mouse: until then it stays on the first row, whichever row that becomes.

A rebuild puts in new columns as well, so each is as wide as its label and
the rows now shown need. A table of ``ROOMY_TABLE_WIDTH`` columns or more is
roomy: ``roomy`` tells ``cells`` so, and the rows are rebuilt when a resize
takes the table across that width.

A table with no rows to show is cut down to its header, and one dim line
under it says why and which key helps; ``empty_text`` has the wording.

Under the table sits a hidden one-line input. Text typed there filters the
rows at once: a row stays when the text is a case-insensitive substring of
its ``search_text``. Enter keeps the filter, Esc clears it.

The detail panel is beside the table on a wide screen, below it on a narrow
one and hidden on a short one. bricktop.tcss places it. A pane with an empty
``detail_id`` has no panel: the tables of the Now tab are such panes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from rich.cells import cell_len
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.coordinate import Coordinate
from textual.message import Message
from textual.widgets import DataTable, Input, Static

R = TypeVar("R")

FILTER_PLACEHOLDER = "Filter: type text, Enter to keep, Esc to clear"

# The width of the table, not of the screen, from which cells may show more.
ROOMY_TABLE_WIDTH = 120


def empty_text(
    rows_label: str,
    scope: str | None,
    needle: str | None = None,
    *,
    loading: str | None = None,
    none: str | None = None,
) -> str:
    """Return the line a table shows in place of its rows, key to press included.

    rows_label names the rows, as in "clusters". scope is the scope the rows
    were chosen by, None while the first result is still to come. needle is
    the filter text, given when it is the filter that hides every row.
    loading, when given, is the whole line before the first result, and none
    the start of the line for a scope with no rows, in place of "No clusters".
    """
    if scope is None:
        return loading or f"Loading {rows_label}..."
    if needle is not None:
        return f'Nothing matches "{needle}". Press Esc to clear the filter.'
    widen = "" if scope == "everyone" else " Press m to widen the scope."
    return f"{none or f'No {rows_label}'} in scope {scope}.{widen}"


def plain_text(cells: Iterable[object]) -> str:
    """Return the cells of a row as one line of plain text, as the filter reads it."""
    return " ".join(v.plain if isinstance(v, Text) else str(v) for v in cells)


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


class PaneTable(DataTable):
    """A DataTable that tells the pane around it how wide it has become."""

    # The footer names a key by the binding nearest the focus, which for Enter
    # on a table is the table's own, a hidden one. Shown under the label of
    # the app's binding for Enter, it keeps that label in the footer. The
    # table still only posts RowSelected: what follows is up to the app.
    BINDINGS = [Binding("enter", "select_cursor", "Detail")]

    @dataclass
    class Resized(Message):
        """The table is width columns wide now; its Resize event does not bubble."""

        width: int

    def on_resize(self, event: events.Resize) -> None:
        self.post_message(self.Resized(event.size.width))

    def action_scroll_end(self) -> None:
        # With a row cursor, End scrolls to the right edge even where the
        # stylesheet hides the overflow, and no scrollbar would show it.
        if self.allow_horizontal_scroll:
            super().action_scroll_end()


class TablePane(Horizontal, Generic[R]):
    """A DataTable with an optional detail panel for the row under the cursor.

    The panel is to the right of the table on a wide screen, below it on a
    narrow one and hidden on a short one.

    Subclasses must set ``COLUMNS``, ``css_class`` and ``table_id``, and
    override ``row_key`` and ``cells``. One with a detail panel also sets
    ``detail_id`` and ``detail_content_id`` and overrides ``render_detail``;
    it may set ``empty_label``, shown there while no row is selected. One
    that leaves ``detail_id`` empty has no panel and needs none of these.
    They may set ``rows_label`` to name the rows in the line shown when
    there are none, or ``loading_text`` and ``none_text`` to word that line
    otherwise. They may override ``sort_key`` to order the rows,
    ``search_text`` to let the filter find more than the cells show, and
    ``above_table`` to put widgets over the table. ``cells`` may show more
    while ``roomy`` is true, and ``columns`` may name more columns then; the
    cells of a row are always as many as ``columns`` names.
    """

    # Also in force while the filter input has the focus: the pane is its ancestor.
    BINDINGS = [Binding("escape", "clear_filter", "Clear filter", show=False)]

    COLUMNS: tuple[str, ...] = ()
    css_class: str = ""
    table_id: str = ""
    detail_id: str = ""
    detail_content_id: str = ""
    empty_label: str = "No selection"
    # What the rows are, in the line shown when there are none.
    rows_label: str = "rows"
    # To word that line otherwise: see loading and none of empty_text.
    loading_text: str | None = None
    none_text: str | None = None

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if self.css_class:
            self.add_class(self.css_class)
        self._rows: dict[str, R] = {}
        self._filter: Callable[[R], bool] | None = None
        # The scope the rows were chosen by; None until the first rows arrive.
        self._scope: str | None = None
        self._cursor_moved = False
        # Whether the table is ROOMY_TABLE_WIDTH wide; not before it has a size.
        self.roomy = False

    def compose(self) -> ComposeResult:
        with Vertical(id=f"{self.table_id}-wrap"):
            yield from self.above_table()
            table = PaneTable(id=self.table_id, zebra_stripes=True, cursor_type="row")
            for label in self.columns():
                table.add_column(label, key=label)
            yield table
            # Typed text ends up in it, so it is no markup.
            yield Static(classes="empty-state", markup=False)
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
        if self.detail_id:
            with VerticalScroll(id=self.detail_id):
                yield Static(self.empty_label, id=self.detail_content_id, markup=True)

    def on_mount(self) -> None:
        table = self.query_one(f"#{self.table_id}", DataTable)
        self.watch(table, "cursor_coordinate", self._cursor_changed, init=False)
        self._refresh_empty_line(table)
        self._render_selected_into_rail(None)

    # ---- subclass hooks ----

    def columns(self) -> tuple[str, ...]:
        """Return the labels of the columns shown now: COLUMNS by default."""
        return self.COLUMNS

    def row_key(self, row: R) -> str:
        raise NotImplementedError

    def cells(self, row: R) -> tuple:
        raise NotImplementedError

    def render_detail(self, row: R) -> str:
        raise NotImplementedError

    def sort_key(self, row: R) -> Any:
        """Return the key rows are ordered by; equal keys keep arrival order."""
        return 0

    def search_text(self, row: R) -> str:
        """Return the text the filter looks in: the plain text of the cells."""
        return plain_text(self.cells(row))

    def above_table(self) -> ComposeResult:
        """Return the widgets shown above the table; none by default."""
        return ()

    # ---- rows, filter and selection ----

    def update_rows(self, rows: list[R], scope: str | None = "everyone") -> None:
        """Store the latest rows and show them.

        scope is the scope the rows were chosen by, named in the line shown
        when there are none. Rows chosen by no scope are everyone's. None
        means the first result is still to come.
        """
        self._rows = {self.row_key(r): r for r in rows}
        self._scope = scope
        self._apply_view()

    def set_filter(self, predicate: Callable[[R], bool] | None) -> None:
        """Show only the rows predicate accepts; None shows every row."""
        self._filter = predicate
        self._apply_view()

    def redraw(self) -> None:
        """Show the rows in store again, for cells that now read differently."""
        self._apply_view()

    def selected_row(self) -> R | None:
        """Return the row under the cursor, or None when the table is empty."""
        key = _cursor_key(self.query_one(f"#{self.table_id}", DataTable))
        return self._rows.get(key) if key is not None else None

    def move_cursor_to(self, key: str) -> None:
        """Put the cursor on the row of key, as the user would; not if it is hidden."""
        table = self.query_one(f"#{self.table_id}", DataTable)
        if key in table.rows:
            table.move_cursor(row=table.get_row_index(key), animate=False)
            # Also when the cursor was on that row already: it follows it now.
            self._cursor_moved = True

    def focus_table(self) -> None:
        """Give the table the focus, unless the focus is in the pane already.

        At once, not after the pending messages as focus() does: a key typed
        right after may move the focus on, into the filter for one, and must
        not lose it again to a focus that arrives late.
        """
        focused = self.screen.focused
        if focused is None or self not in focused.ancestors:
            self.screen.set_focus(self.query_one(f"#{self.table_id}", DataTable))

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

    def on_pane_table_resized(self, event: PaneTable.Resized) -> None:
        event.stop()
        roomy = event.width >= ROOMY_TABLE_WIDTH
        if roomy != self.roomy:
            self.roomy = roomy
            # The cells change width, so the columns are to be measured again.
            self._apply_view(rebuild=True)

    def _apply_view(self, rebuild: bool = False) -> None:
        """Show the rows in store; rebuild also when keys and order are the same."""
        table = self.query_one(f"#{self.table_id}", DataTable)
        cursor_key = _cursor_key(table)
        keep = self._filter
        shown = [(k, r) for k, r in self._rows.items() if keep is None or keep(r)]
        shown.sort(key=lambda item: self.sort_key(item[1]))
        view = dict(shown)
        if not rebuild and list(view) == [row.key.value for row in table.ordered_rows]:
            self._update_cells(table, view)
        else:
            self._rebuild(table, view, cursor_key)
        self._refresh_empty_line(table)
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
        moved = self._cursor_moved
        # A column only grows with its rows, so the columns go as well: new
        # ones are measured from the rows that are shown now.
        table.clear(columns=True)
        for label in self.columns():
            table.add_column(label, key=label)
        columns = table.ordered_columns
        for key, row in view.items():
            cells = self.cells(row)
            # The table measures new rows only once it is idle. Painted before
            # that, as after a resize, it cuts every cell to the width of its
            # label and goes on showing what it painted. So no column is left
            # narrower than its cells, not even until then.
            for column, value in zip(columns, cells):
                column.content_width = max(column.content_width, _cell_width(value))
            table.add_row(*cells, key=key)
        # A cursor the user has not moved is on the first row, and stays there.
        if moved and cursor_key in view:
            index = table.get_row_index(cursor_key)
        table.move_cursor(row=index, animate=False, scroll=False)
        # The moves above were the pane's own.
        self._cursor_moved = moved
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

    def _cursor_changed(self, old: Coordinate, new: Coordinate) -> None:
        # The table sets the coordinate again, unchanged, for every added row.
        if old != new:
            self._cursor_moved = True

    def _refresh_empty_line(self, table: DataTable) -> None:
        """Show the line on why the table has no rows, or hide it when it has."""
        empty = not table.row_count
        line = self.query_one(".empty-state", Static)
        if empty:
            # With rows in store it is the filter that leaves none to show.
            needle = self.query_one(Input).value if self._rows else None
            line.update(
                empty_text(
                    self.rows_label,
                    self._scope,
                    needle,
                    loading=self.loading_text,
                    none=self.none_text,
                )
            )
        line.display = empty
        # The stylesheet cuts an empty table down to its header, so that the
        # line comes where the first row would be.
        table.set_class(empty, "empty")

    # ---- detail rail ----

    def on_data_table_row_highlighted(self) -> None:
        # A rebuild passes the cursor through other rows on its way, so the
        # row named by the event can be stale; the cursor itself is not.
        self._refresh_selected_detail()

    def _refresh_selected_detail(self) -> None:
        self._render_selected_into_rail(self.selected_row())

    def _render_selected_into_rail(self, row: R | None) -> None:
        if not self.detail_id:
            return
        try:
            target = self.query_one(f"#{self.detail_content_id}", Static)
        except Exception:  # noqa: BLE001
            return
        if row is None:
            target.update(f"[dim]{self.empty_label}[/dim]")
            return
        target.update(self.render_detail(row))
