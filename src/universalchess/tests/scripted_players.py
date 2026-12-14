# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Players for tests that drive a GameManager by hand.

``MoveRequestRecordingPlayer`` is a human whose move requests are logged.
``IndicatingEngine`` answers each move request with the next move of a script,
handed to the game, which plays it at once and guides the pieces after it;
``HeldIndicatingEngine`` hands each one over only when the test says so. All
log each request's side to move to a shared list, so a test sees who was asked
to move and when.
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


class IndicatingEngine(MoveRequestRecordingPlayer):
    """An engine whose replies are ``script``, one per move request, handed to the game at once.

    The game plays an indicated move as soon as it is handed over; the pieces
    follow it afterwards. A request after the script runs out is logged and
    answers nothing.
    """

    def __init__(self, script: list[chess.Move], requests: list[chess.Color]):
        super().__init__(requests)
        self._script = list(script)

    @property
    def player_type(self) -> PlayerType:
        return PlayerType.ENGINE

    def _do_request_move(self, board: chess.Board) -> None:
        super()._do_request_move(board)
        if self._script:
            self._reply(self._script.pop(0))

    def _reply(self, move: chess.Move) -> None:
        self._submit_indicated_move(move)


class HeldIndicatingEngine(IndicatingEngine):
    """An ``IndicatingEngine`` that hands each reply over only when ``reply`` is called.

    Stands in for an engine still thinking while the user handles pieces.
    """

    def __init__(self, script: list[chess.Move], requests: list[chess.Color]):
        super().__init__(script, requests)
        self._held: chess.Move | None = None

    def _reply(self, move: chess.Move) -> None:
        self._held = move

    def reply(self) -> None:
        """Hand the held reply to the game."""
        move, self._held = self._held, None
        super()._reply(move)
