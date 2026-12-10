# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for forgetting a king lift held toward the resign menu.

A king held off the board starts a timer that opens the resign menu. Placing a
piece, dismissing the menu, or resetting the move state must stop that timer and
forget which king was lifted, or the menu opens after the king is back and a
later resign is charged to the wrong side.
"""

from unittest.mock import Mock

import chess

from universalchess.managers.game.move_state import INVALID_SQUARE, MoveState


def _state_with_king_lifted() -> tuple[MoveState, Mock]:
    state = MoveState()
    timer = Mock()
    state.king_lift_timer = timer
    state.king_lifted_square = chess.E1
    state.king_lifted_color = chess.WHITE
    return state, timer


def test_forgetting_a_king_lift_stops_its_timer_and_clears_the_king():
    """The timer is cancelled and dropped, and the lifted king is cleared.

    How the regression manifests: the timer is not cancelled (the resign menu
    opens with the king back on the board), or the square or colour survives
    (a later resign is charged to the side whose king was lifted earlier).
    """
    state, timer = _state_with_king_lifted()

    state.forget_king_lift()

    timer.cancel.assert_called_once_with()
    assert state.king_lift_timer is None
    assert state.king_lifted_square == INVALID_SQUARE
    assert state.king_lifted_color is None


def test_forgetting_when_no_king_is_lifted_changes_nothing():
    """With no timer running there is nothing to cancel.

    How the regression manifests: an AttributeError on the absent timer, or the
    cleared state is changed.
    """
    state = MoveState()

    state.forget_king_lift()

    assert state.king_lift_timer is None
    assert state.king_lifted_square == INVALID_SQUARE
    assert state.king_lifted_color is None


def test_resetting_the_move_state_forgets_the_king_lift():
    """A move-state reset (a move played, a new game) forgets the king lift too.

    How the regression manifests: the timer keeps running after the reset.
    """
    state, timer = _state_with_king_lifted()

    state.reset()

    timer.cancel.assert_called_once_with()
    assert state.king_lift_timer is None
    assert state.king_lifted_square == INVALID_SQUARE
