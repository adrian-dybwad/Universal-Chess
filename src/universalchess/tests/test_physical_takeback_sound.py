# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Taking a move back by hand is not signalled as a mistake.

Why these tests exist
---------------------
A physical takeback starts by lifting the piece the last move landed with.
That piece belongs to the side not to move, so the lift was read as a mistake:
it played the wrong-move sound and flashed the square. When the side to move
could capture that piece, the lift passed as the start of a capture instead,
and the mistake was read at the next step, when the piece reached its origin
and formed an illegal move. Every takeback shape played the wrong-move sound
once, although each completed.

The lift now waits for the placement that follows. On the move's origin it
continues the takeback (a captured piece or the castling rook is guided back
without a sound); back where it was lifted from it changes nothing; anywhere
else it is the mistake, signalled as before. In a Lichess game no takeback is
possible, so the lift is still signalled at once.

How a regression manifests
--------------------------
``SOUND_WRONG_MOVE`` is in the beeps of a takeback, or the lift lights a
square. A guard failing instead shows the wrong placement went unsignalled, a
recapture of the last-moved piece stopped working, or a Lichess game stopped
signalling the returned piece.
"""

import chess
import pytest

from universalchess.board import board as board_module
from universalchess.players import PlayerManager
from universalchess.players.human import HumanPlayer
from universalchess.players.lichess import LichessPlayer
from universalchess.tests.physical_pieces import (
    PhysicalPieces,
    game_manager_on,
    lift,
    place,
    play,
    recording_leds,
    slide,
    take_back_by_hand,
)
from universalchess.tests.scripted_players import IndicatingEngine, MoveRequestRecordingPlayer

WRONG_MOVE = board_module.SOUND_WRONG_MOVE
E4 = chess.Move.from_uci("e2e4")
E5 = chess.Move.from_uci("e7e5")

# Each game ends with the move taken back. The recapturable capture and en
# passant leave a piece the side to move could capture, which is the case
# that signalled at the placement on the origin instead of at the lift.
TAKEBACK_GAMES = {
    "quiet move": ["e2e4"],
    "capture": ["e2e4", "f7f5", "e4f5"],
    "recapturable capture": ["e2e4", "d7d5", "e4d5"],
    "castling": ["e2e4", "e7e5", "g1f3", "b8c6", "f1c4", "f8c5", "e1g1"],
    "en passant": ["e2e4", "a7a6", "e4e5", "d7d5", "e5d6"],
}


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
def beeps():
    return []


@pytest.fixture
def requests():
    return []


@pytest.fixture
def make_gm(monkeypatch, pieces, takebacks, lit, beeps):
    """Build the GameManager for ``white`` and ``black``; players are started.

    Takebacks reach the players as ``LocalController._on_takeback`` passes them
    on.
    """
    managers = []

    def build(white, black):
        manager = game_manager_on(
            monkeypatch, pieces, takebacks=takebacks, leds=recording_leds(lit), beeps=beeps
        )
        players = PlayerManager(white, black)
        players.start()
        manager.set_player_manager(players)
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
def two_humans(make_gm, requests):
    return make_gm(MoveRequestRecordingPlayer(requests), MoveRequestRecordingPlayer(requests))


def _play_all(gm, pieces, ucis):
    for uci in ucis:
        play(gm, pieces, chess.Move.from_uci(uci))
    assert [move.uci() for move in gm.chess_board.move_stack] == ucis


@pytest.mark.parametrize("ucis", TAKEBACK_GAMES.values(), ids=TAKEBACK_GAMES.keys())
def test_taking_a_move_back_by_hand_plays_no_wrong_move_sound(
    two_humans, pieces, takebacks, beeps, ucis
):
    """Every takeback shape completes without the wrong-move sound.

    How the regression manifests: ``SOUND_WRONG_MOVE`` is among the beeps,
    at the lift for most shapes, and at the placement on the origin for the
    recapturable capture and en passant. A wrong final stack or a missing
    takeback means the takeback itself broke.
    """
    _play_all(two_humans, pieces, ucis)
    beeps.clear()

    take_back_by_hand(two_humans, pieces)

    assert WRONG_MOVE not in beeps
    assert [move.uci() for move in two_humans.chess_board.move_stack] == ucis[:-1]
    assert takebacks == [len(ucis) - 1]
    assert two_humans.correction_mode.is_active is False


def test_lifting_the_last_moved_piece_lights_and_sounds_nothing(two_humans, pieces, lit, beeps):
    """The lift that starts a takeback is as quiet as any other lift.

    How the regression manifests: the lift beeps ``SOUND_WRONG_MOVE``, lights
    the lifted square, or enters correction.
    """
    play(two_humans, pieces, E4)
    lit.clear()
    beeps.clear()

    lift(two_humans, pieces, E4.to_square)

    assert beeps == []
    assert lit == []
    assert two_humans.correction_mode.is_active is False


def test_putting_the_last_moved_piece_back_changes_nothing(
    two_humans, pieces, takebacks, beeps, requests
):
    """Lifted and put back where it stood, the piece leaves the game as it was.

    How the regression manifests: a wrong-move sound, correction left on, a
    takeback, or a move request for the side to move (which re-prompts an
    engine) after the piece is back.
    """
    play(two_humans, pieces, E4)
    beeps.clear()
    requests.clear()

    lift(two_humans, pieces, E4.to_square)
    place(two_humans, pieces, E4.to_square)

    assert beeps == []
    assert two_humans.chess_board.move_stack == [E4]
    assert takebacks == []
    assert requests == []
    assert two_humans.correction_mode.is_active is False


def test_the_last_moved_piece_placed_elsewhere_is_signalled_at_the_placement(
    two_humans, pieces, beeps
):
    """A lifted piece that goes neither back nor to its origin is still a mistake.

    The sound waits for the placement: the lift alone does not tell a
    takeback from a mistake. How the regression manifests: the sound is
    played at the lift, more than once, or not at all, or correction is not
    entered to guide the pawn back.
    """
    play(two_humans, pieces, E4)
    beeps.clear()

    lift(two_humans, pieces, E4.to_square)
    assert beeps == []
    place(two_humans, pieces, chess.E3)

    assert beeps.count(WRONG_MOVE) == 1
    assert two_humans.chess_board.move_stack == [E4]
    assert two_humans.correction_mode.is_active


def test_the_last_moved_piece_can_still_be_captured_by_lifting_it_first(two_humans, pieces, beeps):
    """Lifting the last-moved piece and then a piece to capture it is a capture.

    A guard, not a red test: it passes before and after. After 1.e4 d5 2.exd5,
    Black lifts the d5 pawn and then the queen. How a regression manifests:
    the queen's placement on d5 is not played (the stack ends at 2.exd5), or
    a wrong-move sound is played.
    """
    _play_all(two_humans, pieces, ["e2e4", "d7d5", "e4d5"])
    beeps.clear()

    lift(two_humans, pieces, chess.D5)
    slide(two_humans, pieces, chess.Move(chess.D8, chess.D5))

    assert [move.uci() for move in two_humans.chess_board.move_stack] == [
        "e2e4",
        "d7d5",
        "e4d5",
        "d8d5",
    ]
    assert WRONG_MOVE not in beeps
    assert two_humans.correction_mode.is_active is False


def test_taking_a_move_back_while_the_engine_reply_is_shown_plays_no_wrong_move_sound(
    make_gm, pieces, takebacks, beeps, requests
):
    """With the engine's reply in the game but not yet made, 1.e4 is still taken back quietly.

    The e4 pawn is not the piece the reply moves, so its lift was read as the
    wrong piece for that move. The pieces never showed 1...e5, so the e4 pawn
    back on e2 takes back both moves. How the regression manifests:
    ``SOUND_WRONG_MOVE`` at the lift, or a move left on the board.
    """
    gm = make_gm(HumanPlayer(), IndicatingEngine([E5], requests))
    play(gm, pieces, E4)
    assert gm.chess_board.move_stack == [E4, E5]
    beeps.clear()

    slide(gm, pieces, chess.Move(E4.to_square, E4.from_square))

    assert WRONG_MOVE not in beeps
    assert gm.chess_board.move_stack == []
    assert takebacks == [1, 0]
    assert gm.correction_mode.is_active is False


def test_returning_the_opponents_lichess_move_is_signalled_at_the_lift(make_gm, pieces, beeps):
    """In a Lichess game no takeback is possible, so the lift is a mistake at once.

    A guard, not a red test: it passes before and after. How a regression
    manifests: the e5 pawn's lift plays no sound and enters no correction,
    as if a takeback could follow.
    """
    gm = make_gm(HumanPlayer(), LichessPlayer())
    pieces.board.push(E4)
    pieces.board.push(E5)
    gm.apply_uci_history([E4.uci(), E5.uci()])
    beeps.clear()

    lift(gm, pieces, E5.to_square)

    assert beeps == [WRONG_MOVE]
    assert gm.correction_mode.is_active
