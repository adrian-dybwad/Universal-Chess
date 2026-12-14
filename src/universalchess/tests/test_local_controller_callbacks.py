# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How LocalController's game subscription reports a failure in its callbacks.

Why these tests exist
---------------------
The event, move and takeback callbacks LocalController subscribes to the game
manager each caught every exception, logged one error line and printed the
traceback on stderr, which the board's log does not keep.

The game manager calls the event and takeback callbacks from its own game-end,
takeback, time-forfeit and new-game steps with no handler of its own, so those
two remain the boundary and log a defect with its traceback. The move callback
is called inside the game manager's own handler, which logs with the traceback
and still runs the steps after it, so a defect raises to it.

The game manager is a fake that records what ``subscribe_game`` receives.
"""

import chess
import pytest

from universalchess.controllers.local import LocalController
from universalchess.managers.game import EVENT_WHITE_TURN
from universalchess.tests.log_records import records_carrying

MOVE_UCI = "e2e4"


class _GameManager:
    """Records the subscription; the game is in progress at the start position."""

    def __init__(self) -> None:
        self.chess_board = chess.Board()
        self.is_game_over = False
        self.event_callback = None
        self.move_callback = None
        self.takeback_callback = None

    def subscribe_game(self, event_callback, move_callback, _key_callback, takeback_callback):
        self.event_callback = event_callback
        self.move_callback = move_callback
        self.takeback_callback = takeback_callback


def _raise(error: BaseException):
    def raising(*_args) -> None:
        raise error

    return raising


@pytest.fixture
def game_manager() -> _GameManager:
    return _GameManager()


@pytest.fixture
def controller(game_manager) -> LocalController:
    started = LocalController(game_manager)
    started.start()
    return started


def test_a_defect_handling_a_game_event_is_logged_with_its_traceback(
    controller, game_manager, caplog
):
    """A failing game-event handler is logged once with its traceback and does not raise.

    How a regression manifests: the defect escapes into the game manager's
    step, or it is logged without its traceback (no record carries it).
    """
    defect = TypeError("defect handling the turn")
    controller.set_external_event_callback(_raise(defect))

    game_manager.event_callback(EVENT_WHITE_TURN)

    assert len(records_carrying(caplog, defect)) == 1


def test_a_defect_handling_a_takeback_is_logged_with_its_traceback(
    controller, game_manager, caplog
):
    """A failing takeback handler is logged once with its traceback and does not raise.

    How a regression manifests: the defect escapes into the game manager's
    takeback, or it is logged without its traceback (no record carries it).
    """
    defect = TypeError("defect handling the takeback")
    controller.set_takeback_callback(_raise(defect))

    game_manager.takeback_callback()

    assert len(records_carrying(caplog, defect)) == 1


def test_a_defect_handling_a_move_raises_to_the_game_manager(controller, game_manager, caplog):
    """A failing move handler raises to the game manager's move-callback handler.

    How a regression manifests: the move callback returns, and the defect is
    logged here without its traceback.
    """
    defect = TypeError("defect forwarding the move")
    controller.set_event_forward_callback(_raise(defect))

    board_after_move = chess.Board()
    board_after_move.push_uci(MOVE_UCI)

    with pytest.raises(TypeError) as raised:
        game_manager.move_callback(MOVE_UCI, board_after_move)

    assert raised.value is defect
    assert records_carrying(caplog, defect) == []
