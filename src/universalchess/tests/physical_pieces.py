"""Simulated physical board for tests that drive a GameManager by hand.

``PhysicalPieces`` holds where the pieces stand; its ``occupancy`` is what the
board's sensors report. ``game_manager_on`` builds a GameManager whose board
module reads those pieces. ``slide`` moves one piece and delivers the LIFT and
PLACE a hand makes, with occupancy updated between them as the sensors would
see it. ``silent_leds`` light nothing; ``recording_leds`` log each call.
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
) -> GameManager:
    """A GameManager whose board reads ``pieces``; events and tasks run at once.

    Each takeback appends the remaining move count to ``takebacks``. That
    callback stands in for the one ``subscribe_game`` installs, without which
    takeback detection is off, and ``_is_ready`` for the running game thread.
    The caller sets the players and unsubscribes.
    """
    reset_chess_game()
    monkeypatch.setattr(f"{GAME_MANAGER_BOARD}.ledsOff", lambda: None)
    monkeypatch.setattr(f"{GAME_MANAGER_BOARD}.beep", lambda *_a, **_k: None)
    monkeypatch.setattr(f"{GAME_MANAGER_BOARD}.getChessState", pieces.occupancy)
    monkeypatch.setattr(f"{GAME_MANAGER_BOARD}.getChessStateLowPriority", pieces.occupancy)
    manager = GameManager(save_to_database=False, task_worker=ImmediateTaskWorker())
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
    pieces.board.set_piece_at(square, pieces.held)
    gm.receive_field(PIECE_PLACE, square, None)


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
