# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The Lichess opponent's move is handed to the game when the stream delivers it.

Why these tests exist
---------------------
The opponent's move used to wait as the Lichess seat's pending move until the
user made it on the board, so the e-paper, the web board and the clock showed
the position before it. It is now indicated to the game at once, as an
engine's move is, and correction guides the pieces after it. The game then
plays it, and ``on_move_made`` reaches the seat for a move that came from the
server.

How a regression manifests
--------------------------
``indicated`` stays empty (the move is held as pending again) or holds it more
than once; or the opponent's own move is posted back to Lichess, which rejects
it and leaves the game out of step.
"""

from unittest.mock import MagicMock

import chess

from universalchess.players.base import PlayerState
from universalchess.players.lichess import LichessPlayer

GAME_ID = "SV4MYQk0"
UNTIMED_MILLIS = 2147483647
USER_MOVE = chess.Move.from_uci("e2e4")
OPPONENT_MOVE = chess.Move.from_uci("e7e5")


def _local_white_game():
    """A started game where the board's user is White and Lichess seats Black.

    The opening ``gameFull`` has been streamed, so later updates take the live
    one-ply path. Returns the player, the moves it indicated, and the fake
    Board API client.
    """
    client = MagicMock()
    player = LichessPlayer()
    player._set_state(PlayerState.READY)  # noqa: SLF001 - a started game without the seek flow
    player.color = chess.BLACK
    player._player_is_white = True  # noqa: SLF001 - set by gameFull's players in a real game
    player._game_id = GAME_ID  # noqa: SLF001 - set when the seek is accepted
    player._client = client  # noqa: SLF001 - the Board API client, faked
    indicated = []
    player.set_indicated_move_callback(indicated.append)
    _deliver(player, {"state": {"moves": "", "wtime": UNTIMED_MILLIS, "btime": UNTIMED_MILLIS}})
    return player, indicated, client


def _stream(player, moves: str) -> None:
    """Deliver a ``gameState`` update carrying ``moves``, as the stream does."""
    _deliver(
        player,
        {"type": "gameState", "moves": moves, "wtime": UNTIMED_MILLIS, "btime": UNTIMED_MILLIS},
    )


def _deliver(player, event: dict) -> None:
    player._process_game_state(event)  # noqa: SLF001 - the stream thread's handler


def _after(*moves):
    board = chess.Board()
    for move in moves:
        board.push(move)
    return board


def _user_moves_and_opponent_replies(player):
    """The user plays 1.e4; the stream echoes it, then delivers 1...e5, one update per ply."""
    player.on_move_made(USER_MOVE, _after(USER_MOVE))
    _stream(player, USER_MOVE.uci())
    _stream(player, f"{USER_MOVE.uci()} {OPPONENT_MOVE.uci()}")


def test_the_opponents_move_is_indicated_when_the_stream_delivers_it():
    """1...e5 from Lichess reaches the game at once, before any piece moves.

    Regression: ``indicated`` is empty (the move waits for the pieces) or
    holds e7e5 twice.
    """
    player, indicated, _client = _local_white_game()

    _user_moves_and_opponent_replies(player)

    assert indicated == [OPPONENT_MOVE]


def test_the_opponents_move_is_not_posted_back_once_the_game_plays_it():
    """``on_move_made`` for 1...e5 sends nothing; only the user's 1.e4 is posted.

    Regression: ``make_move`` is called a second time, with e7e5.
    """
    player, _indicated, client = _local_white_game()
    _user_moves_and_opponent_replies(player)

    player.on_move_made(OPPONENT_MOVE, _after(USER_MOVE, OPPONENT_MOVE))

    client.board.make_move.assert_called_once_with(GAME_ID, USER_MOVE.uci())
