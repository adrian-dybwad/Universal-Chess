# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for LichessPlayer remote-move echo classification.

Background / why these tests exist
----------------------------------
_check_for_remote_move classifies the server's last move as either the
opponent's move (-> indicate it to the game, which plays it) or an
echo of the local player's own move (-> ignore). Classification uses move-count
parity vs the local player's colour (_player_is_white).

Previously the echo guard ran only when _player_is_white was not None, and the
"moves processed" marker was set before the guard. So when colour was not yet
known the move was both marked processed AND presented as the opponent's. That
means an echo of the local player's own move could be mis-presented as an
opponent move (prompting the player to replay a move they already made), and the
move could never be re-evaluated once colour became known.

Parity alone also cannot tell an echo from a move the same account made
somewhere else. A correspondence move played on lichess.org or the app is the
local player's colour too, so it was dropped as an echo: the board stayed one
ply behind Lichess, and the opponent's reply was lit against a position where
it was the local player's turn, so it could not be played. An own-colour ply is
an echo only when it is the move this board sent; any other is caught up.

These tests pin: (1) when colour is unknown, defer without consuming the move;
(2) the deferred move is still processed once colour is known; (3) the echo of
the move this board sent is ignored; (4) genuine opponent moves are indicated;
(5) an own-colour move this board did not send is caught up.
"""

from unittest.mock import MagicMock

import chess

from universalchess.players.base import PlayerState
from universalchess.players.lichess import LichessPlayer

GAME_ID = "SV4MYQk0"
UNTIMED_MILLIS = 2147483647


def _player_recording_indicated_moves():
    player = LichessPlayer()
    indicated = []
    player.set_indicated_move_callback(lambda m: indicated.append(m) or True)
    return player, indicated


def _local_white_game():
    """A started game where the board's user is White and Lichess seats Black.

    The opening ``gameFull`` has been streamed, as it is before any ply, so
    later updates take the live one-ply path rather than first-snapshot
    catch-up. Returns the player, the moves it indicated, the move lists it
    caught up, and the fake Board API client.
    """
    player = LichessPlayer()
    player._set_state(PlayerState.READY)
    player.color = chess.BLACK
    player._player_is_white = True
    player._game_id = GAME_ID
    player._client = MagicMock()
    indicated = []
    caught = []
    player.set_indicated_move_callback(lambda m: indicated.append(m) or True)
    player.set_history_catch_up_callback(lambda ucis: caught.append(list(ucis)))
    player._process_game_state(
        {"state": {"moves": "", "wtime": UNTIMED_MILLIS, "btime": UNTIMED_MILLIS}}
    )
    return player, indicated, caught, player._client


def _stream(player, moves: str) -> None:
    """Deliver a ``gameState`` update carrying ``moves``, as the stream does."""
    player._process_game_state(
        {"type": "gameState", "moves": moves, "wtime": UNTIMED_MILLIS, "btime": UNTIMED_MILLIS}
    )


def _play_on_board(player, ucis: str) -> None:
    """The board's user makes the last of ``ucis`` on the board, and it is sent."""
    board = chess.Board()
    for uci in ucis.split():
        board.push_uci(uci)
    player.on_move_made(board.peek(), board)


def _moves(ucis: str) -> list:
    return [chess.Move.from_uci(uci) for uci in ucis.split()]


def test_remote_move_deferred_when_color_unknown():
    """Unknown local colour must defer, not indicate a move.

    Why: without _player_is_white the move cannot be classified as opponent-vs-
    echo. Acting on it risks indicating the local player's own echoed move as
    the opponent's.

    How the regression manifests: with the old fall-through, the indicated-move
    callback fires; additionally _last_processed_moves advances so the move is
    consumed and never re-evaluated.
    """
    player, indicated = _player_recording_indicated_moves()
    player._player_is_white = None
    player._remote_moves = "e2e4"

    player._check_for_remote_move()
    assert indicated == []
    # Must NOT be consumed, so it can be re-evaluated once colour is known.
    assert player._last_processed_moves != "e2e4"


def test_deferred_move_is_processed_once_color_known():
    """A move deferred for unknown colour is not lost once colour is set.

    Why: deferral must not consume the move; when colour becomes known the same
    moves string must still indicate the opponent's move.

    How the regression manifests: if deferral had marked the move processed, this
    second call would early-return on the _last_processed_moves guard and never
    indicate the move.
    """
    player, indicated = _player_recording_indicated_moves()
    player._player_is_white = None
    player._remote_moves = "e2e4"
    player._check_for_remote_move()  # deferred

    # Local player is black, so white's first move is the opponent's move.
    player._player_is_white = False
    player._check_for_remote_move()
    assert indicated == [chess.Move.from_uci("e2e4")]
    assert player._last_processed_moves == "e2e4"


def test_echo_of_the_move_this_board_sent_is_ignored():
    """The server's echo of the move this board sent must be ignored.

    Why: the local player already made this move physically and it was sent;
    the echo must not be indicated as the opponent's move or replayed onto a
    board that already has it.

    How the regression manifests: the player's own move is indicated again
    (prompting them to replay it), or it is caught up a second time.
    """
    player, indicated, caught, client = _local_white_game()

    _play_on_board(player, "e2e3")
    _stream(player, "e2e3")

    client.board.make_move.assert_called_once_with(GAME_ID, "e2e3")
    assert indicated == []
    assert caught == []
    # Echo is still consumed so it is not reprocessed.
    assert player._last_processed_moves == "e2e3"


def test_own_colour_move_made_off_the_board_is_caught_up():
    """A local-colour move this board did not send must be applied, not dropped.

    Why: the same account can move from lichess.org or the app. That ply is
    the local player's colour, and colour parity alone called it an echo, so
    the logical board stayed at the opening while Lichess moved on.

    How the regression manifests: catch-up is empty (the ply was ignored as an
    echo), or it is indicated for a side whose turn it is not, or
    the board posts it back to Lichess.
    """
    player, indicated, caught, client = _local_white_game()

    _stream(player, "e2e3")

    assert caught == [["e2e3"]]
    assert indicated == []
    assert player._last_processed_moves == "e2e3"
    client.board.make_move.assert_not_called()


def test_opponent_reply_after_an_off_board_move_is_lit_from_the_right_position():
    """The logged game: own move made elsewhere, then the opponent's reply.

    Why: on the board this game's opponent reply, d7d6, was lit while the
    logical board still had White to move, so lifting d7 entered correction
    instead of indicating the move. The off-board e2e3 must be caught up
    first so d7d6 is a legal move from the position after it.

    How the regression manifests: catch-up is empty while d7d6 is indicated
    (the board is one ply behind Lichess), or d7d6 is caught up instead of
    indicated.
    """
    player, indicated, caught, client = _local_white_game()

    _stream(player, "e2e3")
    _stream(player, "e2e3 d7d6")

    assert caught == [["e2e3"]]
    assert indicated == _moves("d7d6")
    client.board.make_move.assert_not_called()


def test_an_echoed_move_does_not_excuse_the_same_move_made_later_off_the_board():
    """Only the ply this board sent is an echo, not a later repeat of its UCI.

    Why: a knight that goes out, back, and out again plays g1f3 twice. If the
    sent move were remembered by UCI alone and kept after its echo, the second
    g1f3, made on lichess.org, would be dropped as an echo of the first.

    Plies: g1f3 (sent from the board, echoed), g8f6 (opponent), f3g1 (made
    elsewhere), f6g8 (opponent), g1f3 (made elsewhere, same UCI as ply 1).

    How the regression manifests: the second g1f3 is missing from catch-up, so
    the board is one ply behind again from ply 5.
    """
    player, indicated, caught, client = _local_white_game()
    plies = "g1f3 g8f6 f3g1 f6g8 g1f3".split()

    _play_on_board(player, plies[0])
    for count in range(1, len(plies) + 1):
        _stream(player, " ".join(plies[:count]))

    client.board.make_move.assert_called_once_with(GAME_ID, "g1f3")
    assert caught == [["f3g1"], ["g1f3"]]
    assert indicated == _moves("g8f6 f6g8")


def test_opponent_move_is_indicated_when_color_known():
    """A genuine opponent move must be indicated to the game.

    Why: this is the core success path - the opponent's move is what the local
    player must replicate on the physical board.

    How the regression manifests: nothing is indicated, so the move is never
    played and the game stalls.
    """
    player, indicated = _player_recording_indicated_moves()
    # Local player is black; white's move is the opponent's.
    player._player_is_white = False
    player._remote_moves = "e2e4"

    player._check_for_remote_move()
    assert indicated == [chess.Move.from_uci("e2e4")]
    assert player._last_processed_moves == "e2e4"
