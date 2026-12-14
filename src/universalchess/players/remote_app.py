# Remote App Player
#
# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# The side a connected chess app (HIARCS over Millennium, the DGT app over
# Pegasus, a Chessnut app) plays. The app says which move it played only by
# lighting it; the game plays that move and guides the pieces to it.
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

import chess

from .base import Player, PlayerConfig, PlayerState, PlayerType


class RemoteAppPlayer(Player):
    """A seat whose moves come from a connected chess app's lights.

    The app plays the move in its own game and lights it; the GameManager
    decodes the lights and plays the move at once
    (``GameManager.indicate_app_move``), as it plays an engine's or a Lichess
    server's, and correction guides the pieces to it. A move made on the board
    for this seat is refused into correction (the base ``_on_move_formed``),
    because the app has not played it.
    """

    def __init__(self, config: PlayerConfig | None = None):
        super().__init__(config or PlayerConfig(name="App"))

    @property
    def player_type(self) -> PlayerType:
        """The move arrives from outside the board."""
        return PlayerType.REMOTE

    def start(self) -> bool:
        """Ready at once: the app is already connected when this seat is created."""
        self._set_state(PlayerState.READY)
        return True

    def stop(self) -> None:
        """Nothing to release."""
        self._set_state(PlayerState.STOPPED)

    def on_move_made(self, _move: chess.Move, _board: chess.Board) -> None:
        """Forget the squares lifted toward the move just made."""
        self._lifted_squares = []

    def on_new_game(self) -> None:
        """Forget the squares lifted in the previous game."""
        self._lifted_squares = []

    def get_info(self) -> dict:
        """Get information about this player."""
        info = super().get_info()
        info.update({"description": "Connected chess app"})
        return info
