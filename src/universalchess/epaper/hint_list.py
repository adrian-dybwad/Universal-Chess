# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Board-area list of the ``?`` hint's moves, three to a page.

Occupies the chess board's 128x128 region (x=0, y=16) while a hint offers more
than one move. A header names the page ("Hint 1-3 of 10"); each row shows the
move's rank, the move (figurine pieces composited like the move list) and its
evaluation right-aligned; the selected row is inverted, as the move list marks
its selection. A footer naming the TICK key is drawn only when a coach tip is
available. The widget only draws the page it is given; what is listed and
selected is decided by the display manager from
:class:`~universalchess.managers.hint_lines.HintLines`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from PIL import ImageDraw

from universalchess.resources import get_font

from . import move_render
from .framework.widget import Widget

if TYPE_CHECKING:
    from collections.abc import Callable

    from PIL import Image, ImageFont


@dataclass(frozen=True)
class HintListRow:
    """One listed move: its 1-based rank, the formatted move and its evaluation text."""

    rank: int
    move_text: str
    score_text: str


@dataclass(frozen=True)
class HintListPage:
    """Everything the list draws: header, rows, the selected row, and the optional footer.

    ``white_side`` picks the piece art for figurine moves (the side to move).
    """

    header: str
    rows: tuple[HintListRow, ...]
    selected_row: int
    white_side: bool
    footer: str | None = None


class HintListWidget(Widget):
    """Board-area panel listing a page of the hint's moves with their evaluations."""

    HEADER_FONT_SIZE = 12
    RANK_FONT_SIZE = 12
    MOVE_FONT_SIZE = 16
    SCORE_FONT_SIZE = 12
    HEADER_HEIGHT = 16
    FOOTER_HEIGHT = 16
    # Three rows share the space between header and footer; the footer's space is
    # kept when it is not drawn so the rows do not move when a coach is set up.
    ROW_HEIGHT = 32
    MARGIN = 3
    # Room for a two-digit rank, so moves line up from rank 1 to rank 10.
    RANK_TEMPLATE = "10"

    def __init__(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        update_callback: Callable[..., object],
    ) -> None:
        """Initialize the list, hidden and empty until a hint offers alternatives."""
        super().__init__(x, y, width, height, update_callback)
        # Set the flag directly (not via hide()) so no refresh is requested before
        # the widget is added to the manager.
        self.visible = False
        self._page = HintListPage(header="", rows=(), selected_row=0, white_side=True)

    @property
    def page(self) -> HintListPage:
        """The page currently drawn."""
        return self._page

    def set_page(self, page: HintListPage) -> None:
        """Draw ``page``, requesting a refresh only when it differs from the current one."""
        if page == self._page:
            return
        self._page = page
        self.invalidate_and_update()

    def render(self, sprite: Image.Image) -> None:
        """Draw the header, the rows with the selected one inverted, and the footer."""
        self.draw_background_on_sprite(sprite)
        draw = ImageDraw.Draw(sprite)
        page = self._page
        small_font = get_font(self.HEADER_FONT_SIZE)

        self._draw_centered(draw, page.header, small_font, 0, self.HEADER_HEIGHT)
        draw.line(
            [
                (self.MARGIN, self.HEADER_HEIGHT - 2),
                (self.width - 1 - self.MARGIN, self.HEADER_HEIGHT - 2),
            ],
            fill=0,
        )
        for row_number, row in enumerate(page.rows):
            top = self.HEADER_HEIGHT + row_number * self.ROW_HEIGHT
            self._draw_row(
                sprite,
                draw,
                row,
                top,
                selected=row_number == page.selected_row,
                white_side=page.white_side,
            )
        if page.footer:
            self._draw_centered(
                draw, page.footer, small_font, self.height - self.FOOTER_HEIGHT, self.height
            )

    def _draw_row(  # noqa: PLR0913 - one row needs its canvas, its content, where, and how it is marked
        self,
        sprite: Image.Image,
        draw: ImageDraw.ImageDraw,
        row: HintListRow,
        top: int,
        *,
        selected: bool,
        white_side: bool,
    ) -> None:
        """Draw one row: rank, move and right-aligned score, inverted when selected."""
        ink = 0
        if selected:
            draw.rectangle([(1, top + 1), (self.width - 2, top + self.ROW_HEIGHT - 2)], fill=0)
            ink = 255
        rank_font = get_font(self.RANK_FONT_SIZE)
        move_font = get_font(self.MOVE_FONT_SIZE)
        score_font = get_font(self.SCORE_FONT_SIZE)

        rank_width = round(draw.textlength(self.RANK_TEMPLATE, font=rank_font))
        rank_text = str(row.rank)
        baseline = self._baseline(top, move_font)
        draw.text(
            (self.MARGIN + rank_width, baseline), rank_text, font=rank_font, fill=ink, anchor="rs"
        )

        if row.move_text:
            ascent, _ = move_font.getmetrics()
            move_render.draw_move_string(
                sprite,
                draw,
                2 * self.MARGIN + rank_width,
                baseline - ascent,
                row.move_text,
                white_side,
                move_font,
                self.MOVE_FONT_SIZE,
                move_render.sprite_sheet(),
                fill=ink,
            )
        if row.score_text:
            draw.text(
                (self.width - 1 - self.MARGIN, baseline),
                row.score_text,
                font=score_font,
                fill=ink,
                anchor="rs",
            )

    def _baseline(self, top: int, move_font: ImageFont.FreeTypeFont) -> int:
        """Return the row's shared baseline, placing the move's line in the middle of the row."""
        ascent, descent = move_font.getmetrics()
        line_height = max(ascent + descent, self.MOVE_FONT_SIZE)
        return top + (self.ROW_HEIGHT - line_height) // 2 + ascent

    def _draw_centered(
        self,
        draw: ImageDraw.ImageDraw,
        text: str,
        font: ImageFont.FreeTypeFont,
        top: int,
        bottom: int,
    ) -> None:
        """Draw ``text`` centered horizontally and vertically between ``top`` and ``bottom``."""
        if text:
            draw.text((self.width // 2, (top + bottom) // 2), text, font=font, fill=0, anchor="mm")
