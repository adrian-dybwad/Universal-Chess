# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""A physical takeback ends the correction it passed through.

Why these tests exist
---------------------
Taking back a capture by hand passes through correction. After 1.e4 f5
2.exf5, the pawn slid back from f5 to e4 leaves f5 empty, so correction
guides the captured pawn back. Returning it matches the position before the
move, and the takeback pops the move. The pieces then match the game, but the
takeback only entered correction on a mismatch and never ended a correction
already running. Correction stayed on: the next lift by the side to move was
read as a misplaced piece, its square flashed as if it had to go back, and
the lift never reached the player.

How a regression manifests
--------------------------
Correction is still active after the takeback, and lifting a White piece to
play again lights its square (``single_fast``) instead of lighting nothing.
If the takeback ends correction by resuming play, the side to move is asked
for a move, so an engine would play straight after its reply was taken back.
"""

import chess
import pytest

from universalchess.players import PlayerManager
from universalchess.tests.physical_pieces import (
    PhysicalPieces,
    drop,
    game_manager_on,
    lift,
    place,
    play,
    recording_leds,
    slide,
)
from universalchess.tests.scripted_players import MoveRequestRecordingPlayer

E4 = chess.Move.from_uci("e2e4")
F5 = chess.Move.from_uci("f7f5")
EXF5 = chess.Move.from_uci("e4f5")
EXF5_BACK = chess.Move(EXF5.to_square, EXF5.from_square)
CAPTURED_PAWN = chess.Piece(chess.PAWN, chess.BLACK)
D4 = chess.Move.from_uci("d2d4")


@pytest.fixture
def pieces():
    return PhysicalPieces()


@pytest.fixture
def takebacks():
    return []


@pytest.fixture
def lit():
    return []


@pytest.fixture
def requests():
    return []


@pytest.fixture
def gm(monkeypatch, pieces, takebacks, lit, requests):
    manager = game_manager_on(monkeypatch, pieces, takebacks=takebacks, leds=recording_leds(lit))
    players = PlayerManager(
        MoveRequestRecordingPlayer(requests), MoveRequestRecordingPlayer(requests)
    )
    players.start()
    manager.set_player_manager(players)
    yield manager
    manager.unsubscribe_game()


def _play_e4_f5_exf5(gm, pieces):
    for move in (E4, F5, EXF5):
        play(gm, pieces, move)
    assert gm.chess_board.move_stack == [E4, F5, EXF5]


def _slide_the_capturing_pawn_back(gm, pieces):
    slide(gm, pieces, EXF5_BACK)
    assert gm.correction_mode.is_active


def test_a_physical_takeback_ends_the_correction_it_passed_through(gm, pieces, takebacks, lit):
    """After 2.exf5 is put back by hand, White's next lift starts a move.

    Sliding the pawn back to e4 enters correction for the missing f5 pawn;
    that is asserted, so the test reaches the state the regression leaves
    behind. How the regression manifests: correction is still active after the
    pop, and lifting d2 lights d2 as a square to put the pawn back on. The move
    itself is still accepted when d4 is placed, so the final stack is the same
    either way and only the correction state and the lift's LEDs tell them apart.
    """
    _play_e4_f5_exf5(gm, pieces)
    _slide_the_capturing_pawn_back(gm, pieces)

    drop(gm, pieces, EXF5.to_square, CAPTURED_PAWN)
    assert gm.chess_board.move_stack == [E4, F5]
    assert takebacks == [2]
    assert gm.correction_mode.is_active is False

    lit.clear()
    lift(gm, pieces, D4.from_square)
    assert lit == []
    assert gm.correction_mode.is_active is False

    place(gm, pieces, D4.to_square)
    assert gm.chess_board.move_stack == [E4, F5, D4]
    assert takebacks == [2]


def test_a_physical_takeback_does_not_ask_the_side_to_move_for_a_move(gm, pieces, requests):
    """Ending the correction does not prompt the player whose move was taken back.

    A guard on how the fix ends correction, not a red test: it passes before
    and after. Against an engine, the human takes back the engine's reply and
    then their own move, so the engine must not be asked to move in between.
    How a regression manifests: White is asked for a move when 2.exf5 is
    popped (``requests`` holds ``chess.WHITE``). Black being asked after
    2.exf5 shows that requests are recorded, so an empty log after the
    takeback means none was made.
    """
    _play_e4_f5_exf5(gm, pieces)
    assert requests[-1] == chess.BLACK
    requests.clear()
    _slide_the_capturing_pawn_back(gm, pieces)

    drop(gm, pieces, EXF5.to_square, CAPTURED_PAWN)

    assert gm.chess_board.move_stack == [E4, F5]
    assert requests == []
