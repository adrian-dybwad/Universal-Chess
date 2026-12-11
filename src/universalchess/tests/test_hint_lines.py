# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for ranking the ``?`` hint's moves, paging them, and stepping through them.

Why these tests exist
---------------------
The hint shows the best move at once, from the background analysis, and then
lists the next-best moves from one MultiPV search, three to a page, each with
its evaluation. The two sources can disagree about the best move, the MultiPV
search can return lines without a move, and a position can have fewer legal
moves than the setting asks for. UP/DOWN then step through the result, turning
the page after the third move, and the alert strip labels the position.

How a regression manifests
--------------------------
The move on the LEDs changes when the lines arrive, the list is not in the
engine's order, a move is offered twice, the list exceeds the requested count,
a page shows the wrong moves, or an evaluation is shown from the wrong side.
"""

import chess
import chess.engine
import pytest

from universalchess.managers.hint_lines import (
    HINT_LIST_PAGE_SIZE,
    HINT_MULTIPV_MAX,
    HINT_MULTIPV_MIN,
    HintLines,
    HintMove,
    format_hint_score,
    hint_line_count,
    ranked_hint_moves,
)

START = chess.STARTING_FEN
E4 = chess.Move.from_uci("e2e4")
D4 = chess.Move.from_uci("d2d4")
NF3 = chess.Move.from_uci("g1f3")
C4 = chess.Move.from_uci("c2c4")
G3 = chess.Move.from_uci("g2g3")
B3 = chess.Move.from_uci("b2b3")
FIVE_MOVES = (E4, D4, NF3, C4, G3)


def _cp(centipawns, turn=chess.WHITE):
    """A PovScore of ``centipawns`` for ``turn``, as the engine reports it."""
    return chess.engine.PovScore(chess.engine.Cp(centipawns), turn)


def _info(move, centipawns=None):
    """An InfoDict whose principal variation starts with ``move``."""
    info = {"pv": [move]}
    if centipawns is not None:
        info["score"] = _cp(centipawns)
    return info


def _lines(moves, index=0):
    """Unscored hint lines over ``moves`` with ``index`` selected."""
    return HintLines(fen=START, entries=tuple(HintMove(move) for move in moves), index=index)


def test_ranking_follows_the_engine_order_with_each_line_score():
    """The list reads best to worst, each move beside its own evaluation.

    The list shows an evaluation per row, so a shown move kept on top above a
    better-scored one would read as out of order. Regression manifests as the
    shown move forced first, or a score attached to the wrong move.
    """
    infos = [_info(D4, 35), _info(E4, 30), _info(NF3, 20)]

    assert ranked_hint_moves(E4, infos, 3) == (
        HintMove(D4, _cp(35)),
        HintMove(E4, _cp(30)),
        HintMove(NF3, _cp(20)),
    )


def test_a_shown_move_missing_from_the_lines_stays_first_unscored():
    """The move already on the LEDs is never dropped when the lines arrive.

    The background analysis and the MultiPV search can disagree; dropping the
    shown move would move the LEDs without a key press. It has no score from
    this search, so none is invented, and the list keeps the requested count.
    Regression manifests as the LEDs' move missing from the list, a fabricated
    score on it, or one row too many.
    """
    infos = [_info(D4, 35), _info(NF3, 20), _info(C4, 15)]

    assert ranked_hint_moves(E4, infos, 3) == (
        HintMove(E4, None),
        HintMove(D4, _cp(35)),
        HintMove(NF3, _cp(20)),
    )


def test_ranking_drops_lines_without_a_move_and_repeated_moves():
    """A line that carries no principal variation offers nothing to show.

    Keeping it would raise on an empty PV or leave a hole in the list; a move
    repeated by two lines would be listed twice.
    """
    infos = [_info(E4, 30), {"score": _cp(10)}, {"pv": []}, _info(D4, 25), _info(E4, 5)]

    assert ranked_hint_moves(E4, infos, 4) == (HintMove(E4, _cp(30)), HintMove(D4, _cp(25)))


def test_ranking_never_exceeds_the_requested_count():
    """The list is capped at the setting even when the engine returns more lines."""
    infos = [_info(E4), _info(D4), _info(NF3), _info(C4)]

    assert [entry.move for entry in ranked_hint_moves(E4, infos, 3)] == [E4, D4, NF3]


def test_ranking_with_no_search_lines_is_just_the_shown_move():
    """An empty search result leaves the single best move, as before this feature."""
    assert ranked_hint_moves(E4, [], 10) == (HintMove(E4, None),)


def test_a_single_move_hint_has_no_label_and_does_not_step():
    """One move reads as the plain hint it always was.

    A label of 1/1 would be noise, and stepping must not move anywhere.
    """
    lines = HintLines.single(START, E4)

    assert lines.current == E4
    assert lines.position_label is None
    assert lines.step(1) == lines
    assert lines.step(-1) == lines


@pytest.mark.parametrize(
    ("steps", "expected_move", "expected_label"),
    [
        ([1], D4, "2/3"),
        ([1, 1], NF3, "3/3"),
        ([1, 1, 1], E4, "1/3"),
        ([-1], NF3, "3/3"),
        ([1, -1], E4, "1/3"),
    ],
    ids=["down", "down-twice", "down-wraps-to-best", "up-wraps-to-last", "down-then-up"],
)
def test_stepping_wraps_like_the_move_list(steps, expected_move, expected_label):
    """DOWN goes to the next-best move, UP back, both wrapping at the ends.

    The move list under the same keys wraps, so the hint does too. A regression
    stops at an end (the 'wraps' cases fail) or indexes past it (IndexError).
    """
    lines = _lines((E4, D4, NF3))
    for direction in steps:
        lines = lines.step(direction)

    assert lines.current == expected_move
    assert lines.position_label == expected_label
    assert lines.fen == START
    assert [entry.move for entry in lines.entries] == [E4, D4, NF3]


@pytest.mark.parametrize(
    ("index", "expected_page", "expected_first"),
    [
        (0, (E4, D4, NF3), 1),
        (2, (E4, D4, NF3), 1),
        (3, (C4, G3), 4),
        (4, (C4, G3), 4),
    ],
    ids=["first-row", "third-row-same-page", "fourth-row-turns-page", "short-last-page"],
)
def test_a_page_holds_the_three_moves_around_the_selection(index, expected_page, expected_first):
    """Rows 1-3 share a page, the fourth turns it, and a short last page is not padded.

    Regression manifests as the page turning a row early or late (the selected
    move scrolls off the visible rows) or the last page repeating earlier moves.
    """
    lines = _lines(FIVE_MOVES, index=index)

    assert tuple(entry.move for entry in lines.page) == expected_page
    assert lines.page_first_rank == expected_first
    assert lines.page_row == index % HINT_LIST_PAGE_SIZE


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (0, HINT_MULTIPV_MIN),
        (-3, HINT_MULTIPV_MIN),
        (1, 1),
        (7, 7),
        (10, 10),
        (50, HINT_MULTIPV_MAX),
    ],
)
def test_a_stored_line_count_is_held_to_the_menu_range(stored, expected):
    """A hand-edited centaur.ini cannot ask the engine for 50 lines or for none.

    The menu offers 1-10; outside it, a Pi Zero 2 W would search 50 lines for
    a hint, or a count of 0 would leave the hint with no move to show.
    """
    assert hint_line_count(stored) == expected


@pytest.mark.parametrize(
    ("infos", "expected_index"),
    [
        ([_info(E4), _info(D4), _info(NF3)], 0),
        ([_info(D4), _info(NF3), _info(E4)], 2),
        ([_info(D4), _info(NF3), _info(C4)], 0),
    ],
    ids=["shown-move-ranked-first", "shown-move-ranked-third", "shown-move-missing"],
)
def test_with_engine_lines_keeps_the_selection_on_the_shown_move(infos, expected_index):
    """The LEDs' move stays selected wherever the engine ranks it.

    Regression manifests as the selection resetting to row 1 when the shown
    move ranks lower, which moves the LEDs to another move without a key press.
    """
    lines = HintLines.single(START, E4).with_engine_lines(infos, 3)

    assert lines.fen == START
    assert lines.current == E4
    assert lines.index == expected_index


@pytest.mark.parametrize(
    ("score", "turn", "expected"),
    [
        (chess.engine.PovScore(chess.engine.Cp(31), chess.WHITE), chess.WHITE, "+0.31"),
        (chess.engine.PovScore(chess.engine.Cp(31), chess.WHITE), chess.BLACK, "-0.31"),
        (chess.engine.PovScore(chess.engine.Cp(-120), chess.BLACK), chess.BLACK, "-1.20"),
        (chess.engine.PovScore(chess.engine.Cp(0), chess.WHITE), chess.WHITE, "+0.00"),
        (chess.engine.PovScore(chess.engine.Mate(3), chess.BLACK), chess.BLACK, "M3"),
        (chess.engine.PovScore(chess.engine.Mate(-2), chess.WHITE), chess.WHITE, "-M2"),
        (None, chess.WHITE, ""),
    ],
    ids=["mover-ahead", "other-side-ahead", "black-behind", "level", "mates", "mated", "unscored"],
)
def test_a_score_reads_from_the_side_whose_hint_it_is(score, turn, expected):
    """Plus means good for the player who asked, mate in n reads Mn, and no score reads blank.

    The rows compare moves for one player, so the side to move is the natural
    view. Regression manifests as Black's hints showing White's sign, a mate
    shown as a huge centipawn number, or a missing score rendered as 0.00.
    """
    assert format_hint_score(score, turn) == expected
