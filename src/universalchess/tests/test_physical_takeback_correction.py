"""A physical takeback ends the correction its first lift began.

Why these tests exist
---------------------
Taking a move back by hand starts by lifting the piece that just moved. That
piece belongs to the side not to move, so it has no legal move, and the lift
enters correction and flashes its square. Putting it back on its origin
matches the position before the move, and the takeback pops the move. The
pieces then match the game, but the takeback only entered correction on a
mismatch and never ended a correction already running. Correction stayed on:
the next lift by the side to move was read as a misplaced piece, its square
flashed as if it had to go back, and the lift never reached the player.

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
from universalchess.players.human import HumanPlayer
from universalchess.tests.physical_pieces import (
    PhysicalPieces,
    game_manager_on,
    lift,
    place,
    recording_leds,
    slide,
)

E4 = chess.Move.from_uci("e2e4")
E4_BACK = chess.Move(E4.to_square, E4.from_square)
D4 = chess.Move.from_uci("d2d4")


class _MoveRequestRecordingPlayer(HumanPlayer):
    """A human whose move requests are logged, as an engine's would be acted on."""

    def __init__(self, requests: list[chess.Color]):
        super().__init__()
        self._requests = requests

    def _do_request_move(self, board: chess.Board) -> None:
        super()._do_request_move(board)
        self._requests.append(board.turn)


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
        _MoveRequestRecordingPlayer(requests), _MoveRequestRecordingPlayer(requests)
    )
    players.start()
    manager.set_player_manager(players)
    yield manager
    manager.unsubscribe_game()


def test_a_physical_takeback_ends_the_correction_its_first_lift_began(gm, pieces, takebacks, lit):
    """After 1.e4 is put back by hand, White's next lift starts a move.

    Lifting the e4 pawn on Black's turn enters correction; that is asserted, so
    the test reaches the state the regression leaves behind. How the
    regression manifests: correction is still active after the pop, and
    lifting d2 lights d2 as a square to put the pawn back on. The move itself
    is still accepted when d4 is placed, so the final stack is the same either
    way and only the correction state and the lift's LEDs tell them apart.
    """
    slide(gm, pieces, E4)

    lift(gm, pieces, E4.to_square)
    assert gm.correction_mode.is_active

    place(gm, pieces, E4.from_square)
    assert gm.chess_board.move_stack == []
    assert takebacks == [0]
    assert gm.correction_mode.is_active is False

    lit.clear()
    lift(gm, pieces, D4.from_square)
    assert lit == []
    assert gm.correction_mode.is_active is False

    place(gm, pieces, D4.to_square)
    assert gm.chess_board.move_stack == [D4]
    assert takebacks == [0]


def test_a_physical_takeback_does_not_ask_the_side_to_move_for_a_move(gm, pieces, requests):
    """Ending the correction does not prompt the player whose move was taken back.

    A guard on how the fix ends correction, not a red test: it passes before
    and after. Against an engine, the human takes back the engine's reply and
    then their own move, so the engine must not be asked to move in between.
    How a regression manifests: White is asked for a move when 1.e4 is popped
    (``requests`` holds ``chess.WHITE``). Black being asked after 1.e4 shows
    that requests are recorded, so an empty log after the takeback means none
    was made.
    """
    slide(gm, pieces, E4)
    assert requests == [chess.BLACK]
    requests.clear()

    slide(gm, pieces, E4_BACK)

    assert gm.chess_board.move_stack == []
    assert requests == []
