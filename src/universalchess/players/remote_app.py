# Remote App Player
#
# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# The side a connected chess app (HIARCS over Millennium, the DGT app over
# Pegasus, a Chessnut app) plays. The app says which move it played only by
# lighting it; the human transcribes that move on the board.
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

import threading

import chess

from universalchess.board.logging import log

from .base import Player, PlayerConfig, PlayerState, PlayerType


class RemoteAppPlayer(Player):
    """A seat whose moves come from a connected chess app's lights.

    The app plays the move in its own game and lights it; the GameManager
    decodes the lights and hands the move over through :meth:`indicate_move`.
    It is then this seat's pending move, enforced like an engine's or a Lichess
    server's: transcribing it plays it, and any other move on this seat's turn
    is refused into correction. A move made before the app lit one is refused
    too, because the app has not played it.

    The first indication of a ply is kept until that ply is played. HIARCS also
    echoes the square of a lifted piece and blinks the destination of a refused
    move; read as fresh requests, those replaced the pending move while the user
    was transcribing it.

    The lights carry no promotion piece, so a lit promotion is pending without
    one and the GameManager asks the user to pick the piece the app shows.
    """

    def __init__(self, config: PlayerConfig | None = None):
        super().__init__(config or PlayerConfig(name="App"))
        self._pending_move: chess.Move | None = None
        # indicate_move runs on the Bluetooth thread, move and piece events on
        # the game threads.
        self._lock = threading.Lock()

    @property
    def player_type(self) -> PlayerType:
        """The move arrives from outside; the human transcribes it."""
        return PlayerType.REMOTE

    @property
    def pending_move(self) -> chess.Move | None:
        """The move the app lit for this ply, or None before it has lit one."""
        return self._pending_move

    def start(self) -> bool:
        """Ready at once: the app is already connected when this seat is created."""
        self._set_state(PlayerState.READY)
        return True

    def stop(self) -> None:
        """Nothing to release."""
        self._set_state(PlayerState.STOPPED)

    def indicate_move(self, move: chess.Move) -> None:
        """Take the move the app lit as this ply's pending move.

        Ignored while a move is already pending for the ply (see the class
        docstring). The pending-move callback lights it and arms the forced-move
        state, as for an engine reply.
        """
        with self._lock:
            if self._pending_move is not None:
                if move != self._pending_move:
                    log.debug(
                        f"[RemoteAppPlayer] {self.name}: ignoring {move.uci()}, "
                        f"{self._pending_move.uci()} is already pending"
                    )
                return
            self._pending_move = move
        log.info(f"[RemoteAppPlayer] {self.name} asks for {move.uci()}")
        if self._pending_move_callback:
            self._pending_move_callback(move)

    def clear_pending_move(self) -> None:
        """Forget the pending move (the app connected, or the game changed under it)."""
        with self._lock:
            self._pending_move = None
        self._lifted_squares = []

    def _on_move_formed(self, move: chess.Move) -> None:
        """Submit the pending move when the piece events transcribe it; refuse anything else."""
        pending = self._pending_move
        if pending is None:
            log.warning(f"[RemoteAppPlayer] {move.uci()} formed before {self.name} lit a move")
            self._report_error("move_mismatch")
            return
        if self._submit_if_transcribes(move, pending):
            return
        log.warning(
            f"[RemoteAppPlayer] {move.uci()} is not the {pending.uci()} {self.name} asked for"
        )
        self._report_error("move_mismatch")

    def on_pending_move_played_from_board(self) -> None:
        """Forget the lit move the game is playing from the board; see the base hook."""
        with self._lock:
            self._pending_move = None
        super().on_pending_move_played_from_board()

    def on_move_made(self, _move: chess.Move, board: chess.Board) -> None:
        """Drop the pending move once this seat is no longer to move.

        The app lights its reply as soon as it hears the user's move, which can
        be before this notice of that same move arrives. Clearing then would
        drop the reply, so a pending move survives while it is this seat's turn.
        """
        self._lifted_squares = []
        if board.turn == self._color:
            return
        with self._lock:
            self._pending_move = None

    def on_new_game(self) -> None:
        """A new game has no move pending."""
        self.clear_pending_move()

    def on_takeback(self, _board: chess.Board) -> None:
        """A takeback changes the position the pending move was lit for."""
        self.clear_pending_move()

    def get_info(self) -> dict:
        """Get information about this player."""
        info = super().get_info()
        info.update({"description": "Connected chess app"})
        return info
