"""Setting up a resumed game never takes back its moves.

Why these tests exist
---------------------
Resuming a saved game replays its moves and then guides the pieces into
place. Takeback detection ran on every PLACE during that guidance, so a setup
that passed through the position before the last move popped that move: for a
saved 1.e4 e5 2.Nf3 set up one move at a time, the second to last placement
(the e5 pawn) took 2.Nf3 back. The game lost a move the player had made, and
the last setup placement (g1 to f3) was then played as a new move.

During that setup the pieces have not yet stood in the game's position, so
matching the position before the last move is a step of the setup, not an
undo. Once the pieces match, taking a move back works as before.

How a regression manifests
--------------------------
The resumed game loses its last move (the FEN is the position after 1.e4 e5)
and the takeback callback fires during setup, or a takeback after the setup
is refused.
"""

from types import SimpleNamespace

import chess
import pytest

from universalchess.app import board_app
from universalchess.managers.game.game_manager import GameManager
from universalchess.players import PlayerManager
from universalchess.players.human import HumanPlayer
from universalchess.state.chess_game import reset_chess_game
from universalchess.tests.physical_pieces import PhysicalPieces, silent_leds, slide

E4 = chess.Move.from_uci("e2e4")
E5 = chess.Move.from_uci("e7e5")
NF3 = chess.Move.from_uci("g1f3")
SAVED_MOVES = [E4, E5, NF3]
AFTER_NF3 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2"
SAVED_GAME_ID = 7


@pytest.fixture
def pieces():
    return PhysicalPieces()


@pytest.fixture
def takebacks():
    return []


@pytest.fixture
def gm(monkeypatch, pieces, takebacks):
    """A two-human GameManager whose board reads ``pieces``, wired into board_app.

    ``_start_game_mode`` is replaced because the manager is built here; the
    game has no display, controller, or saved session view. ``_is_ready``
    stands in for the running game thread and the takeback callback for the
    one ``subscribe_game`` installs, without which takeback detection is off.
    """
    reset_chess_game()
    module = "universalchess.managers.game.game_manager.board"
    monkeypatch.setattr(f"{module}.ledsOff", lambda: None)
    monkeypatch.setattr(f"{module}.beep", lambda *_a, **_k: None)
    monkeypatch.setattr(f"{module}.getChessState", pieces.occupancy)
    monkeypatch.setattr(f"{module}.getChessStateLowPriority", pieces.occupancy)
    manager = GameManager(save_to_database=False)
    manager.set_led_callbacks(silent_leds())
    manager.set_player_manager(PlayerManager(HumanPlayer(), HumanPlayer()))
    manager.takeback_callback = lambda: takebacks.append(len(manager.chess_board.move_stack))
    manager._is_ready = True  # noqa: SLF001 - the game thread's ready flag, no public setter

    game = board_app._game  # noqa: SLF001 - the running game the resume fills in
    monkeypatch.setattr(game, "protocol", SimpleNamespace(game_manager=manager))
    monkeypatch.setattr(game, "controller", None)
    monkeypatch.setattr(game, "display", None)
    monkeypatch.setattr(board_app, "_start_game_mode", lambda **_kwargs: None)
    monkeypatch.setattr(board_app, "_record_session_view", lambda *_a, **_k: None)
    yield manager
    manager.unsubscribe_game()


def _resume_saved_game():
    saved = {
        "id": SAVED_GAME_ID,
        "moves": [move.uci() for move in SAVED_MOVES],
        "fen": AFTER_NF3,
        "result": None,
    }
    return board_app._resume_game(saved)  # noqa: SLF001 - the board's resume entry point


def test_setting_up_a_resumed_game_does_not_take_back_its_last_move(gm, pieces, takebacks):
    """Setup that passes through the position before the last move keeps that move.

    The pieces stand at the opening, so the resume guides three moves; making
    them in game order puts the board in the position after 1.e4 e5 on the
    second to last placement. How the regression manifests: 2.Nf3 is popped
    there (FEN after 1.e4 e5, a takeback recorded), and the final g1-f3
    placement is played as a new move.
    """
    assert _resume_saved_game() is True
    assert gm.correction_mode.is_active

    slide(gm, pieces, E4)
    slide(gm, pieces, E5)

    assert gm.chess_board.fen() == AFTER_NF3
    assert takebacks == []
    assert gm.correction_mode.is_active

    slide(gm, pieces, NF3)

    assert gm.chess_board.move_stack == SAVED_MOVES
    assert takebacks == []
    assert gm.correction_mode.is_active is False


def test_a_resumed_game_is_taken_back_once_its_setup_is_done(gm, pieces, takebacks):
    """After the pieces reach the game, putting the last move back takes it back.

    The setup guard ends when the pieces first match the game. How the
    regression manifests: a guard left on after setup refuses the takeback, so
    2.Nf3 stays on the board (three moves, no takeback recorded).
    """
    assert _resume_saved_game() is True
    for move in SAVED_MOVES:
        slide(gm, pieces, move)
    assert gm.correction_mode.is_active is False

    slide(gm, pieces, chess.Move(NF3.to_square, NF3.from_square))

    assert gm.chess_board.move_stack == [E4, E5]
    assert takebacks == [len(SAVED_MOVES) - 1]
