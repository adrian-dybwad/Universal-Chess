"""A Lichess game is never taken back from the physical board.

Why these tests exist
---------------------
Lichess does not accept a takeback from an external board, and
``LichessPlayer.supports_takeback`` says so. The move-list menu honoured that,
but the board's own takeback detection did not: after every PLACE it popped
the last move whenever the pieces matched the position before it.

Joining a game in progress replays the server's moves and then guides the
pieces into place. Setting up 1.e4 e5 2.Nf3 one move at a time passes through
the position after 1.e4 e5, the position before the last move, so the second
to last placement popped 2.Nf3 off the local game. Lichess still had it: the
board was one ply behind the server, it was White to move locally, and the
last setup placement (g1 to f3) was read as a new move by the human.

How a regression manifests
--------------------------
The local game loses its last move (the FEN is the position after 1.e4 e5),
the takeback callback fires, or correction never asks for the piece back.
"""

import chess
import pytest

from universalchess.managers.game.game_manager import GameManager
from universalchess.players import PlayerManager
from universalchess.players.human import HumanPlayer
from universalchess.players.lichess import LichessPlayer
from universalchess.state.chess_game import reset_chess_game
from universalchess.tests.physical_pieces import PhysicalPieces, silent_leds, slide

E4 = chess.Move.from_uci("e2e4")
E5 = chess.Move.from_uci("e7e5")
NF3 = chess.Move.from_uci("g1f3")
CAUGHT_UP_HISTORY = [E4, E5, NF3]
AFTER_E4_E5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
AFTER_NF3 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"


@pytest.fixture
def pieces():
    return PhysicalPieces()


@pytest.fixture
def takebacks():
    return []


@pytest.fixture
def gm(monkeypatch, pieces, takebacks):
    """GameManager whose board module reads ``pieces``; events processed at once.

    ``_is_ready`` stands in for the running game thread, and the takeback
    callback for the one ``subscribe_game`` installs, without which takeback
    detection is off.
    """
    reset_chess_game()
    module = "universalchess.managers.game.game_manager.board"
    monkeypatch.setattr(f"{module}.ledsOff", lambda: None)
    monkeypatch.setattr(f"{module}.beep", lambda *_a, **_k: None)
    monkeypatch.setattr(f"{module}.getChessState", pieces.occupancy)
    monkeypatch.setattr(f"{module}.getChessStateLowPriority", pieces.occupancy)
    manager = GameManager(save_to_database=False)
    manager.set_led_callbacks(silent_leds())
    manager.takeback_callback = lambda: takebacks.append(len(manager.chess_board.move_stack))
    manager._is_ready = True  # noqa: SLF001 - the game thread's ready flag, no public setter
    yield manager
    manager.unsubscribe_game()


def test_setting_up_a_joined_game_does_not_take_back_its_last_move(gm, pieces, takebacks):
    """Setup that passes through the position before the last move keeps that move.

    The pieces stand at the opening and the server's 1.e4 e5 2.Nf3 is replayed,
    so correction guides three moves. Making them in game order puts the board
    in the position after 1.e4 e5 on the second to last placement. How the
    regression manifests: 2.Nf3 is popped there (FEN after 1.e4 e5, a takeback
    recorded), so the final g1-f3 placement is played as White's move instead
    of completing the setup.
    """
    gm.set_player_manager(PlayerManager(HumanPlayer(), LichessPlayer()))
    gm.apply_uci_history([move.uci() for move in CAUGHT_UP_HISTORY])
    assert gm.correction_mode.is_active

    slide(gm, pieces, E4)
    slide(gm, pieces, E5)

    assert gm.chess_board.fen() == AFTER_NF3
    assert takebacks == []
    assert gm.correction_mode.is_active

    slide(gm, pieces, NF3)

    assert gm.chess_board.move_stack == CAUGHT_UP_HISTORY
    assert takebacks == []
    assert gm.correction_mode.is_active is False


def test_returning_the_opponents_lichess_move_asks_for_it_back(gm, pieces, takebacks):
    """Pieces put back to the position before Lichess's move do not undo it.

    The board is in step with 1.e4 e5, the last move came from Lichess, and the
    human slides the e5 pawn back to e7. How the regression manifests: 1...e5
    is popped (FEN after 1.e4, a takeback recorded) while the server still has
    it, instead of correction asking for the pawn back on e5.
    """
    gm.set_player_manager(PlayerManager(HumanPlayer(), LichessPlayer()))
    pieces.board.push(E4)
    pieces.board.push(E5)
    gm.apply_uci_history([E4.uci(), E5.uci()])
    assert gm.correction_mode.is_active is False

    slide(gm, pieces, chess.Move(E5.to_square, E5.from_square))

    assert gm.chess_board.fen() == AFTER_E4_E5
    assert takebacks == []
    assert gm.correction_mode.is_active


def test_a_local_game_is_still_taken_back_from_the_board(gm, pieces, takebacks):
    """Between two humans, putting the pieces back still takes the move back.

    A guard on the scope of the fix, not a red test: it passes before and after.
    How a regression manifests: a check that refuses every physical takeback
    leaves 1.e4 on the board (one move, no takeback recorded).
    """
    gm.set_player_manager(PlayerManager(HumanPlayer(), HumanPlayer()))

    slide(gm, pieces, E4)
    assert gm.chess_board.move_stack == [E4]

    slide(gm, pieces, chess.Move(E4.to_square, E4.from_square))

    assert gm.chess_board.move_stack == []
    assert takebacks == [0]
