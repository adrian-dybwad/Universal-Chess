# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Full-screen modal with a title, a paged body and an instruction line.

The menu help tip and the System -> Info readout are the same dialog around
different bodies -- wrapped text and a list of name/value fields -- so the frame
lives here once: the title at the top, the body directly under it, the
instruction at the foot, UP/DOWN turning the page (cycling, as the menu
selection, the keyboard layouts and the analysis pages do), any other key
closing it, and an idle timeout that returns a forgotten board to the menu.

The body is built by a factory the subclass passes in, for the box the frame
leaves it, and must offer the paging protocol in :class:`PagedBody`.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from universalchess.i18n import t

from .framework.widget import Widget
from .text import Justify, Overflow, TextWidget
from .text_scale import DEFAULT_TEXT_SIZE, normalize_text_size, scale_font

if TYPE_CHECKING:
    from types import ModuleType

    from PIL import Image


def _get_board() -> ModuleType:
    """Import and return the board module (for its Key constants).

    Deferred as ``icon_menu`` does it: importing the board at module import would
    pull in the serial stack, which this widget does not need to be constructed or
    rendered. After the first call the import is a ``sys.modules`` lookup.
    """
    from universalchess.board import board  # noqa: PLC0415 - deferred, see above

    return board


class PagedBody(Protocol):
    """What the dialog needs from its body: a page cursor, and drawing."""

    @property
    def page_count(self) -> int:
        """Number of pages the content spans."""

    @property
    def current_page(self) -> int:
        """1-based index of the page showing."""

    def next_page(self, *, wrap: bool = False) -> bool:
        """Show the next page; return whether the view moved."""

    def previous_page(self, *, wrap: bool = False) -> bool:
        """Show the previous page; return whether the view moved."""

    def draw_on(self, canvas: Image.Image, draw_x: int, draw_y: int) -> None:
        """Draw the page showing onto ``canvas``."""


BodyFactory = Callable[[int, int, int, int, Callable[..., object]], PagedBody]


class PagedDialogWidget(Widget):
    """Modal frame around a paged body; see the module docstring."""

    is_modal = True

    # Top of the title box. The body starts BODY_GAP below the title box, so
    # the rows under the title go to content rather than to margin; the box's
    # own slack under the glyphs already separates the two.
    TITLE_TOP_Y = 6
    BODY_GAP = 0
    INSTRUCTION_Y = 276
    SIDE_MARGIN = 8

    # Clearance between the bottom of the paged body and the instruction line.
    BODY_BOTTOM_GAP = 8

    TITLE_FONT_SIZE = 14
    INSTRUCTION_FONT_SIZE = 10

    # How long the dialog waits with no input before closing itself, so a board
    # left on a dialog returns to the menu. Measured from the last key, not from
    # when the dialog opened, or a long body would close mid-read.
    IDLE_TIMEOUT_SECONDS = 30.0

    def __init__(
        self,
        update_callback: Callable[..., object],
        title: str,
        build_body: BodyFactory,
        background_shade: int = 0,
        text_size: str = DEFAULT_TEXT_SIZE,
    ) -> None:
        """Initialize the frame and build the body for the room it leaves.

        Args:
            update_callback: Callback to trigger display updates. Must not be None.
            title: Short heading; newlines are flattened to one line.
            build_body: Called once with the body's x, y, width and height and
                the callback the body must use to request a refresh.
            background_shade: Background shade 0-16 (0=white).
            text_size: Display > Text Size name (small/medium/large).

        """
        super().__init__(0, 0, 128, 296, update_callback, background_shade=background_shade)
        text_size = normalize_text_size(text_size)
        self.TITLE_FONT_SIZE = scale_font(PagedDialogWidget.TITLE_FONT_SIZE, text_size)
        self.INSTRUCTION_FONT_SIZE = scale_font(PagedDialogWidget.INSTRUCTION_FONT_SIZE, text_size)
        # Flatten newlines so a multi-line menu label reads as one title line.
        self._title = " ".join((title or "").split())
        self._dismissed = threading.Event()
        self._last_input = time.monotonic()
        self._title_text = TextWidget(
            0,
            0,
            self.width,
            self.TITLE_FONT_SIZE + 6,
            self._handle_child_update,
            text=self._title,
            font_size=self.TITLE_FONT_SIZE,
            justify=Justify.CENTER,
            transparent=True,
            overflow=Overflow.FIT,
            min_font_size=10,
        )
        self._instruction_text = TextWidget(
            0,
            0,
            self.width,
            self.INSTRUCTION_FONT_SIZE + 4,
            self._handle_child_update,
            text="",
            font_size=self.INSTRUCTION_FONT_SIZE,
            justify=Justify.CENTER,
            transparent=True,
            overflow=Overflow.FIT,
            min_font_size=8,
        )
        self.body_top_y = self.TITLE_TOP_Y + self._title_text.height + self.BODY_GAP
        self._pages = build_body(
            self.SIDE_MARGIN,
            self.body_top_y,
            self.width - 2 * self.SIDE_MARGIN,
            self.INSTRUCTION_Y - self.BODY_BOTTOM_GAP - self.body_top_y,
            self._handle_child_update,
        )

    def _handle_child_update(self, *_args: object, **_kwargs: object) -> None:
        """Forward a child's refresh request as this widget's own.

        The children are not autonomous -- their content only changes from this
        widget's key handling -- but the page drawn has changed, so the panel
        does need a refresh, and a child's own cache invalidation does not reach
        this widget's cached sprite.
        """
        self.invalidate_and_update(immediate=True)

    @property
    def title(self) -> str:
        """The heading, flattened to one line."""
        return self._title

    # ------------------------------------------------------------------
    # Paging
    # ------------------------------------------------------------------

    @property
    def page_count(self) -> int:
        """Number of pages the body spans."""
        return self._pages.page_count

    @property
    def current_page(self) -> int:
        """1-based index of the page showing."""
        return self._pages.current_page

    @property
    def instruction(self) -> str:
        """The line at the foot of the panel, which depends on whether it pages."""
        if self.page_count > 1:
            return t("help.multi_page_instruction")
        return t("about.press_any_button")

    def next_page(self) -> bool:
        """Show the next page, cycling to the first after the last."""
        return self._pages.next_page(wrap=True)

    def previous_page(self) -> bool:
        """Show the previous page, cycling to the last from the first."""
        return self._pages.previous_page(wrap=True)

    def handle_key(self, key_id: object) -> bool:
        """Page on UP/DOWN, dismiss on anything else. Always consumes the key.

        Returns True in both cases: the dialog is modal, so the key must not
        reach the menu underneath whichever it was.
        """
        board = _get_board()
        if self.page_count > 1:
            if key_id == board.Key.UP:
                self.previous_page()
                self._last_input = time.monotonic()
                return True
            if key_id == board.Key.DOWN:
                self.next_page()
                self._last_input = time.monotonic()
                return True
        self.dismiss()
        return True

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------

    def render(self, sprite: Image.Image) -> None:
        """Render the title, the page showing, and the instruction line."""
        self.draw_background_on_sprite(sprite)

        if self._title:
            self._title_text.set_text(self._title)
            self._title_text.draw_on(sprite, 0, self.TITLE_TOP_Y)

        self._pages.draw_on(sprite, self.SIDE_MARGIN, self.body_top_y)

        self._instruction_text.set_text(self.instruction)
        self._instruction_text.draw_on(
            sprite, 0, self.INSTRUCTION_Y - self.INSTRUCTION_FONT_SIZE // 2
        )

    # ------------------------------------------------------------------
    # Dismissal
    # ------------------------------------------------------------------

    def dismiss(self) -> None:
        """Dismiss the dialog (called when the user presses a non-paging button)."""
        self._dismissed.set()

    def wait_for_dismiss(self, timeout: float = IDLE_TIMEOUT_SECONDS) -> bool:
        """Block until dismissed, or until ``timeout`` seconds without a key.

        Args:
            timeout: Idle seconds to allow. Each page turn restarts the window,
                so the limit is on the reader stopping, not on how long the body
                takes to read.

        Returns:
            True if dismissed by the user, False once the idle window expires.

        """
        while True:
            if self._dismissed.is_set():
                return True
            remaining = timeout - (time.monotonic() - self._last_input)
            if remaining <= 0:
                return False
            if self._dismissed.wait(timeout=remaining):
                return True

    def stop(self) -> None:
        """Stop the widget and release any waiting threads."""
        self._dismissed.set()
        super().stop()
