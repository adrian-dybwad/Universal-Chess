"""Simulated physical board for tests that drive a GameManager by hand.

``PhysicalPieces`` holds where the pieces stand; its ``occupancy`` is what the
board's sensors report, so a test patches the board module's state reads with
it. ``slide`` moves one piece and delivers the LIFT and PLACE a hand makes,
with occupancy updated between them as the sensors would see it.
``silent_leds`` is a set of LED callbacks that light nothing.
"""

import chess

from universalchess.board.piece_events import PIECE_LIFT, PIECE_PLACE
from universalchess.utils.led import LedCallbacks


class PhysicalPieces:
    """Where the physical pieces stand; occupancy is what the board reports."""

    def __init__(self):
        self.board = chess.Board()

    def occupancy(self):
        return bytearray(1 if self.board.piece_at(sq) else 0 for sq in chess.SQUARES)


def slide(gm, pieces, move):
    """Lift the piece on ``move.from_square`` and put it on ``move.to_square``."""
    piece = pieces.board.remove_piece_at(move.from_square)
    gm.receive_field(PIECE_LIFT, move.from_square, None)
    pieces.board.set_piece_at(move.to_square, piece)
    gm.receive_field(PIECE_PLACE, move.to_square, None)


def silent_leds() -> LedCallbacks:
    def light_nothing(*_args, **_kwargs):
        return None

    return LedCallbacks(
        from_to=light_nothing,
        array=light_nothing,
        single=light_nothing,
        off=light_nothing,
        from_to_hint=light_nothing,
        array_hint=light_nothing,
        array_fast=light_nothing,
        from_to_fast=light_nothing,
        single_fast=light_nothing,
    )
