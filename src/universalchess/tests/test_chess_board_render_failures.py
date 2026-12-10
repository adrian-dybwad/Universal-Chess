# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""A defect drawing the chess board raises instead of drawing a blank board.

Why these tests exist:
    Every FEN the widget is given comes from python-chess (``Board.fen()`` or
    ``board_fen()``), and the sprite sheet is fully loaded before it is set, so
    nothing ``render`` does can fail for an outside reason. Its handlers caught
    every failure anyway: a FEN that did not parse drew the empty background, a
    square that failed to draw was skipped, and each logged one error line with
    no traceback. The red overlay returned no highlight for the same FEN. The
    screen then showed a wrong or empty board while the game went on.

How a regression manifests:
    ``pytest.raises`` fails with "DID NOT RAISE": the widget swallowed the defect
    again and returned a sprite with no board or missing squares on it.
"""

from concurrent.futures import Future
from unittest.mock import MagicMock

import pytest
from PIL import Image

from universalchess.epaper.chess_board import ChessBoardWidget
from universalchess.state.chess_game import reset_chess_game

BOARD_PIXELS = 128
LEGACY_SHEET_SIZE = (208, 32)
# Four ranks where a FEN has eight: python-chess and the widget's own expansion
# both reject it.
FOUR_RANK_FEN = "rnbqkbnr/pppppppp/8/8 w - - 0 1"


def _widget(sprites):
    return ChessBoardWidget(
        0, 0, MagicMock(return_value=Future()), reset_chess_game(), flip=False, sprites=sprites
    )


def _sprite():
    return Image.new("1", (BOARD_PIXELS, BOARD_PIXELS), 255)


@pytest.mark.parametrize("draw", ["render", "render_red"])
def test_a_fen_the_widget_cannot_expand_raises(draw):
    widget = _widget(Image.new("1", LEGACY_SHEET_SIZE, 255))
    widget.fen = FOUR_RANK_FEN

    with pytest.raises(ValueError, match=r"8 rows|Invalid FEN"):
        getattr(widget, draw)(_sprite())


def test_a_defect_drawing_a_square_raises():
    sheet = Image.new("1", LEGACY_SHEET_SIZE, 255)
    defect = TypeError("defect cropping the sprite sheet")

    def broken_crop(_box):
        raise defect

    sheet.crop = broken_crop
    widget = _widget(sheet)

    with pytest.raises(TypeError) as raised:
        widget.render(_sprite())

    assert raised.value is defect
