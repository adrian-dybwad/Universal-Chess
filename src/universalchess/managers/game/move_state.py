# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Move-state tracking for physical-board interaction.

Tracks in-progress move information, including special handling for:
- castling rook-follow (after the king's two-square move, the rook must be
  physically moved to its castling square)
- king lift resign gestures (timer-based)
"""

import threading

import chess

# Board constants
BOARD_WIDTH = 8
PROMOTION_ROW_WHITE = 7
PROMOTION_ROW_BLACK = 0
INVALID_SQUARE = -1

# Move constants
MIN_UCI_MOVE_LENGTH = 4

# Kings-in-center resign/draw detection center squares: d4, d5, e4, e5
CENTER_SQUARES = {chess.D4, chess.D5, chess.E4, chess.E5}


class MoveState:
    """Tracks the state of a move in progress.

    Castling is always the king moving two squares (e1->g1 / e1->c1, etc.). Once
    that move is applied, the rook must still be physically moved to its castling
    square; `castling_rook_pending` records the expected rook (from, to) so that
    follow-up event is recognised as the completion of the castle rather than an
    illegal interaction.
    """

    def __init__(self):
        self.source_square = INVALID_SQUARE
        self.opponent_source_square = INVALID_SQUARE
        self.legal_destination_squares = []
        self.source_piece_color = None  # piece color when lifted (for captures)

        # Expected rook move (from_square, to_square) after a castling king move,
        # or None when no castle is awaiting its rook-follow.
        self.castling_rook_pending = None

        # King lift resign tracking
        self.king_lifted_square = INVALID_SQUARE
        self.king_lifted_color = None
        self.king_lift_timer: threading.Timer | None = None

        # Square the last move's piece was lifted from when that lift may begin
        # a physical takeback; the next placement decides whether it does.
        self.takeback_lift_square: int = INVALID_SQUARE

    def reset(self):
        """Reset all move state variables.

        Also clears any pending move broadcast to the web interface.
        """
        self.source_square = INVALID_SQUARE
        self.opponent_source_square = INVALID_SQUARE
        self.legal_destination_squares = []
        self.source_piece_color = None
        self.castling_rook_pending = None
        self.forget_king_lift()
        self.takeback_lift_square = INVALID_SQUARE

        # Clear pending move from web broadcast
        from universalchess.services.game_broadcast import set_pending_move

        set_pending_move(None)

    def forget_king_lift(self) -> None:
        """Stop the king-lift resign timer and forget which king was lifted.

        Called when the king is placed, the resign menu is dismissed, or a new
        king lift replaces this one, so the menu does not open with the king back
        on the board and a later resign is not charged to the earlier king.
        """
        if self.king_lift_timer is not None:
            self.king_lift_timer.cancel()
            self.king_lift_timer = None
        self.king_lifted_square = INVALID_SQUARE
        self.king_lifted_color = None


__all__ = [
    "BOARD_WIDTH",
    "CENTER_SQUARES",
    "INVALID_SQUARE",
    "MIN_UCI_MOVE_LENGTH",
    "PROMOTION_ROW_BLACK",
    "PROMOTION_ROW_WHITE",
    "MoveState",
]
