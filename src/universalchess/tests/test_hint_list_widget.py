# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the board-area list of the ``?`` hint's moves.

Why these tests exist
---------------------
The list replaces the board diagram while a multi-move hint shows: a header
naming the page, three rows of rank, move and evaluation with the selected row
inverted, and a footer naming the TICK key when a coach tip is available. The
panel is 128 pixels wide, so the longest move and evaluation must still fit
side by side, and the header and footer must fit in every shipped language.

How a regression manifests
--------------------------
The selected row is not highlighted (or another row is), a long move runs
into its evaluation, the footer shows without a coach, a translated header or
footer is cut off, or an unchanged page costs an e-paper refresh.
"""

from pathlib import Path

import pytest
from PIL import Image

from universalchess import i18n
from universalchess.epaper import chess_board
from universalchess.epaper.hint_list import HintListPage, HintListRow, HintListWidget
from universalchess.resources import (
    ResourceLoader,
    get_font,
    get_resource_loader,
    set_resource_loader,
)

SHIPPED_LOCALES = sorted(
    path.stem for path in (Path(i18n.__file__).parent / "locale").glob("*.json")
)
RES_DIR = str(Path(__file__).resolve().parents[1] / "resources")

# The longest moves the list can show: a capturing, checking promotion in each
# notation, figurine using the queen glyph, beside the widest evaluation text.
LONGEST_MOVES = ("exd8=\u2655+", "exd8=Q+", "e7d8q")
WIDEST_SCORE = "-12.34"
WIDEST_RANK = 10
WIDEST_TOTAL = 10

THREE_ROWS = (
    HintListRow(rank=1, move_text="e2e4", score_text="+0.31"),
    HintListRow(rank=2, move_text="d2d4", score_text="+0.28"),
    HintListRow(rank=3, move_text="g1f3", score_text="+0.20"),
)


@pytest.fixture(autouse=True)
def bundled_resources():
    """Measure and draw with the board's font and piece sprites.

    Without a loader, PIL's default bitmap font is used: it ignores the font
    size, so every fit check would pass whatever the widget's sizes. The piece
    sprite is wider than the letter drawn when no sheet is installed.
    """
    previous_loader = get_resource_loader()
    previous_sheet = chess_board.chess_sprites()
    loader = ResourceLoader(RES_DIR)
    set_resource_loader(loader)
    chess_board.set_chess_sprites(loader.get_chess_sprites(loader.DEFAULT_SPRITE_SHEET))
    yield
    set_resource_loader(previous_loader)
    chess_board.set_chess_sprites(previous_sheet)


def _page(selected_row=0, footer="TICK: Coach's tip", rows=THREE_ROWS):
    """A first page of three rows with ``selected_row`` highlighted."""
    return HintListPage(
        header="Hint 1-3 of 10",
        rows=rows,
        selected_row=selected_row,
        white_side=True,
        footer=footer,
    )


def _make_widget():
    """A HintListWidget in the board area and the update requests it makes."""
    updates = []
    widget = HintListWidget(0, 16, 128, 128, lambda *args, **kwargs: updates.append((args, kwargs)))
    return widget, updates


def _rendered(widget):
    """The panel as ``widget`` draws it now."""
    img = Image.new("1", (widget.width, widget.height), 255)
    widget.render(img)
    return img


def _black_fraction(img, top, bottom):
    """Share of black pixels in the full-width band of rows ``top``..``bottom``."""
    pixels = [img.getpixel((x, y)) for x in range(img.width) for y in range(top, bottom)]
    return pixels.count(0) / len(pixels)


def _row_band(widget, row):
    """The y range of list row ``row`` inside the panel."""
    top = widget.HEADER_HEIGHT + row * widget.ROW_HEIGHT
    return top, top + widget.ROW_HEIGHT


def _ink_columns(img, top, bottom):
    """The x of every column holding a black pixel between rows ``top`` and ``bottom``."""
    return {x for x in range(img.width) for y in range(top, bottom) if img.getpixel((x, y)) == 0}


def test_the_list_is_hidden_until_a_hint_offers_alternatives():
    """The panel never draws over the board on its own.

    Regression manifests as an empty list panel covering the board diagram as
    soon as the game screen is built.
    """
    widget, _ = _make_widget()

    assert widget.visible is False


@pytest.mark.parametrize("selected_row", [0, 1, 2])
def test_only_the_selected_row_is_inverted(selected_row):
    """The selected row is drawn white on black, like the move list's selection.

    The LEDs show the selected move, and the inverted row says which row that
    is. Regression manifests as no row inverted, or the inversion on another row.
    """
    widget, _ = _make_widget()
    widget.set_page(_page(selected_row=selected_row))
    img = _rendered(widget)

    mostly_black = [
        row for row in range(len(THREE_ROWS)) if _black_fraction(img, *_row_band(widget, row)) > 0.5
    ]
    assert mostly_black == [selected_row]


@pytest.mark.parametrize(("footer", "expect_ink"), [(None, False), ("TICK: Coach's tip", True)])
def test_the_footer_draws_only_when_a_tip_is_available(footer, expect_ink):
    """The TICK cue is drawn only when TICK opens a coach tip.

    Without a configured coach TICK refreshes the screen, so the cue would
    promise something the key does not do. Regression manifests as the cue
    drawn with no coach, or missing with one.
    """
    widget, _ = _make_widget()
    widget.set_page(_page(footer=footer))
    img = _rendered(widget)

    footer_top = widget.height - widget.FOOTER_HEIGHT
    assert bool(_ink_columns(img, footer_top, widget.height)) is expect_ink


@pytest.mark.parametrize("move_text", LONGEST_MOVES)
def test_the_longest_move_does_not_reach_the_widest_score(move_text):
    """A blank column separates the longest move from the widest evaluation.

    The move is drawn from the left and the score right-aligned, so a font too
    large for the panel makes them overlap. Regression manifests as the move's
    rightmost ink at or past the score's leftmost ink. The rank's columns are
    measured alone and removed, so only move and score ink are compared.
    """

    def second_row_ink(move, score):
        # Row 0 is selected, so the measured row 1 is drawn black on white.
        widget, _ = _make_widget()
        widget.set_page(_page(rows=(THREE_ROWS[0], HintListRow(WIDEST_RANK, move, score))))
        return _ink_columns(_rendered(widget), *_row_band(widget, 1))

    rank_ink = second_row_ink("", "")
    move_ink = second_row_ink(move_text, "") - rank_ink
    score_ink = second_row_ink("", WIDEST_SCORE) - rank_ink

    assert rank_ink
    assert move_ink
    assert score_ink
    assert max(move_ink) < min(score_ink) - 1


def test_an_unchanged_page_requests_no_refresh():
    """Setting the same page again costs no e-paper refresh; a new page costs one.

    The display manager re-applies the page whenever the hint state changes.
    Regression manifests as a refresh per call (flicker), or none on a real change.
    """
    widget, updates = _make_widget()
    widget.show()
    shown = len(updates)
    widget.set_page(_page())
    after_first = len(updates)
    widget.set_page(_page())
    after_repeat = len(updates)
    widget.set_page(_page(selected_row=1))

    assert after_first == shown + 1
    assert after_repeat == after_first
    assert len(updates) == after_first + 1


@pytest.mark.parametrize("locale", SHIPPED_LOCALES)
def test_the_header_and_footer_fit_the_panel_in_every_language(locale):
    """The longest header ("10-10 of 10") and the TICK cue fit the panel's width.

    Regression manifests as a translation wider than the panel, cutting off the
    page count or the name of the TICK key.
    """
    widget, _ = _make_widget()
    font = get_font(HintListWidget.HEADER_FONT_SIZE)
    header = i18n.translate(
        locale, "hint_list.header", first=WIDEST_TOTAL, last=WIDEST_TOTAL, total=WIDEST_TOTAL
    )
    footer = i18n.translate(locale, "hint_list.tick_for_tip")

    assert "{" not in header
    assert font.getlength(header) <= widget.width - 2 * widget.MARGIN, f"{locale}: {header}"
    assert font.getlength(footer) <= widget.width - 2 * widget.MARGIN, f"{locale}: {footer}"
