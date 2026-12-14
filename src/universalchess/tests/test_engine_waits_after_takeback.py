# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""After its reply is taken back by hand, the engine waits and the board says so.

Why these tests exist
---------------------
A takeback asks no one to move, so after a human takes back an engine's reply
the engine does not play again: the human may go on to take back their own
move too. Nothing showed that state. No light was lit, the engine had no
move to show, and the only way to get it to play was by accident (a piece
moved and put back ended a correction, which asked the engine to move).

Now the wait is a state of the game. The human's own last move is lit as the
next takeback step (hint lights, from where the piece stands to where it came
from), the display is told the engine waits, and asking the engine to move
ends the wait. Any request for the engine to move ends it, and so does a
takeback that leaves a human to move.

How a regression manifests
--------------------------
The wait log (``waits``) misses a ``True`` after the engine's reply is taken
back or a ``False`` when the wait ends, the human's move is not lit backwards,
or the engine is asked to move (``requests``) when it should still wait.
"""

import chess
import pytest

from universalchess.players import PlayerManager
from universalchess.players.human import HumanPlayer
from universalchess.tests.physical_pieces import (
    PhysicalPieces,
    game_manager_on,
    play,
    recording_leds,
    slide,
    take_back_by_hand,
)
from universalchess.tests.scripted_players import IndicatingEngine, MoveRequestRecordingPlayer

E4 = chess.Move.from_uci("e2e4")
E5 = chess.Move.from_uci("e7e5")
C5 = chess.Move.from_uci("c7c5")
D5 = chess.Move.from_uci("d7d5")


@pytest.fixture
def pieces():
    return PhysicalPieces()


@pytest.fixture
def lit():
    return []


@pytest.fixture
def requests():
    return []


@pytest.fixture
def waits():
    return []


@pytest.fixture
def make_gm(monkeypatch, pieces, lit, waits):
    """Build the GameManager for ``white`` and ``black`` with the wait callbacks logged.

    ``waits`` gets True when a wait starts and False when it ends.

    Takebacks reach the players as ``LocalController._on_takeback`` passes them
    on.
    """
    managers = []

    def build(white, black):
        manager = game_manager_on(monkeypatch, pieces, takebacks=[], leds=recording_leds(lit))
        players = PlayerManager(white, black)
        players.start()
        manager.set_player_manager(players)
        manager.on_engine_wait = lambda: waits.append(True)
        manager.on_engine_wait_end = lambda: waits.append(False)
        log_takeback = manager.takeback_callback

        def take_back_like_local_controller():
            log_takeback()
            players.on_takeback(manager.chess_board)

        manager.takeback_callback = take_back_like_local_controller
        managers.append(manager)
        return manager

    yield build
    for manager in managers:
        manager.unsubscribe_game()


@pytest.fixture
def engine(requests):
    return IndicatingEngine([E5, C5], requests)


@pytest.fixture
def waiting_gm(make_gm, pieces, engine, requests, lit):
    """1.e4 e5 played, then the engine's 1...e5 taken back by hand.

    The engine was asked once, for 1...e5, which the game played at once; the
    hand then made it. ``requests`` and ``lit`` are cleared so each test sees
    only what follows the takeback.
    """
    gm = make_gm(HumanPlayer(), engine)
    play(gm, pieces, E4)
    assert gm.chess_board.move_stack == [E4, E5]
    play(gm, pieces, E5)
    assert gm.chess_board.move_stack == [E4, E5]
    assert requests == [chess.BLACK]
    requests.clear()
    lit.clear()
    take_back_by_hand(gm, pieces)
    assert gm.chess_board.move_stack == [E4]
    return gm


def test_taking_back_the_engine_reply_leaves_it_waiting_with_your_move_lit_backwards(
    waiting_gm, requests, lit, waits
):
    """The engine is not asked to move; the board shows the wait and the next step.

    How the regression manifests: ``waits`` is empty (the display is never
    told), the last lights are not the e4 pawn's way back to e2, or the engine
    was asked to move (and its next reply is in the game).
    """
    assert waiting_gm.engine_waits_after_takeback is True
    assert waits == [True]
    assert lit[-1][0] == "from_to_hint"
    assert lit[-1][1][:2] == (E4.to_square, E4.from_square)
    assert requests == []
    assert waiting_gm.chess_board.move_stack == [E4]


def test_taking_back_your_own_move_too_ends_the_wait(waiting_gm, pieces, requests, waits):
    """With 1.e4 also taken back it is the human's move, and nothing waits.

    How the regression manifests: ``waits`` lacks the closing ``False``, the
    wait is still reported, or the engine is asked to move.
    """
    take_back_by_hand(waiting_gm, pieces)

    assert waiting_gm.chess_board.move_stack == []
    assert waiting_gm.engine_waits_after_takeback is False
    assert waits == [True, False]
    assert requests == []


def test_letting_the_waiting_engine_move_asks_it_for_a_move(waiting_gm, requests, lit, waits):
    """Asking the waiting engine to move plays its next reply and lights it for the human.

    How the regression manifests: ``let_waiting_engine_move`` reports False,
    the engine is not asked (``requests`` empty, 1...c5 not in the game), the
    wait is still reported, or the reply is not lit as the move to make.
    """
    assert waiting_gm.let_waiting_engine_move() is True

    assert requests == [chess.BLACK]
    assert waiting_gm.chess_board.move_stack == [E4, C5]
    assert waiting_gm.engine_waits_after_takeback is False
    assert waits == [True, False]
    assert lit[-1] == ("from_to", (C5.from_square, C5.to_square))


def test_a_correction_that_asks_the_engine_to_move_ends_the_wait(
    waiting_gm, pieces, requests, waits
):
    """Any request for the engine to move ends the wait, not only the explicit one.

    A black pawn moved by hand on the engine's turn enters correction, and
    putting it back ends the correction, which asks the engine to move. How
    the regression manifests: the engine plays (1...c5 in the game) while the
    display is still told it waits (``waits`` stays ``[True]``).
    """
    slide(waiting_gm, pieces, D5)
    slide(waiting_gm, pieces, chess.Move(D5.to_square, D5.from_square))

    assert requests == [chess.BLACK]
    assert waiting_gm.chess_board.move_stack == [E4, C5]
    assert waiting_gm.engine_waits_after_takeback is False
    assert waits == [True, False]


def test_nothing_waits_when_the_engine_is_not_waiting(make_gm, pieces, requests, waits):
    """Letting a non-waiting engine move does nothing, and a human takeback never waits.

    A guard, not a red test of the wait itself: between two humans a takeback
    leaves a human to move. How a regression manifests:
    ``let_waiting_engine_move`` reports True or asks a player to move, or the
    wait is reported.
    """
    gm = make_gm(MoveRequestRecordingPlayer(requests), MoveRequestRecordingPlayer(requests))
    play(gm, pieces, E4)
    take_back_by_hand(gm, pieces)
    requests.clear()

    assert gm.let_waiting_engine_move() is False

    assert gm.engine_waits_after_takeback is False
    assert waits == []
    assert requests == []
