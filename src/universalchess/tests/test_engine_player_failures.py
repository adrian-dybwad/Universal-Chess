# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the engine player reports an engine that fails, and a defect.

Why these tests exist
---------------------
The engine player caught ``Exception`` around computing a move, judging a draw
offer, releasing its engine, and seeding the engine's strength settings. An
engine that crashed or timed out while thinking was logged as an error, like a
defect, and the defect's traceback went to standard error, outside the log. A
defect judging a draw offer accepted the draw. Strength settings that could not
be generated were logged at debug, so the engine played at full strength with
nothing above debug saying why.

An engine that fails (``EngineError``, its ``EngineTerminatedError``, or a
``TimeoutError``) is now a warning, and the player recovers as before. A
defect is logged with its traceback where the player is a boundary (the think
thread, stopping), and raises where it is not (the draw offer).
"""

import logging

import chess
import chess.engine
import pytest

from universalchess.players.base import PlayerState
from universalchess.tests.engine_fixture import (
    MOCK_ENGINE_NAME,
    FakeEngineRegistry,
    start_engine_player,
    wait_until,
)
from universalchess.tests.log_records import records_carrying

ENGINE_FAILURES = [
    pytest.param(chess.engine.EngineError("engine rejected the position"), id="engine-error"),
    pytest.param(chess.engine.EngineTerminatedError("engine process died"), id="engine-terminated"),
    pytest.param(TimeoutError("engine did not answer in time"), id="timeout"),
]


class _Handle:
    """Engine handle fake whose ``play`` and ``analyse`` raise ``failure``."""

    def __init__(self, failure: BaseException) -> None:
        self._failure = failure

    def configure(self, _options) -> None:
        """Options are irrelevant to how a failure is reported."""

    def play(self, *_args, **_kwargs):
        raise self._failure

    def analyse(self, *_args, **_kwargs):
        raise self._failure


class _RefusingRegistry(FakeEngineRegistry):
    def __init__(self, handle: object, failure: BaseException) -> None:
        super().__init__(handle)
        self._failure = failure

    def release(self, _handle) -> None:
        raise self._failure


def _engine_player_problems(caplog) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.levelno >= logging.WARNING and r.getMessage().startswith("[EnginePlayer]")
    ]


def _start(tmp_path, failure: BaseException):
    return start_engine_player(_Handle(failure), tmp_path, color=chess.WHITE)


def _request_and_wait_for_ready(player) -> None:
    """Request a move and wait for the think thread to finish.

    The request sets THINKING before the thread starts, and the thread sets
    READY only after it has logged its outcome.
    """
    player.request_move(chess.Board())
    assert wait_until(lambda: player.state == PlayerState.READY)


@pytest.mark.parametrize("failure", ENGINE_FAILURES)
def test_an_engine_that_fails_while_thinking_is_one_warning(caplog, tmp_path, failure):
    """A move the engine cannot compute is one warning; the player is ready again.

    How a regression manifests: the failure logs at error or with a
    traceback, logs nothing, is also reported as the engine returning no
    move, or leaves the player thinking.
    """
    player = _start(tmp_path, failure)
    indicated = []
    player.set_indicated_move_callback(indicated.append)
    caplog.clear()

    _request_and_wait_for_ready(player)

    assert indicated == []
    assert [r.levelname for r in _engine_player_problems(caplog)] == ["WARNING"]
    assert records_carrying(caplog, failure) == []


def test_a_defect_while_thinking_is_logged_with_its_traceback(caplog, tmp_path):
    """The think thread is a boundary: it logs the defect and the player is ready again.

    How a regression manifests: no record carries the defect (the traceback
    went to standard error), or the player stays thinking.
    """
    defect = TypeError("defect computing the move")
    player = _start(tmp_path, defect)
    indicated = []
    player.set_indicated_move_callback(indicated.append)

    _request_and_wait_for_ready(player)

    assert indicated == []
    assert len(records_carrying(caplog, defect)) == 1


@pytest.mark.parametrize("failure", ENGINE_FAILURES)
def test_a_draw_offer_the_engine_cannot_judge_is_accepted(caplog, tmp_path, failure):
    """Without an evaluation the offer is accepted, with one warning.

    How a regression manifests: the failure raises, a decline is fabricated,
    or the failure logs at error or with a traceback.
    """
    player = _start(tmp_path, failure)
    caplog.clear()

    assert player.consider_draw_offer(chess.Board()) is True

    assert [r.levelname for r in _engine_player_problems(caplog)] == ["WARNING"]
    assert records_carrying(caplog, failure) == []


def test_a_defect_judging_a_draw_offer_raises(tmp_path):
    """A defect is not read as an engine failure that accepts the draw.

    How a regression manifests: the draw is accepted, ending the game.
    """
    defect = TypeError("defect reading the evaluation")
    player = _start(tmp_path, defect)

    with pytest.raises(TypeError) as raised:
        player.consider_draw_offer(chess.Board())

    assert raised.value is defect


def test_a_defect_releasing_the_engine_is_logged_with_its_traceback(caplog, tmp_path):
    """Stopping is a teardown boundary: it logs the defect and the player is stopped.

    How a regression manifests: the defect escapes stop(), is logged without
    its traceback, or the player is left short of STOPPED.
    """
    defect = TypeError("defect releasing the engine")
    handle = object()
    player = start_engine_player(handle, tmp_path, registry=_RefusingRegistry(handle, defect))

    player.stop()

    assert player.state == PlayerState.STOPPED
    assert len(records_carrying(caplog, defect)) == 1


def test_strength_settings_that_cannot_be_generated_are_a_warning(caplog, tmp_path):
    """An engine whose strength settings cannot be generated starts at its defaults, with a warning.

    The mock engine is not one the settings generator can find to probe, which
    is the failure a missing or unlaunchable engine binary produces.

    How a regression manifests: the failure is logged at debug only, so the
    engine plays at full strength with no warning saying why, or the player
    does not start.
    """
    player = start_engine_player(object(), tmp_path)

    assert player.state == PlayerState.READY
    # The shared resolver in uci_schema logs it, so the record has no [EnginePlayer] prefix.
    warnings = [
        r
        for r in caplog.records
        if r.levelno >= logging.WARNING and MOCK_ENGINE_NAME in r.getMessage()
    ]
    assert [r.levelname for r in warnings] == ["WARNING"]
