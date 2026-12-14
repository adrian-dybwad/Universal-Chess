# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Simulated physical board for tests that drive a GameManager by hand.

``PhysicalPieces`` holds where the pieces stand; its ``occupancy`` is what the
board's sensors report. ``game_manager_on`` builds a GameManager whose board
module reads those pieces. ``slide`` moves one piece and delivers the LIFT and
PLACE a hand makes, with occupancy updated between them as the sensors would
see it; ``lift``, ``place`` and ``drop`` are its single steps. ``play`` and
``take_back_by_hand`` make or undo a whole move the way a hand does.
``silent_leds`` light nothing; ``recording_leds`` log each call.
"""

from collections.abc import Callable

import chess
import pytest

from universalchess.board.piece_events import PIECE_LIFT, PIECE_PLACE
from universalchess.managers.game.game_manager import GameManager
from universalchess.state.chess_game import reset_chess_game
from universalchess.utils.led import LedCallbacks

GAME_MANAGER_BOARD = "universalchess.managers.game.game_manager.board"


class PhysicalPieces:
    """Where the physical pieces stand; occupancy is what the board reports.

    ``held`` is the piece in the hand between a ``lift`` and its ``place``.
    """

    def __init__(self):
        self.board = chess.Board()
        self.held: chess.Piece | None = None

    def occupancy(self):
        return bytearray(1 if self.board.piece_at(sq) else 0 for sq in chess.SQUARES)


class ImmediateTaskWorker:
    """Runs each submitted task at once, on the caller's thread.

    Post-move work (the physical board check) then finishes before the next
    event, as it does on a board where a hand is far slower than the worker.
    On the real worker thread it races the next event a test sends.
    """

    def start(self):
        pass

    def submit(self, task):
        task()


def game_manager_on(
    monkeypatch: pytest.MonkeyPatch,
    pieces: PhysicalPieces,
    *,
    takebacks: list[int],
    leds: LedCallbacks | None = None,
    beeps: list[int] | None = None,
    **manager_options,
) -> GameManager:
    """A GameManager whose board reads ``pieces``; events and tasks run at once.

    Each takeback appends the remaining move count to ``takebacks``. That
    callback stands in for the one ``subscribe_game`` installs, without which
    takeback detection is off, and ``_is_ready`` for the running game thread.
    Each beep's sound is appended to ``beeps`` when one is given.
    ``manager_options`` go to the GameManager as keyword arguments. The caller
    sets the players and unsubscribes.
    """
    reset_chess_game()
    monkeypatch.setattr(f"{GAME_MANAGER_BOARD}.ledsOff", lambda: None)
    beep_log = beeps if beeps is not None else []
    monkeypatch.setattr(
        f"{GAME_MANAGER_BOARD}.beep", lambda sound, *_a, **_k: beep_log.append(sound)
    )
    monkeypatch.setattr(f"{GAME_MANAGER_BOARD}.getChessState", pieces.occupancy)
    monkeypatch.setattr(f"{GAME_MANAGER_BOARD}.getChessStateLowPriority", pieces.occupancy)
    manager = GameManager(
        save_to_database=False, task_worker=ImmediateTaskWorker(), **manager_options
    )
    manager.set_led_callbacks(leds if leds is not None else silent_leds())
    manager.takeback_callback = lambda: takebacks.append(len(manager.chess_board.move_stack))
    manager._is_ready = True  # noqa: SLF001 - the game thread's ready flag, no public setter
    return manager


def slide(gm, pieces, move):
    """Lift the piece on ``move.from_square`` and put it on ``move.to_square``."""
    lift(gm, pieces, move.from_square)
    place(gm, pieces, move.to_square)


def lift(gm, pieces, square):
    """Lift the piece on ``square``; it is held until ``place``."""
    pieces.held = pieces.board.remove_piece_at(square)
    gm.receive_field(PIECE_LIFT, square, None)


def place(gm, pieces, square):
    """Put the held piece on ``square``."""
    drop(gm, pieces, square, pieces.held)


def drop(gm, pieces, square, piece):
    """Put ``piece`` from off the board on ``square``, such as a captured piece returned."""
    pieces.board.set_piece_at(square, piece)
    gm.receive_field(PIECE_PLACE, square, None)


def play(gm, pieces, move):
    """Make ``move`` by hand: a captured piece is lifted first, a castle's rook follows the king.

    The capture and the rook are read from where the pieces stand, not from
    the game, which already holds a move indicated by an engine or app before
    a hand makes it. Castling is the standard king-two-files move.
    """
    captured_square = _square_emptied_by_capture(pieces.board, move)
    rook_move = _standard_castling_rook_move(pieces.board, move)
    if captured_square is not None:
        lift(gm, pieces, captured_square)
    slide(gm, pieces, move)
    if rook_move is not None:
        slide(gm, pieces, rook_move)


def take_back_by_hand(gm, pieces):
    """Undo the last move by hand: each piece slides back, then a captured piece is returned."""
    before = gm.chess_board.copy()
    move = before.pop()
    captured_square = _captured_square(before, move)
    captured_piece = before.piece_at(captured_square) if captured_square is not None else None
    rook_move = _castling_rook_move(before, move)
    slide(gm, pieces, chess.Move(move.to_square, move.from_square))
    if rook_move is not None:
        slide(gm, pieces, chess.Move(rook_move.to_square, rook_move.from_square))
    if captured_piece is not None:
        drop(gm, pieces, captured_square, captured_piece)


def _captured_square(board, move):
    if board.is_en_passant(move):
        return chess.square(chess.square_file(move.to_square), chess.square_rank(move.from_square))
    return move.to_square if board.is_capture(move) else None


def _castling_rook_move(board, move):
    if not board.is_castling(move):
        return None
    return _rook_move_for_king_on(move)


def _square_emptied_by_capture(placement, move):
    """The square ``move`` captures on, read from placement: its destination, or en passant."""
    if placement.piece_at(move.to_square) is not None:
        return move.to_square
    mover = placement.piece_at(move.from_square)
    crosses_files = chess.square_file(move.from_square) != chess.square_file(move.to_square)
    if mover is not None and mover.piece_type == chess.PAWN and crosses_files:
        return chess.square(chess.square_file(move.to_square), chess.square_rank(move.from_square))
    return None


def _standard_castling_rook_move(placement, move):
    """The rook's move when ``move`` is a king moving two files, from piece placement alone."""
    mover = placement.piece_at(move.from_square)
    if mover is None or mover.piece_type != chess.KING:
        return None
    if abs(chess.square_file(move.from_square) - chess.square_file(move.to_square)) != 2:
        return None
    return _rook_move_for_king_on(move)


def _rook_move_for_king_on(castle):
    rank = chess.square_rank(castle.from_square)
    if chess.square_file(castle.to_square) > chess.square_file(castle.from_square):
        return chess.Move(chess.square(7, rank), chess.square(5, rank))
    return chess.Move(chess.square(0, rank), chess.square(3, rank))


def _led_callbacks(light: Callable[[str], Callable[..., None]]) -> LedCallbacks:
    return LedCallbacks(
        from_to=light("from_to"),
        array=light("array"),
        single=light("single"),
        off=light("off"),
        from_to_hint=light("from_to_hint"),
        array_hint=light("array_hint"),
        array_fast=light("array_fast"),
        from_to_fast=light("from_to_fast"),
        single_fast=light("single_fast"),
    )


def silent_leds() -> LedCallbacks:
    def light_nothing(_name):
        return lambda *_args, **_kwargs: None

    return _led_callbacks(light_nothing)


def recording_leds(lit: list[tuple[str, tuple]]) -> LedCallbacks:
    """LED callbacks that append ``(name, args)`` to ``lit`` for every call."""

    def record(name):
        return lambda *args, **_kwargs: lit.append((name, args))

    return _led_callbacks(record)
