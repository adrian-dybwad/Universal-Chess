# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the ``?`` hint listing its next-best moves in the board area.

Why these tests exist
---------------------
The hint shows its best move at once, then one MultiPV search on the analysis
engine fetches the next-best moves. They are listed three to a page in place
of the board diagram, each with its evaluation; UP/DOWN move the selection,
turning the page after the third, and the LEDs and alert strip follow the
selected move. TICK opens the coach's tip for the selected move in the same
area, and UP/DOWN return from the tip to the list. The search and the tip land
off the key thread, so by then the player may have dismissed the hint, moved,
or selected another move. The ``hint_multipv`` game setting sets the number of
moves; 1 keeps the single move the hint always showed.

How a regression manifests
--------------------------
A setting of 1 still runs a search or shows a list, the list never appears or
covers the board after the hint is gone, the selection and LEDs disagree, late
lines reopen a dismissed hint, a late tip describes a move no longer selected,
the move-review comment is lost under the list, or an engine failure takes the
hint down.
"""

import threading
from dataclasses import dataclass, field
from types import SimpleNamespace

import chess
import chess.engine
import pytest

from universalchess.epaper.alert_widget import AlertWidget
from universalchess.epaper.coach_text import CoachTextWidget
from universalchess.epaper.hint_list import HintListRow, HintListWidget
from universalchess.managers.display import DisplayManager
from universalchess.state.chess_game import ChessGameState

E4 = chess.Move.from_uci("e2e4")
D4 = chess.Move.from_uci("d2d4")
NF3 = chess.Move.from_uci("g1f3")
C4 = chess.Move.from_uci("c2c4")
G3 = chess.Move.from_uci("g2g3")
AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
E5 = chess.Move.from_uci("e7e5")
# After 1.e4 d6, Bb5 gives check.
BISHOP_CAN_CHECK = "rnbqkbnr/ppp1pppp/3p4/8/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
BB5_CHECK = chess.Move.from_uci("f1b5")
FULL_STRENGTH = {"UCI_LimitStrength": False}
THREE_LINES = 3
FIVE_LINES = 5
LOADING = "Coaching..."
TIP = "Claim the centre."
REVIEW_COMMENT = "A solid developing move."
TICK_CUE = "TICK: Coach's tip"
# The engine's ranking for the default rig, best first, with White's scores.
RANKED = ((D4, 35), (E4, 30), (NF3, 20), (C4, 15), (G3, 5))


class LinesHandle:
    """Analysis handle returning fixed scored MultiPV lines and recording each search."""

    def __init__(self, ranked=RANKED, error=None):
        self.analyse_calls = []
        self._ranked = ranked
        self._error = error

    def full_strength_options(self):
        return FULL_STRENGTH

    def analyse(self, board, _limit, multipv=None, options=None):
        self.analyse_calls.append((board.fen(), multipv, options))
        if self._error is not None:
            raise self._error
        return [
            {"pv": [move], "score": chess.engine.PovScore(chess.engine.Cp(cp), chess.WHITE)}
            for move, cp in self._ranked[:multipv]
        ]


class QueuedRunner:
    """Holds background work until the test runs it, standing in for a thread."""

    def __init__(self):
        self.queued = []

    def __call__(self, work):
        self.queued.append(work)

    def run_all(self):
        while self.queued:
            self.queued.pop(0)()


class FakeBoardWidget:
    """The board diagram's visibility, which is all the board-area logic touches."""

    def __init__(self):
        self.visible = True

    def show(self):
        self.visible = True

    def hide(self):
        self.visible = False


@dataclass
class HintRig:
    """A DisplayManager on the hint path and the fakes around it."""

    manager: DisplayManager
    runner: QueuedRunner
    game: ChessGameState
    handle: LinesHandle | None
    review_ply: list = field(default_factory=lambda: [None])
    leds: list = field(default_factory=list)

    @property
    def board_area(self):
        """Which board-area panel is visible: board, list, tip, review, or none."""
        manager = self.manager
        coach = manager.coach_text_widget
        visible = [
            name
            for name, shown in (
                ("board", manager.chess_board_widget.visible),
                ("list", manager.hint_list_widget.visible),
                ("coach", coach.visible),
            )
            if shown
        ]
        if visible == ["coach"]:
            return "tip" if coach.header == manager._TIP_HEADER else "review"
        return "+".join(visible) or "none"


def _hint_rig(handle):
    """Build a DisplayManager with real hint widgets, ``handle`` and a queued runner.

    The constructor drives e-paper hardware, so the instance is built without it
    and only the attributes the hint path reads are populated, keeping the test
    on the real methods. The game state is real, and the manager observes it
    before the alert strip does, as in the constructor, so a move reaches the
    hint through the same observers as on the board.
    """
    manager = DisplayManager.__new__(DisplayManager)
    rig = HintRig(
        manager=manager,
        runner=QueuedRunner(),
        game=ChessGameState(),
        handle=handle,
    )

    def flash(from_sq, to_sq, _repeat):
        rig.leds.append((from_sq, to_sq))

    def ignore_updates(*_args, **_kwargs):
        return None

    manager._game_state = rig.game
    manager._notation = "uci"
    manager._show_board = True
    manager._hint_lines_lock = threading.Lock()
    manager._run_in_background = rig.runner
    manager._analysis_engine_handle = handle
    manager._observe_hint_position()
    manager.chess_board_widget = FakeBoardWidget()
    manager.hint_list_widget = HintListWidget(0, 16, 128, 128, ignore_updates)
    manager.coach_text_widget = CoachTextWidget(0, 16, 128, 128, ignore_updates)
    manager.move_list_widget = SimpleNamespace(selected_ply=lambda: rig.review_ply[0])
    manager.alert_widget = AlertWidget(
        0, 144, 128, 40, ignore_updates, game_state=rig.game, led_from_to_hint_callback=flash
    )
    return rig


@pytest.fixture
def rig():
    """The hint rig with an engine that ranks d4, e4, Nf3, c4, g3."""
    return _hint_rig(LinesHandle())


def _strip(rig):
    """The move text and label on the alert strip, or None when no hint shows."""
    widget = rig.manager.alert_widget
    if not widget.is_showing_hint():
        return None
    return widget._hint_text_value, widget._hint_position_label


def _listed(rig):
    """The list's header, rows and selected row as the widget would draw them."""
    page = rig.manager.hint_list_widget.page
    return page.header, page.rows, page.selected_row


def _show_lines(rig, line_count=THREE_LINES, *, tip_available=True):
    """Press ? on the start position with e4 as the background best move, and land the lines."""
    rig.manager.show_hint_lines(chess.Board(), E4, line_count, tip_available=tip_available)
    rig.runner.run_all()


def test_a_setting_of_one_shows_the_best_move_without_a_search_or_list(rig):
    """One move is the hint as it always was: no label, no search, no list, no stepping.

    Regression manifests as an analyse call (extra CPU for nothing), a 1/1
    label on the strip, or the board diagram replaced by a one-row list.
    """
    _show_lines(rig, 1)

    assert _strip(rig) == ("e2e4", None)
    assert rig.handle.analyse_calls == []
    assert rig.board_area == "board"
    assert rig.manager.step_hint(1) is None


def test_lines_arrive_as_a_scored_list_selecting_the_move_on_the_leds(rig):
    """The engine's three moves replace the board, in its order, with e4 still selected.

    The engine ranks d4 above the background analysis's e4, so e4 is row 2
    and stays selected: the LEDs flashed it once and must not move. Regression
    manifests as no search, a search left weakened by a reduced-Elo opponent on
    the pooled engine, the board still showing, the list re-ordered, a second
    LED flash, or the label disagreeing with the selected row.
    """
    rig.manager.show_hint_lines(chess.Board(), E4, THREE_LINES, tip_available=True)
    assert rig.board_area == "board"
    rig.runner.run_all()

    assert rig.handle.analyse_calls == [(chess.STARTING_FEN, THREE_LINES, FULL_STRENGTH)]
    assert rig.board_area == "list"
    assert _listed(rig) == (
        "Hint 1-3 of 3",
        (
            HintListRow(rank=1, move_text="d2d4", score_text="+0.35"),
            HintListRow(rank=2, move_text="e2e4", score_text="+0.30"),
            HintListRow(rank=3, move_text="g1f3", score_text="+0.20"),
        ),
        1,
    )
    assert _strip(rig) == ("e2e4", "2/3")
    assert rig.leds == [(E4.from_square, E4.to_square)]


@pytest.mark.parametrize(
    ("direction", "expected_move", "expected_row", "expected_label"),
    [(1, NF3, 2, "3/3"), (-1, D4, 0, "1/3")],
    ids=["down", "up"],
)
def test_stepping_moves_the_selection_strip_and_leds_together(
    rig, direction, expected_move, expected_row, expected_label
):
    """DOWN selects the next row and UP the previous; the strip and LEDs follow.

    Regression manifests as the inverted row, the strip and the LEDs naming
    different moves.
    """
    _show_lines(rig)

    assert rig.manager.step_hint(direction).current == expected_move

    assert _listed(rig)[2] == expected_row
    assert _strip(rig) == (expected_move.uci(), expected_label)
    assert rig.leds[-1] == (expected_move.from_square, expected_move.to_square)


def test_stepping_past_the_third_move_turns_the_page(rig):
    """The fourth move opens a page of moves four and five, and UP turns it back.

    Regression manifests as the selection leaving the visible rows, the page
    repeating the first three moves, or the header miscounting.
    """
    _show_lines(rig, FIVE_LINES)

    rig.manager.step_hint(1)
    rig.manager.step_hint(1)

    assert _listed(rig) == (
        "Hint 4-5 of 5",
        (
            HintListRow(rank=4, move_text="c2c4", score_text="+0.15"),
            HintListRow(rank=5, move_text="g2g3", score_text="+0.05"),
        ),
        0,
    )
    rig.manager.step_hint(-1)
    assert _listed(rig)[0] == "Hint 1-3 of 5"
    assert _listed(rig)[2] == 2


@pytest.mark.parametrize(("tip_available", "expected_footer"), [(True, TICK_CUE), (False, None)])
def test_the_tick_cue_shows_only_when_a_coach_can_give_a_tip(rig, tip_available, expected_footer):
    """The list names TICK only when TICK opens a coach tip.

    Regression manifests as the cue promising a tip with no coach configured.
    """
    _show_lines(rig, tip_available=tip_available)

    assert rig.manager.hint_list_widget.page.footer == expected_footer


@pytest.mark.parametrize(
    "dismiss",
    [
        lambda rig: rig.manager.hide_hint(),
        lambda rig: rig.game.push_move(E4),
    ],
    ids=["question-mark-again", "move-made"],
)
def test_dismissing_the_hint_restores_the_board_and_stops_stepping(rig, dismiss):
    """Pressing ? again or making a move removes the list with the hint.

    Regression manifests as the list covering the board after the hint is
    gone, or UP/DOWN still stepping a hint no longer on the strip.
    """
    _show_lines(rig)

    dismiss(rig)

    assert rig.board_area == "board"
    assert rig.manager.step_hint(1) is None


def test_a_move_that_gives_check_also_removes_the_list():
    """The CHECK alert replaces the hint without an alert-clear, so check clears the list too.

    The manager's observer runs before the alert strip switches to CHECK, so it
    cannot rely on the strip. Regression manifests as the list left over the
    board while CHECK shows on the strip.
    """
    rig = _hint_rig(LinesHandle(ranked=((BB5_CHECK, 50), (D4, 40), (NF3, 30))))
    rig.game.set_position(BISHOP_CAN_CHECK)
    rig.manager.show_hint_lines(rig.game.board.copy(), D4, THREE_LINES, tip_available=True)
    rig.runner.run_all()
    assert rig.board_area == "list"

    rig.game.push_move(BB5_CHECK)

    assert rig.manager.alert_widget.is_showing_hint() is False
    assert rig.board_area == "board"


def test_lines_landing_after_the_hint_was_dismissed_do_not_reopen_it(rig):
    """A dismissed hint stays dismissed.

    Regression manifests as the hint or the list popping back after the player
    pressed ? again or made a move.
    """
    rig.manager.show_hint_lines(chess.Board(), E4, THREE_LINES, tip_available=True)
    rig.manager.hide_hint()
    rig.runner.run_all()

    assert _strip(rig) is None
    assert rig.board_area == "board"
    assert rig.manager.step_hint(1) is None


def test_lines_for_a_superseded_hint_do_not_label_the_new_one(rig):
    """Lines searched for one position never attach to another position's hint.

    Regression manifests as UP/DOWN offering the previous position's moves,
    which are illegal or meaningless in the position on the board.
    """
    rig.manager.show_hint_lines(chess.Board(), E4, THREE_LINES, tip_available=True)
    stale_search = rig.runner.queued.pop(0)
    rig.game.push_move(E4)
    rig.manager.show_hint_lines(chess.Board(AFTER_E4), E5, 1, tip_available=True)
    stale_search()

    assert _strip(rig) == ("e7e5", None)
    assert rig.board_area == "board"
    assert rig.manager.step_hint(1) is None


def test_tick_opens_the_tip_for_the_selected_move_and_up_down_return_to_the_list(rig):
    """TICK shows the loading text then the tip; UP/DOWN go back without stepping.

    Regression manifests as no immediate feedback on TICK, the tip opened for
    the best move instead of the selected one, the list drawn over the tip, or
    the first UP/DOWN after the tip stepping (and moving the LEDs) instead of
    returning to the list.
    """
    _show_lines(rig)
    rig.manager.step_hint(1)

    hint = rig.manager.open_hint_tip(LOADING)

    assert hint.current == NF3
    assert rig.board_area == "tip"
    assert rig.manager.coach_text_widget.text == LOADING
    rig.manager.show_hint_tip(hint, TIP)
    assert rig.manager.coach_text_widget.text == TIP
    assert rig.manager.open_hint_tip(LOADING) is None

    leds_before = list(rig.leds)
    assert rig.manager.step_hint(1).current == NF3
    assert rig.board_area == "list"
    assert rig.leds == leds_before


def test_a_tip_landing_after_another_move_was_selected_is_dropped(rig):
    """A slow tip never describes a move other than the selected one.

    Regression manifests as the coach panel reappearing over the list with the
    remark for the move the player already stepped away from.
    """
    _show_lines(rig)
    hint = rig.manager.open_hint_tip(LOADING)
    rig.manager.step_hint(1)
    rig.manager.step_hint(1)

    rig.manager.show_hint_tip(hint, TIP)

    assert rig.board_area == "list"
    assert rig.manager.coach_text_widget.text != TIP


def test_tick_opens_no_tip_without_a_hint(rig):
    """With no hint on the strip, TICK keeps its paging and refresh meanings."""
    assert rig.manager.open_hint_tip(LOADING) is None
    assert rig.board_area == "board"


def test_the_list_covers_a_move_review_comment_and_gives_it_back(rig):
    """A hint during move review takes the board area, and dismissing it restores the comment.

    Regression manifests as the review comment drawn over the list, or the
    board diagram (instead of the comment) shown after the hint while a move
    is still selected in the move list.
    """
    rig.review_ply[0] = 3
    rig.manager.set_coach_text(REVIEW_COMMENT)
    rig.manager._sync_board_area()
    assert rig.board_area == "review"

    _show_lines(rig)
    assert rig.board_area == "list"
    rig.manager.open_hint_tip(LOADING)
    assert rig.board_area == "tip"

    rig.manager.hide_hint()

    assert rig.board_area == "review"
    assert rig.manager.coach_text_widget.text == REVIEW_COMMENT


def test_an_engine_failure_leaves_the_single_best_move():
    """A search that raises keeps the hint already on the strip, with the board.

    Regression manifests as the exception escaping the background worker and
    the strip losing the hint the player asked for.
    """
    rig = _hint_rig(LinesHandle(error=chess.engine.EngineTerminatedError("gone")))

    _show_lines(rig)

    assert _strip(rig) == ("e2e4", None)
    assert rig.board_area == "board"
    assert rig.manager.step_hint(1) is None


def test_no_engine_shows_the_best_move_and_queues_no_search():
    """Before the analysis engine loads, the hint is the best move alone.

    Regression manifests as an AttributeError on a None handle in the worker.
    """
    rig = _hint_rig(None)

    rig.manager.show_hint_lines(chess.Board(), E4, THREE_LINES, tip_available=True)

    assert rig.runner.queued == []
    assert _strip(rig) == ("e2e4", None)


def test_a_single_move_hint_replaces_the_list(rig):
    """A Hand+Brain hint (show_hint) is one move; the old list and stepping go with it.

    Regression manifests as the previous ? press's list staying over the board,
    or DOWN replacing the Hand+Brain hint with one of its moves.
    """
    _show_lines(rig)

    rig.manager.show_hint(NF3)

    assert _strip(rig) == ("g1f3", None)
    assert rig.board_area == "board"
    assert rig.manager.step_hint(1) is None
