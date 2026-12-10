# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the after-move check of the physical board handles a failure.

The check runs in the post-move task just before game-end handling, which saves
the result. The board read reports every serial failure as None, so anything
raised inside the check is a defect: it is logged with its traceback and the
check returns, so the result is still saved.
"""

from types import SimpleNamespace

import chess

from universalchess.managers.game.post_move import validate_physical_board_after_move
from universalchess.tests.log_records import records_carrying

OCCUPIED_START = [1] * 16 + [0] * 32 + [1] * 16
# e2 lifted and not put back: square 12 (e2) empty, so the scan disagrees with
# the board, which still has the pawn there before the move is pushed.
MISMATCHED = [*OCCUPIED_START[:12], 0, *OCCUPIED_START[13:]]


def _scanning_board(state):
    """Board module whose low-priority scan returns ``state``."""
    return SimpleNamespace(getChessStateLowPriority=lambda: state)


def test_a_defect_while_correcting_is_logged_with_its_traceback_and_returns(caplog):
    """A mismatch whose guidance raises is logged in full; the check still returns.

    Why: the failure was logged at debug with no traceback, so a broken
    correction path was invisible in the board's log. It must not raise either:
    game-end handling follows in the same task and saves the result. How the
    regression manifests: no record carries the error, or the error escapes.
    """
    defect = RuntimeError("guidance defect")
    entered = []

    def failing_guidance(_current, _expected):
        raise defect

    validate_physical_board_after_move(
        board_module=_scanning_board(MISMATCHED),
        move_uci="e2e4",
        chess_board=chess.Board(),
        chess_board_to_state_fn=lambda _board: OCCUPIED_START,
        enter_correction_mode_fn=lambda: entered.append(True),
        provide_correction_guidance_fn=failing_guidance,
    )

    assert entered == [True]
    assert len(records_carrying(caplog, defect)) == 1
