# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""An opponent's capture is made on placement when its pieces were lifted before it arrived.

Why this test exists
--------------------
When the user had already lifted the two pieces (an engine still thinking, a
Lichess reply not yet heard), the arriving capture found the board short of
both, and setting the piece down on the capture square matched nothing: the
move waited until a piece was lifted and set down again. In a ChessLink game
the king sat on d1, unrecorded, while the app was sent the queen on d1 and no
king. The game now plays the capture when it arrives; the board already shows
it but for the capturing piece, so its placement completes the move.

How a regression manifests
--------------------------
``move_stack`` lacks the capture, or correction is still active after the
piece is set down.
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
    play,
)
from universalchess.tests.scripted_players import HeldIndicatingEngine

USERS_FIRST = chess.Move.from_uci("e2e4")
ENGINES_FIRST = chess.Move.from_uci("d7d5")
USERS_SECOND = chess.Move.from_uci("b1c3")
ENGINE_TAKES_ON_E4 = chess.Move.from_uci("d5e4")


@pytest.fixture
def pieces():
    return PhysicalPieces()


@pytest.fixture
def engine():
    return HeldIndicatingEngine([ENGINES_FIRST, ENGINE_TAKES_ON_E4], [])


@pytest.fixture
def gm(monkeypatch, pieces, engine):
    """1.e4 d5 2.Nc3 played; the engine's 2...dxe4 is held, not yet handed to the game."""
    manager = game_manager_on(monkeypatch, pieces, takebacks=[])
    players = PlayerManager(HumanPlayer(), engine)
    players.start()
    manager.set_player_manager(players)
    play(manager, pieces, USERS_FIRST)
    engine.reply()
    play(manager, pieces, ENGINES_FIRST)
    play(manager, pieces, USERS_SECOND)
    yield manager
    manager.unsubscribe_game()


def test_setting_the_piece_down_plays_a_capture_whose_pieces_were_lifted_first(gm, pieces, engine):
    """The user lifts the pawn on e4 and the engine's pawn on d5; then dxe4 arrives.

    Regression: dxe4 is missing from move_stack after the pawn is set on e4,
    or correction is still active.
    """
    lift(gm, pieces, ENGINE_TAKES_ON_E4.to_square)
    lift(gm, pieces, ENGINE_TAKES_ON_E4.from_square)

    engine.reply()
    assert gm.chess_board.move_stack[-1] == ENGINE_TAKES_ON_E4
    place(gm, pieces, ENGINE_TAKES_ON_E4.to_square)

    assert gm.chess_board.move_stack == [
        USERS_FIRST,
        ENGINES_FIRST,
        USERS_SECOND,
        ENGINE_TAKES_ON_E4,
    ]
    assert gm.correction_mode.is_active is False
