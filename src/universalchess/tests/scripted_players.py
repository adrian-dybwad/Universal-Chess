# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Players for tests that drive a GameManager by hand.

``MoveRequestRecordingPlayer`` is a human whose move requests are logged.
``ScriptedEngine`` answers each move request with the next move of a script,
reported as a pending move the human makes on the board, as an engine's is;
``HeldReplyEngine`` reports each one only when the test says so. All log each
request's side to move to a shared list, so a test sees who was asked to move
and when.
"""

import chess

from universalchess.players.base import PlayerType
from universalchess.players.human import HumanPlayer


class MoveRequestRecordingPlayer(HumanPlayer):
    """A human whose move requests are logged, as an engine's would be acted on."""

    def __init__(self, requests: list[chess.Color]):
        super().__init__()
        self._requests = requests

    def _do_request_move(self, board: chess.Board) -> None:
        super()._do_request_move(board)
        self._requests.append(board.turn)


class ScriptedEngine(MoveRequestRecordingPlayer):
    """An engine whose replies are ``script``, one per move request.

    A request while a reply is pending is ignored, as ``EnginePlayer`` ignores
    it; playing the reply from the board or a takeback clears it, as
    ``EnginePlayer`` does. A request after the script runs out is logged and answers nothing.
    """

    def __init__(self, script: list[chess.Move], requests: list[chess.Color]):
        super().__init__(requests)
        self._script = list(script)
        self._pending: chess.Move | None = None

    @property
    def player_type(self) -> PlayerType:
        return PlayerType.ENGINE

    @property
    def pending_move(self) -> chess.Move | None:
        return self._pending

    def _do_request_move(self, board: chess.Board) -> None:
        super()._do_request_move(board)
        if self._has_reply_coming() or not self._script:
            return
        self._answer(self._script.pop(0))

    def _has_reply_coming(self) -> bool:
        return self._pending is not None

    def _answer(self, move: chess.Move) -> None:
        self._pending = move
        self._pending_move_callback(move)

    def on_pending_move_played_from_board(self) -> None:
        self._pending = None
        super().on_pending_move_played_from_board()

    def on_move_made(self, move: chess.Move, board: chess.Board) -> None:
        super().on_move_made(move, board)
        self._pending = None

    def on_takeback(self, _board: chess.Board) -> None:
        self._pending = None


class HeldReplyEngine(ScriptedEngine):
    """A ``ScriptedEngine`` that reports each reply only when ``reply`` is called.

    Stands in for an engine still thinking, or a Lichess opponent not yet
    heard from, while the user handles pieces on the board.
    """

    def __init__(self, script: list[chess.Move], requests: list[chess.Color]):
        super().__init__(script, requests)
        self._held: chess.Move | None = None

    def _has_reply_coming(self) -> bool:
        return super()._has_reply_coming() or self._held is not None

    def _answer(self, move: chess.Move) -> None:
        self._held = move

    def reply(self) -> None:
        """Report the held reply as the pending move."""
        move, self._held = self._held, None
        super()._answer(move)
