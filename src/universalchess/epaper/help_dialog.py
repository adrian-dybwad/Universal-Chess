# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Full-screen modal showing a focused menu entry's help tip.

Shown when HELP is pressed in a menu, over the menu itself, and consumes the next
key: UP/DOWN turn the page when the tip needs more than one, and any other button
closes it. The frame, the keys and the idle timeout are
:class:`~universalchess.epaper.paged_dialog.PagedDialogWidget`'s.

The tip is rendered through :class:`~universalchess.epaper.paged_text.PagedTextWidget`
rather than as one tall block, because a block draws as many lines as the panel
holds and drops the rest without a mark: the USB Gadget Shared and Auto
descriptions are 25 and 23 wrapped lines against a panel that holds 13, so most
of each was invisible and nothing said so.
"""

from collections.abc import Callable

from .paged_dialog import PagedDialogWidget
from .paged_text import NavigationHint, PagedTextWidget
from .text import Justify
from .text_scale import DEFAULT_TEXT_SIZE, scale_font


class HelpDialogWidget(PagedDialogWidget):
    """Modal help tip, paged when it does not fit on one panel."""

    BODY_FONT_SIZE = 12

    def __init__(
        self,
        update_callback: Callable[..., object],
        title: str,
        body: str,
        background_shade: int = 0,
        text_size: str = DEFAULT_TEXT_SIZE,
    ) -> None:
        """Initialize the dialog.

        Args:
            update_callback: Callback to trigger display updates. Must not be None.
            title: Short heading (the focused entry's label, newlines flattened).
            body: Help tip text; wrapped and paged to the panel.
            background_shade: Background shade 0-16 (0=white).
            text_size: Display > Text Size name (small/medium/large).

        """
        self.BODY_FONT_SIZE = scale_font(HelpDialogWidget.BODY_FONT_SIZE, text_size)

        def build_body(
            x: int, y: int, width: int, height: int, on_update: Callable[..., object]
        ) -> PagedTextWidget:
            return PagedTextWidget(
                x,
                y,
                width,
                height,
                on_update,
                text=body or "",
                font_size=self.BODY_FONT_SIZE,
                justify=Justify.LEFT,
                hint=NavigationHint.UP_DOWN,
                # The dialog's own instruction line already says how to get out,
                # so a "Page 1 of 1" under a tip that cannot be paged is noise.
                footer_on_single_page=False,
            )

        super().__init__(update_callback, title, build_body, background_shade, text_size)

    @property
    def page_text(self) -> str:
        """The text of the page showing."""
        return self._pages.page_text

    @property
    def lines_per_page(self) -> int:
        """How many wrapped lines the panel can draw at once."""
        return self._pages.lines_per_page
