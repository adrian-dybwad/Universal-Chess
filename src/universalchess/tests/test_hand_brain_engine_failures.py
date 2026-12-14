# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How Hand+Brain reports an engine that fails, and a defect, on each engine call.

Why these tests exist
---------------------
Every engine call caught ``Exception``. The suggestion and move threads logged
one error line and printed the traceback to standard error, outside the log,
so an engine that crashed or timed out read the same as a defect in the
player. The ``?`` hint and each per-move analysis did the same with no
traceback at all, and a defect in an analysis was skipped as if that candidate
had simply failed, so the player went on to play the first legal move.

An engine that fails (``EngineError``, its ``EngineTerminatedError``, or a
``TimeoutError``) is now one warning line, and the turn recovers as before. A
defect is logged with its traceback: the two threads are boundaries and still
recover the turn; the hint and the per-move analysis raise it.
"""

import logging

import chess
import chess.engine
import pytest

from universalchess.players.hand_brain import HandBrainConfig, HandBrainMode, HandBrainPhase
from universalchess.tests.engine_fixture import engine_binary, wait_until
from universalchess.tests.hand_brain_fixture import start_on
from universalchess.tests.log_records import records_carrying

ENGINE_FAILURES = [
    chess.engine.EngineError("engine rejected the position"),
    chess.engine.EngineTerminatedError("engine process died"),
    TimeoutError("engine did not answer in time"),
]
ENGINE_FAILURE_IDS = ["engine-error", "engine-terminated", "timeout"]

SELECT_AGAIN_STATUS = "Error - select again"
# From the start position the knights are the only pieces with more than one
# move besides the pawns: Nb1-a3, Nb1-c3, Ng1-f3, Ng1-h3.
KNIGHT_SQUARE = chess.G1
KNIGHT_MOVE_COUNT = 4
# Not a knight move, so the engine is read as having ignored root_moves and
# each knight move is analysed on its own.
NOT_A_KNIGHT_MOVE = chess.Move.from_uci("e2e4")


class _Handle:
    """Engine handle fake: ``play`` and ``analyse`` raise or answer as configured."""

    def __init__(self, *, play_failure=None, play_move=None, analyse_failure=None) -> None:
        self._play_failure = play_failure
        self._play_move = play_move
        self._analyse_failure = analyse_failure
        self.analysed = 0

    def configure(self, _options) -> None:
        """Options are irrelevant to how a failure is reported."""

    def play(self, _board, _limit, options=None, root_moves=None):  # noqa: ARG002
        if self._play_failure is not None:
            raise self._play_failure
        return chess.engine.PlayResult(self._play_move, None)

    def analyse(self, _board, _limit, **_kwargs):
        self.analysed += 1
        raise self._analyse_failure


def _player(handle: _Handle, mode: HandBrainMode, tmp_path):
    config = HandBrainConfig(
        color=chess.WHITE,
        mode=mode,
        time_limit_seconds=0.1,
        engine_name="mock_engine",
        engine_path=str(engine_binary(tmp_path)),
    )
    player = start_on(handle, config)
    statuses: list[str] = []
    player.set_status_callback(statuses.append)
    return player, statuses


def _hand_brain_problems(caplog) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.levelno >= logging.WARNING and r.getMessage().startswith("[HandBrain]")
    ]


def _select_knight(player) -> None:
    board = chess.Board()
    player.request_move(board)
    player.on_piece_event("lift", KNIGHT_SQUARE, board)
    player.on_piece_event("place", KNIGHT_SQUARE, board)


@pytest.mark.parametrize("failure", ENGINE_FAILURES, ids=ENGINE_FAILURE_IDS)
def test_a_reverse_hint_the_engine_cannot_give_is_one_warning(caplog, tmp_path, failure):
    """The ``?`` hint gives nothing when the engine fails, and says so once.

    How a regression manifests: the hint raises, logs at error or with a
    traceback, or logs nothing.
    """
    player, _statuses = _player(_Handle(play_failure=failure), HandBrainMode.REVERSE, tmp_path)

    assert player.get_hint(chess.Board()) is None

    problems = _hand_brain_problems(caplog)
    assert [r.levelname for r in problems] == ["WARNING"]
    assert records_carrying(caplog, failure) == []


def test_a_defect_computing_a_reverse_hint_raises(caplog, tmp_path):
    """A defect reaches the key-callback boundary, which logs its traceback.

    How a regression manifests: the hint returns None and the defect is one
    error line with no traceback.
    """
    defect = TypeError("defect in the hint")
    player, _statuses = _player(_Handle(play_failure=defect), HandBrainMode.REVERSE, tmp_path)

    with pytest.raises(TypeError) as raised:
        player.get_hint(chess.Board())

    assert raised.value is defect
    assert _hand_brain_problems(caplog) == []


@pytest.mark.parametrize("failure", ENGINE_FAILURES, ids=ENGINE_FAILURE_IDS)
def test_a_suggestion_the_engine_cannot_give_lets_the_human_move_any_piece(
    caplog, tmp_path, failure
):
    """NORMAL mode: without a suggestion, the human may move any piece.

    How a regression manifests: the turn stays waiting on a suggestion, or the
    failure logs at error or with a traceback.
    """
    player, _statuses = _player(_Handle(play_failure=failure), HandBrainMode.NORMAL, tmp_path)

    player.request_move(chess.Board())

    assert wait_until(lambda: player.phase == HandBrainPhase.WAITING_HUMAN_MOVE)
    assert wait_until(lambda: _hand_brain_problems(caplog) != [])
    problems = _hand_brain_problems(caplog)
    assert [r.levelname for r in problems] == ["WARNING"]
    assert records_carrying(caplog, failure) == []


def test_a_defect_computing_a_suggestion_is_logged_and_the_human_may_move(caplog, tmp_path):
    """The suggestion thread is a boundary: it logs the defect and recovers.

    How a regression manifests: no record carries the defect (the traceback
    went to standard error), or the turn stays waiting on a suggestion.
    """
    defect = TypeError("defect in the suggestion")
    player, _statuses = _player(_Handle(play_failure=defect), HandBrainMode.NORMAL, tmp_path)

    player.request_move(chess.Board())

    assert wait_until(lambda: records_carrying(caplog, defect) != [])
    assert wait_until(lambda: player.phase == HandBrainPhase.WAITING_HUMAN_MOVE)
    assert len(records_carrying(caplog, defect)) == 1


@pytest.mark.parametrize("failure", ENGINE_FAILURES, ids=ENGINE_FAILURE_IDS)
def test_a_move_the_engine_cannot_find_asks_for_another_selection(caplog, tmp_path, failure):
    """REVERSE mode: the human is asked to select a piece type again.

    How a regression manifests: the turn stays computing, or the failure logs
    at error or with a traceback.
    """
    player, statuses = _player(_Handle(play_failure=failure), HandBrainMode.REVERSE, tmp_path)

    _select_knight(player)

    assert wait_until(lambda: SELECT_AGAIN_STATUS in statuses)
    assert player.phase == HandBrainPhase.WAITING_PIECE_SELECTION
    problems = _hand_brain_problems(caplog)
    assert [r.levelname for r in problems] == ["WARNING"]
    assert records_carrying(caplog, failure) == []


def test_a_defect_finding_a_move_is_logged_and_asks_for_another_selection(caplog, tmp_path):
    """The move thread is a boundary: it logs the defect and recovers.

    How a regression manifests: no record carries the defect (the traceback
    went to standard error), or the turn stays computing.
    """
    defect = TypeError("defect finding the move")
    player, statuses = _player(_Handle(play_failure=defect), HandBrainMode.REVERSE, tmp_path)

    _select_knight(player)

    assert wait_until(lambda: SELECT_AGAIN_STATUS in statuses)
    assert player.phase == HandBrainPhase.WAITING_PIECE_SELECTION
    assert len(records_carrying(caplog, defect)) == 1


def test_candidates_the_engine_cannot_analyse_are_skipped(caplog, tmp_path):
    """Each failed analysis is one warning; the first legal move is the fallback.

    How a regression manifests: a failure stops the analysis of the remaining
    candidates, carries a traceback, or no move is offered.
    """
    failure = chess.engine.EngineError("engine rejected the position")
    handle = _Handle(play_move=NOT_A_KNIGHT_MOVE, analyse_failure=failure)
    player, _statuses = _player(handle, HandBrainMode.REVERSE, tmp_path)
    indicated = []
    player.set_indicated_move_callback(lambda move: indicated.append(move) or True)

    _select_knight(player)

    assert wait_until(lambda: indicated)
    assert len(indicated) == 1
    assert chess.Board().piece_type_at(indicated[0].from_square) == chess.KNIGHT
    assert handle.analysed == KNIGHT_MOVE_COUNT
    failed_candidates = [r for r in _hand_brain_problems(caplog) if str(failure) in r.getMessage()]
    assert [r.levelname for r in failed_candidates] == ["WARNING"] * KNIGHT_MOVE_COUNT
    assert records_carrying(caplog, failure) == []


def test_a_defect_analysing_a_candidate_is_logged_and_asks_for_another_selection(caplog, tmp_path):
    """A defect is not skipped as a failed candidate; the move thread reports it.

    How a regression manifests: the remaining candidates are analysed and the
    first legal move is offered, as if the engine had failed.
    """
    defect = TypeError("defect reading the score")
    handle = _Handle(play_move=NOT_A_KNIGHT_MOVE, analyse_failure=defect)
    player, statuses = _player(handle, HandBrainMode.REVERSE, tmp_path)
    indicated = []
    player.set_indicated_move_callback(lambda move: indicated.append(move) or True)

    _select_knight(player)

    assert wait_until(lambda: SELECT_AGAIN_STATUS in statuses)
    assert indicated == []
    assert handle.analysed == 1
    assert len(records_carrying(caplog, defect)) == 1
