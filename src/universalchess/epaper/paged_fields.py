# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""A list of name/value fields split into pages that fit the panel.

Laid out as plain text, a readout of fields has two faults on a 128px panel: a
name and its value are drawn alike, so the eye cannot tell which is which, and a
page break can fall between them, leaving a name at the foot of one page and its
value at the top of the next. This view draws each field as a small name line
above a larger value line, separates fields by a fixed gap, and measures page
breaks in pixels so a field that fits on a page is moved there whole.

A field taller than a whole page (a long fault explanation) is the exception:
it is split by line, with its name kept on the same page as the first line of
its value, so nothing is dropped. A field with an empty name is a statement
rather than a reading and is drawn as its value alone.

Paging, the cursor and the "Page N of X" footer behave exactly as in
:class:`~universalchess.epaper.paged_text.PagedTextWidget`, from which the footer
drawing and the cursor arithmetic are shared.
"""

from collections.abc import Callable, Sequence
from enum import Enum

from PIL import Image

from .framework.widget import Widget
from .paged_text import (
    PAGE_FOOTER_HEIGHT,
    NavigationHint,
    draw_page_footer,
    ignore_updates,
    page_label,
    step_page_index,
)
from .text import Justify, TextWidget

Field = tuple[str, str]


class FieldPart(Enum):
    """Which half of a field a laid-out line belongs to, which sets its font."""

    NAME = "name"
    VALUE = "value"


_Line = tuple[FieldPart, str]
_PlacedLine = tuple[int, FieldPart, str]


class PagedFieldsWidget(Widget):
    """Panel showing one page of name/value fields at a time."""

    FOOTER_HEIGHT = PAGE_FOOTER_HEIGHT

    # Vertical space (px) between one field's last line and the next field's
    # name. Enough to read as a group boundary without costing a line per field.
    FIELD_GAP = 5

    DEFAULT_NAME_FONT_SIZE = 10
    DEFAULT_VALUE_FONT_SIZE = 12

    def __init__(  # noqa: PLR0913 - a widget's geometry (4) plus its refresh callback is the framework's own constructor shape; the rest are keyword-only options
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        update_callback: Callable[..., object],
        *,
        fields: Sequence[Field] = (),
        name_font_size: int = DEFAULT_NAME_FONT_SIZE,
        value_font_size: int = DEFAULT_VALUE_FONT_SIZE,
        hint: NavigationHint = NavigationHint.NONE,
        footer_on_single_page: bool = True,
    ) -> None:
        """Initialize the field list.

        Args:
            x: X position on the display.
            y: Y position on the display.
            width: Panel width in pixels.
            height: Panel height in pixels, footer included.
            update_callback: Callback to trigger display updates. Must not be None.
            fields: Initial (name, value) pairs; empty is no pages rather than one.
            name_font_size: Name font size in points. Smaller than the value's,
                which is what distinguishes the two.
            value_font_size: Value font size in points.
            hint: Which button the footer names as the one that pages.
            footer_on_single_page: Whether to draw the footer when every field
                fits on one page. Once there is more than one page the footer is
                drawn regardless, since it is the reader's only sign the list
                continues.

        """
        super().__init__(x, y, width, height, update_callback)
        self._hint = hint
        self._footer_on_single_page = footer_on_single_page
        # Retexted for every line during render, so they must not request a
        # refresh of their own; page changes invalidate this widget instead.
        self._line_widgets = {
            part: TextWidget(
                0,
                0,
                width,
                size + 2,
                ignore_updates,
                font_size=size,
                justify=Justify.LEFT,
                transparent=True,
                bold=part is FieldPart.VALUE,
            )
            for part, size in ((FieldPart.NAME, name_font_size), (FieldPart.VALUE, value_font_size))
        }
        self._fields: tuple[Field, ...] = ()
        self._pages: list[list[_PlacedLine]] = []
        self._page = 0
        self.set_fields(fields)

    # ------------------------------------------------------------------
    # Measurement and layout
    # ------------------------------------------------------------------

    def line_height(self, part: FieldPart) -> int:
        """Height (px) of one line of ``part``: TextWidget's own ``font_size + 2``."""
        return self._line_widgets[part].height

    @property
    def body_height(self) -> int:
        """Height (px) available to fields: the panel minus the footer band."""
        return self.height - self.FOOTER_HEIGHT

    @property
    def fields(self) -> tuple[Field, ...]:
        """The (name, value) pairs held, in display order."""
        return self._fields

    def set_fields(self, fields: Sequence[Field]) -> None:
        """Show ``fields`` from the first page, re-paginating if they changed."""
        fields = tuple(fields)
        if fields == self._fields:
            return
        self._fields = fields
        self._pages = self._paginate(fields)
        self._page = 0
        self.invalidate_and_update()

    def _field_lines(self, field: Field) -> list[_Line]:
        """Wrap a field into its NAME lines (none for an empty name) then its VALUE lines.

        Words wider than the panel are broken: versions and package names have
        no spaces, and unbroken they run off the right edge.
        """
        name, value = field
        return [
            (part, line)
            for part, text in ((FieldPart.NAME, name), (FieldPart.VALUE, value))
            for line in self._line_widgets[part].wrap_lines(text, break_long_words=True)
        ]

    def _lines_height(self, lines: Sequence[_Line]) -> int:
        return sum(self.line_height(part) for part, _text in lines)

    def _units(self, field: Field) -> list[list[_Line]]:
        """Split a field into the runs of lines that must share a page.

        A field that fits on a page is one run. A taller one is its name with
        the first value line, then one run per remaining line, so it can continue
        across pages without a name being stranded from its value.
        """
        lines = self._field_lines(field)
        if self._lines_height(lines) <= self.body_height:
            return [lines]
        head = sum(1 for part, _text in lines if part is FieldPart.NAME) + 1
        return [lines[:head], *([line] for line in lines[head:])]

    def _paginate(self, fields: Sequence[Field]) -> list[list[_PlacedLine]]:
        """Place every field's lines on pages, each page at most :attr:`body_height` tall."""
        pages: list[list[_PlacedLine]] = []
        page: list[_PlacedLine] = []
        y = 0
        for field in fields:
            for unit_index, unit in enumerate(self._units(field)):
                gap = self.FIELD_GAP if page and unit_index == 0 else 0
                # A run that cannot fit even on an empty page is placed anyway,
                # overflowing, so that it is shown clipped rather than lost.
                if page and y + gap + self._lines_height(unit) > self.body_height:
                    pages.append(page)
                    page, y, gap = [], 0, 0
                y += gap
                for part, text in unit:
                    page.append((y, part, text))
                    y += self.line_height(part)
        if page:
            pages.append(page)
        return pages

    # ------------------------------------------------------------------
    # Cursor
    # ------------------------------------------------------------------

    @property
    def page_count(self) -> int:
        """Number of pages the fields span (0 when there are none)."""
        return len(self._pages)

    @property
    def current_page(self) -> int:
        """1-based index of the page showing (0 when there are no fields)."""
        return self._page + 1 if self._pages else 0

    @property
    def page_layout(self) -> list[_PlacedLine]:
        """The page showing, as (y, part, text) lines with y relative to the panel top."""
        return list(self._pages[self._page]) if self._pages else []

    @property
    def footer_label(self) -> str:
        """The footer's page indicator ("" when there are no fields)."""
        return page_label(self.current_page, self.page_count)

    def next_page(self, *, wrap: bool = False) -> bool:
        """Show the next page. Returns whether the view moved."""
        return self._move(1, wrap=wrap)

    def previous_page(self, *, wrap: bool = False) -> bool:
        """Show the previous page. Returns whether the view moved."""
        return self._move(-1, wrap=wrap)

    def _move(self, step: int, *, wrap: bool) -> bool:
        target = step_page_index(self._page, len(self._pages), step, wrap=wrap)
        if target is None:
            return False
        self._page = target
        self.invalidate_and_update()
        return True

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def render(self, sprite: Image.Image) -> None:
        """Draw the page showing, and the footer when there is one to draw."""
        self.draw_background_on_sprite(sprite)
        for y, part, text in self.page_layout:
            line = self._line_widgets[part]
            line.set_text(text)
            line.draw_on(sprite, 0, y)
        if self._pages and (self._footer_on_single_page or len(self._pages) > 1):
            draw_page_footer(sprite, self.width, self.height, self.footer_label, self._hint)
