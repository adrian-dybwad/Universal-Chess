# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How AnalysisService reports failures queuing, searching, and stopping.

The worker is a thread loop: an engine that fails a search is an expected
condition and a warning, and the next position is still analysed. A defect
handling a result was the same warning, with no traceback; it is now logged
with its traceback by the loop. Queuing runs inside the game state's observer
dispatch, which logs a defect with its traceback, so it raises there instead of
being a warning line. A worker still searching when the service stops is
abandoned, and it must not carry on beside the worker the next start creates.
"""

import threading

import chess
import chess.engine
import pytest

from universalchess.services.analysis import WORKER_THREAD_NAME, AnalysisService
from universalchess.state.analysis import reset_analysis
from universalchess.state.chess_game import ChessGameState
from universalchess.tests.log_records import records_carrying

WAIT_SECONDS = 5.0
SHORT_STOP_TIMEOUT_SECONDS = 0.05
OPENING_SCORE_CP = 20


class _ScriptedEngine:
    """An engine handle whose searches answer with ``replies``, one per search."""

    def __init__(self, *replies):
        self._replies = list(replies)

    def full_strength_options(self):
        return {}

    def analyse(self, board, _limit, **_options):
        return self._replies.pop(0)(board)


def _scores(board):
    score = chess.engine.PovScore(chess.engine.Cp(OPENING_SCORE_CP), chess.WHITE)
    return {"score": score, "pv": [next(iter(board.legal_moves))]}


def _fails_with(error):
    def reply(_board):
        raise error

    return reply


class _DefectiveScore:
    """A score whose conversion to White's view fails with ``error``."""

    def __init__(self, error):
        self._error = error

    def white(self):
        raise self._error


def _defective_result(error):
    def reply(_board):
        return {"score": _DefectiveScore(error)}

    return reply


class _UncopyableGame(ChessGameState):
    """A game state whose board copy fails with ``error``."""

    def __init__(self, error):
        super().__init__()
        self._error = error

    def board_copy(self):
        raise self._error


@pytest.fixture
def running():
    """Start an AnalysisService on a game state; every one started is stopped."""
    reset_analysis()
    started = []

    def run(engine, game=None, **options):
        game = ChessGameState() if game is None else game
        service = AnalysisService(game_state=game, **options)
        service.set_engine_handle(engine)
        service.start()
        started.append(service)
        return service, game

    yield run
    for service in started:
        service.stop()


def _analysed_fens(service):
    """Collect each analysed FEN; the returned event is set by the first."""
    fens = []
    first = threading.Event()

    def record(result):
        fens.append(result.fen)
        first.set()

    service.on_position_analysed(record)
    return fens, first


def _problems(caplog):
    return [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]


@pytest.mark.parametrize(
    ("first_reply", "level", "traced"),
    [
        pytest.param(
            _fails_with(chess.engine.EngineTerminatedError("engine process died")),
            "WARNING",
            False,
            id="engine-failure",
        ),
        pytest.param(
            _defective_result(TypeError("defect handling the result")),
            "ERROR",
            True,
            id="defect",
        ),
    ],
)
def test_a_failed_search_is_reported_and_the_next_position_is_analysed(
    running, caplog, first_reply, level, traced
):
    """An engine failure is a warning, a defect carries its traceback, and analysis goes on.

    Why: the search and the handling of its result shared one handler that
    logged any failure as a warning with no traceback, so a defect in the
    result handling could not be traced. The engine-failure case guards that
    the narrowed handler still treats an engine that died as expected. How the
    regression manifests: the defect is a warning without its traceback, the
    engine failure becomes an error, or the second move is never analysed.
    """
    service, game = running(_ScriptedEngine(first_reply, _scores))
    fens, analysed = _analysed_fens(service)

    game.push_uci("e2e4")
    game.push_uci("e7e5")

    assert analysed.wait(WAIT_SECONDS), "the position after the failed search was not analysed"
    assert fens == [game.fen]
    problems = _problems(caplog)
    assert [r.levelname for r in problems] == [level]
    assert bool(problems[0].exc_info) is traced


def test_a_defect_queuing_a_position_raises_to_the_observer_dispatch(running, caplog):
    """A defect queuing a position is logged once with its traceback by the dispatch.

    Why: the queuing caught every exception and logged one warning line, so
    a defect in it could not be traced. How the regression manifests: no
    record carries the error, or the move is not on the board.
    """
    error = TypeError("defect copying the board")
    _service, game = running(_ScriptedEngine(), _UncopyableGame(error))

    game.push_uci("e2e4")

    assert [m.uci() for m in game.move_stack] == ["e2e4"]
    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]


def test_a_worker_abandoned_mid_search_exits_once_its_search_returns(running, caplog):
    """A worker still searching at stop is reported and exits after the next start.

    Why: stop waited a fixed time for the worker and then dropped it, and the
    next start cleared the stop flag the two workers shared, so the abandoned
    worker kept taking requests beside the new one. Every game's display
    teardown stops the service and the next game starts it. How the
    regression manifests: the abandoned worker is still alive after its search
    returns, or the stop is not reported.
    """
    entered = threading.Event()
    release = threading.Event()

    def blocked(board):
        entered.set()
        release.wait(WAIT_SECONDS)
        return _scores(board)

    existing = set(threading.enumerate())
    service, game = running(
        _ScriptedEngine(blocked), worker_stop_timeout_seconds=SHORT_STOP_TIMEOUT_SECONDS
    )
    abandoned = [
        t for t in threading.enumerate() if t.name == WORKER_THREAD_NAME and t not in existing
    ]
    game.push_uci("e2e4")
    assert entered.wait(WAIT_SECONDS), "the worker never started the search"

    service.stop()
    service.start()
    release.set()

    assert len(abandoned) == 1
    abandoned[0].join(WAIT_SECONDS)
    assert not abandoned[0].is_alive()
    stops = [r for r in caplog.records if "still searching" in r.getMessage()]
    assert [r.levelname for r in stops] == ["WARNING"]
