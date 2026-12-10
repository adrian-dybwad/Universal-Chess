# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Full-screen modal showing the System -> Info readout as name/value fields.

The readout is a list of fields (host name, version, telemetry, hardware), drawn
through :class:`~universalchess.epaper.paged_fields.PagedFieldsWidget` so each
name sits in a smaller font above its value and a page break never separates
the two. The frame, the UP/DOWN paging, the dismissal and the idle timeout are
:class:`~universalchess.epaper.paged_dialog.PagedDialogWidget`'s, shared with
the menu help tips.
"""

from collections.abc import Callable, Sequence

from .paged_dialog import PagedDialogWidget
from .paged_fields import Field, FieldPart, PagedFieldsWidget
from .paged_text import NavigationHint
from .text_scale import DEFAULT_TEXT_SIZE, scale_font


class InfoDialogWidget(PagedDialogWidget):
    """Modal name/value readout, paged by whole field."""

    NAME_FONT_SIZE = 10
    VALUE_FONT_SIZE = 12

    def __init__(
        self,
        update_callback: Callable[..., object],
        title: str,
        fields: Sequence[Field],
        background_shade: int = 0,
        text_size: str = DEFAULT_TEXT_SIZE,
    ) -> None:
        """Initialize the dialog.

        Args:
            update_callback: Callback to trigger display updates. Must not be None.
            title: Short heading (the menu row's label, newlines flattened).
            fields: (name, value) pairs in display order; an empty name shows the
                value alone.
            background_shade: Background shade 0-16 (0=white).
            text_size: Display > Text Size name (small/medium/large).

        """
        name_font_size = scale_font(InfoDialogWidget.NAME_FONT_SIZE, text_size)
        value_font_size = scale_font(InfoDialogWidget.VALUE_FONT_SIZE, text_size)

        def build_body(
            x: int, y: int, width: int, height: int, on_update: Callable[..., object]
        ) -> PagedFieldsWidget:
            return PagedFieldsWidget(
                x,
                y,
                width,
                height,
                on_update,
                fields=fields,
                name_font_size=name_font_size,
                value_font_size=value_font_size,
                hint=NavigationHint.UP_DOWN,
                # The instruction line already says how to get out, so a
                # "Page 1 of 1" under a readout that cannot be paged is noise.
                footer_on_single_page=False,
            )

        super().__init__(update_callback, title, build_body, background_shade, text_size)

    @property
    def fields(self) -> tuple[Field, ...]:
        """The (name, value) pairs shown, in display order."""
        return self._pages.fields

    def line_height(self, part: FieldPart) -> int:
        """Height (px) of one line of ``part`` at this dialog's text size."""
        return self._pages.line_height(part)
