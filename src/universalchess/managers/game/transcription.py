# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The pieces following a move the game has already played.

An engine's, a remote opponent's or a connected app's move enters the game
when it is indicated; the pieces are moved after it. A ``Transcription`` is
that move seen as the steps a hand makes, read against the board's occupancy:

- a capture's destination is occupied before and after the move, so its
  landing counts only once the capturing piece has left its origin and a
  piece has been set down there;
- en passant removes the passed pawn from a square the mover never visits;
- a castle carries two pieces, the king first.

Occupancy alone pairs the changed squares nearest-first, which completes a
capture on the lift of the capturing piece and guides 0-0 as the king to f1
and the rook to g1. Everything here is pure: the caller supplies occupancy and
records placements.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import chess

if TYPE_CHECKING:
    from collections.abc import Sequence

BOARD_SQUARES = 64


@dataclass(frozen=True)
class PieceStep:
    """One piece carried from ``origin`` to ``landing``."""

    origin: int
    landing: int


@dataclass(frozen=True)
class Removal:
    """A captured piece lifted from a square no piece lands on (en passant)."""

    square: int


Step = PieceStep | Removal


def _occupancy(board: chess.Board) -> tuple[bool, ...]:
    return tuple(board.piece_at(square) is not None for square in chess.SQUARES)


def _castling_squares(before: chess.Board, move: chess.Move) -> tuple[PieceStep, PieceStep]:
    """Return the king's and the rook's steps for a castle, in standard or Chess960 encoding."""
    rank = chess.square_rank(move.from_square)
    kingside = before.is_kingside_castling(move)
    king_landing = chess.square(6 if kingside else 2, rank)
    rook_landing = chess.square(5 if kingside else 3, rank)
    rook_piece = before.piece_at(move.to_square)
    if rook_piece is not None and rook_piece.piece_type == chess.ROOK:
        rook_origin = move.to_square
    else:
        rook_origin = chess.square(7 if kingside else 0, rank)
    return PieceStep(move.from_square, king_landing), PieceStep(rook_origin, rook_landing)


def steps_for(before: chess.Board, move: chess.Move) -> tuple[Step, ...]:
    """Return the steps a hand makes for ``move`` from ``before``, in the order they are guided."""
    if before.is_castling(move):
        king, rook = _castling_squares(before, move)
        return tuple(step for step in (king, rook) if step.origin != step.landing)
    mover = PieceStep(move.from_square, move.to_square)
    if before.is_en_passant(move):
        passed = chess.square(
            chess.square_file(move.to_square), chess.square_rank(move.from_square)
        )
        return (mover, Removal(passed))
    return (mover,)


def _squares_of(steps: tuple[Step, ...]) -> frozenset[int]:
    return frozenset(
        square
        for step in steps
        for square in (
            (step.origin, step.landing) if isinstance(step, PieceStep) else (step.square,)
        )
    )


def squares_moved_by(before: chess.Board, move: chess.Move) -> frozenset[int]:
    """Return every square ``move`` takes a piece from or sets one on, from ``before``.

    A castle's rook squares and an en passant capture's square are included.
    """
    return _squares_of(steps_for(before, move))


@dataclass
class Transcription:
    """A move in the game that the pieces are still being moved to show.

    ``before`` is the game before the move. ``leading`` are steps the pieces
    still owe to ``before`` and make first: the rook of the user's castle, when
    the reply was played before the rook followed the king. ``landed`` holds
    the landings whose piece has been set down since then while its origin
    was empty; a landing that was occupied before the move is reached only
    that way.
    """

    before: chess.Board
    move: chess.Move
    leading: tuple[PieceStep, ...] = ()
    steps: tuple[Step, ...] = field(init=False)
    landed: set[int] = field(default_factory=set)

    def __post_init__(self) -> None:
        """Copy ``before``, then derive the steps and the occupancy before and after the move."""
        self.before = self.before.copy()
        self.steps = self.leading + steps_for(self.before, self.move)
        after = self.before.copy(stack=False)
        after.push(self.move)
        before_occupancy = list(_occupancy(self.before))
        for step in self.leading:
            before_occupancy[step.origin] = True
            before_occupancy[step.landing] = False
        self._before_occupancy = tuple(before_occupancy)
        self._after_occupancy = _occupancy(after)
        self._landings = frozenset(
            step.landing for step in self.steps if isinstance(step, PieceStep)
        )
        self._squares = _squares_of(self.steps)

    @property
    def squares(self) -> frozenset[int]:
        """Every square the move takes a piece from or sets one on."""
        return self._squares

    @property
    def last_landing(self) -> int:
        """Where the move's last piece lands: the rook for a castle, the mover otherwise."""
        return [step.landing for step in self.steps if isinstance(step, PieceStep)][-1]

    @property
    def after_occupancy(self) -> tuple[bool, ...]:
        """Occupancy once the move is on the board."""
        return self._after_occupancy

    def record_placement(self, square: int, occupancy: Sequence[int]) -> None:
        """Note a piece set down on ``square``; it lands a step whose origin is empty."""
        for step in self.steps:
            if not isinstance(step, PieceStep) or step.landing != square:
                continue
            if not occupancy[step.origin] or step.origin in self._landings:
                self.landed.add(square)

    def is_done(self, step: Step, occupancy: Sequence[int]) -> bool:
        """Whether ``step`` is on the board."""
        if isinstance(step, Removal):
            return not occupancy[step.square]
        if not occupancy[step.landing]:
            return False
        if self._before_occupancy[step.landing] and step.landing not in self.landed:
            return False
        return not occupancy[step.origin] or step.origin in self._landings

    def next_step(self, occupancy: Sequence[int]) -> Step | None:
        """Return the first step not yet on the board, or None when all are."""
        return next((step for step in self.steps if not self.is_done(step, occupancy)), None)

    def strays(self, occupancy: Sequence[int]) -> tuple[list[int], list[int]]:
        """Squares off the move that disagree with the game: (missing, extra).

        The move's own squares are left out: any piece of the move may be in
        the hand or set down on the way.
        """
        missing: list[int] = []
        extra: list[int] = []
        for square in range(BOARD_SQUARES):
            if square in self._squares:
                continue
            expected = self._after_occupancy[square]
            if expected and not occupancy[square]:
                missing.append(square)
            elif not expected and occupancy[square]:
                extra.append(square)
        return missing, extra

    def stray_target(self, occupancy: Sequence[int]) -> bytearray:
        """Return the game's occupancy off the move's squares and the board's on them.

        Guidance toward this moves only stray pieces, never one of the move's.
        """
        return bytearray(
            int(bool(occupancy[square]))
            if square in self._squares
            else int(self._after_occupancy[square])
            for square in range(BOARD_SQUARES)
        )

    def is_complete(self, occupancy: Sequence[int]) -> bool:
        """Whether the board shows the move: the game's occupancy, every step made."""
        if any(bool(occupancy[sq]) != self._after_occupancy[sq] for sq in range(BOARD_SQUARES)):
            return False
        return self.next_step(occupancy) is None


__all__ = ["PieceStep", "Removal", "Step", "Transcription", "steps_for"]
