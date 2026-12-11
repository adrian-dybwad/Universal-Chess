# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The moves the ``?`` hint offers for one position, best first, and which is selected.

The hint shows its best move at once from the background analysis, then one
MultiPV search supplies the next-best moves with their scores. They are listed
three to a page, and UP/DOWN move the selection. This module ranks those moves,
tracks the selection and its page, and formats a score; it has no engine or
display dependency.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    import chess
    import chess.engine

# The ``hint_multipv`` game setting: how many moves ``?`` offers. Ten is what
# Original Centaur sends at Friendly and Challenging; 1 is the single best move.
HINT_MULTIPV_MIN = 1
HINT_MULTIPV_MAX = 10
HINT_MULTIPV_DEFAULT = 10

# Search time for the MultiPV search behind the next-best moves. Every extra line
# shares the search, so ten lines on a Pi Zero 2 W need longer than the hint's
# one-line fallback search to reach a useful depth.
HINT_LINES_ANALYSIS_SECONDS = 2.0

# Moves listed per page in the board area; the fourth turns the page.
HINT_LIST_PAGE_SIZE = 3


def hint_line_count(stored: int) -> int:
    """Hold the stored ``hint_multipv`` to the range the menu offers.

    A hand-edited centaur.ini can hold any integer; above the range the board
    would search that many lines for one hint, and below it the hint would have
    no move to show.
    """
    return max(HINT_MULTIPV_MIN, min(HINT_MULTIPV_MAX, stored))


@dataclass(frozen=True)
class HintMove:
    """One move the hint offers and the search's score for it (None when unscored)."""

    move: chess.Move
    score: chess.engine.PovScore | None = None


def ranked_hint_moves(
    shown_move: chess.Move, infos: Iterable[Mapping[str, object]], line_count: int
) -> tuple[HintMove, ...]:
    """Order the hint's moves as the MultiPV search ranks them, each with its score.

    The list shows a score per row, so it follows the search's order. The move
    already on the strip and LEDs is never dropped: when the search does not
    rank it among its lines, it stays first with no score (none is invented)
    and the search's last line makes room. Lines without a principal variation
    and repeated moves are skipped, and the result holds at most ``line_count``
    moves.
    """
    ranked: list[HintMove] = []
    for info in infos:
        pv = info.get("pv")
        if not pv:
            continue
        move = pv[0]
        if all(entry.move != move for entry in ranked):
            ranked.append(HintMove(move, info.get("score")))
    ranked = ranked[:line_count]
    if all(entry.move != shown_move for entry in ranked):
        ranked = [HintMove(shown_move), *ranked[: line_count - 1]]
    return tuple(ranked)


def format_hint_score(score: chess.engine.PovScore | None, turn: chess.Color) -> str:
    """Format ``score`` for the side to move ``turn``: ``+0.31``, ``M3``, ``-M2``.

    The rows compare moves for the player who asked, so plus is good for that
    player. A missing score is "" so an unscored move is not shown as level.
    """
    if score is None:
        return ""
    relative = score.pov(turn)
    mate = relative.mate()
    if mate is not None:
        return f"M{mate}" if mate > 0 else f"-M{-mate}"
    return f"{relative.score() / 100:+.2f}"


@dataclass(frozen=True)
class HintLines:
    """The hint's moves for the position ``fen`` and the index of the selected one."""

    fen: str
    entries: tuple[HintMove, ...]
    index: int = 0

    @classmethod
    def single(cls, fen: str, best_move: chess.Move) -> HintLines:
        """Build the hint before its further moves arrive: the best move alone."""
        return cls(fen=fen, entries=(HintMove(best_move),))

    @property
    def current(self) -> chess.Move:
        """The selected move, shown on the strip and LEDs."""
        return self.entries[self.index].move

    @property
    def offers_alternatives(self) -> bool:
        """Whether there is more than one move to list and step through."""
        return len(self.entries) > 1

    @property
    def position_label(self) -> str | None:
        """``"n/N"`` for the selected move, or None for a single-move hint."""
        if not self.offers_alternatives:
            return None
        return f"{self.index + 1}/{len(self.entries)}"

    @property
    def page(self) -> tuple[HintMove, ...]:
        """The moves on the selected move's page; the last page may be short."""
        start = self.page_first_rank - 1
        return self.entries[start : start + HINT_LIST_PAGE_SIZE]

    @property
    def page_first_rank(self) -> int:
        """The 1-based rank of the page's first move."""
        return self.index - self.page_row + 1

    @property
    def page_row(self) -> int:
        """The selected move's row on its page, from 0."""
        return self.index % HINT_LIST_PAGE_SIZE

    def step(self, direction: int) -> HintLines:
        """Select the next (1) or previous (-1) move, wrapping like the move list."""
        return HintLines(
            fen=self.fen, entries=self.entries, index=(self.index + direction) % len(self.entries)
        )

    def with_engine_lines(
        self, infos: Iterable[Mapping[str, object]], line_count: int
    ) -> HintLines:
        """Rank the moves with the MultiPV search's lines, keeping the selected move selected."""
        entries = ranked_hint_moves(self.current, infos, line_count)
        index = next(i for i, entry in enumerate(entries) if entry.move == self.current)
        return HintLines(fen=self.fen, entries=entries, index=index)
