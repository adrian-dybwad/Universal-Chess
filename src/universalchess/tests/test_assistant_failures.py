# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Hand+Brain and Hint assistants report an engine failure or a defect.

Each caught every exception. The Hand+Brain analysis thread logged one error
line and printed the traceback to stderr, where the log never sees it; the
engine's strength file failing to generate was a debug line; and the Hint
assistant reduced any failure, defect included, to a warning.

An engine that dies, does not answer, or cannot be probed is an outside
condition and is a warning. A defect in the analysis thread is logged with its
traceback, because nothing above a thread logs it; a defect computing a hint
raises to the caller.
"""

import logging
import threading
from types import SimpleNamespace

import chess
import chess.engine
import pytest

from universalchess.assistants import hand_brain
from universalchess.assistants.hand_brain import HandBrainAssistant, HandBrainConfig
from universalchess.assistants.hint import HintAssistant

# No engine by this name exists, so seeding its strength file fails the way a
# missing binary does on a board.
UNKNOWN_ENGINE = "no-such-engine-for-assistant-tests"
DEFECT = ValueError("defect in the analysis path")


class _ImmediateThread:
    """Runs the target on ``start`` so the analysis has finished when it returns."""

    def __init__(self, target, **_kwargs):
        self._target = target

    def start(self):
        self._target()


class _Handle:
    """An engine handle whose ``play`` raises ``error`` and counts its calls."""

    def __init__(self, error: Exception):
        self.error = error
        self.plays = 0
        self.path = "fake-engine"

    def configure(self, _options):
        pass

    def play(self, *_args, **_kwargs):
        self.plays += 1
        raise self.error


class _Registry:
    """Hands ``handle`` to the assistant at once instead of launching an engine."""

    def __init__(self, handle: _Handle):
        self.handle = handle

    def acquire_async(self, _path, *, on_ready, **_callbacks):
        on_ready(self.handle)

    def release(self, _handle):
        pass


class _BrokenLegalMoves(chess.Board):
    """A board whose move list raises, standing in for a defect in the hint loop."""

    @property
    def legal_moves(self):
        raise DEFECT


@pytest.fixture
def records(caplog):
    caplog.set_level(logging.DEBUG)
    return caplog


def _at_least(caplog, level) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= level]


def _warnings_naming(caplog, text: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == logging.WARNING and text in r.getMessage()]


def _started_brain(monkeypatch, tmp_path, error: Exception):
    """Start a Hand+Brain assistant whose engine raises ``error`` on every search."""
    engine = tmp_path / "engine"
    engine.write_text("")
    handle = _Handle(error)
    monkeypatch.setattr(hand_brain, "get_engine_registry", lambda: _Registry(handle))
    assistant = HandBrainAssistant(
        HandBrainConfig(engine_name=UNKNOWN_ENGINE, engine_path=str(engine))
    )
    monkeypatch.setattr(
        hand_brain, "threading", SimpleNamespace(Thread=_ImmediateThread, Lock=threading.Lock)
    )
    assert assistant.start() is True
    return assistant, handle


def test_a_strength_file_that_cannot_be_generated_is_a_warning(monkeypatch, tmp_path, records):
    """An engine that cannot be probed for its strength file is one warning.

    Why: the engine then plays at its defaults instead of the chosen strength,
    which a user would notice, but it was a debug line. How the regression
    manifests: no warning naming the engine.
    """
    _started_brain(monkeypatch, tmp_path, chess.engine.EngineTerminatedError("unused"))

    assert len(_warnings_naming(records, UNKNOWN_ENGINE)) == 1
    assert _at_least(records, logging.ERROR) == []


@pytest.mark.parametrize(
    "engine_failure",
    [chess.engine.EngineTerminatedError("engine died"), TimeoutError("no answer")],
)
def test_an_engine_failure_while_analysing_is_a_warning(
    monkeypatch, tmp_path, records, engine_failure
):
    """An engine that dies or does not answer gives no suggestion and one warning.

    Why: an engine failure is an outside condition, but it was logged as an
    error with the traceback printed to stderr. A later turn must still analyse.
    How the regression manifests: an ERROR record, no warning naming the
    failure, or a second request that never reaches the engine.
    """
    assistant, handle = _started_brain(monkeypatch, tmp_path, engine_failure)
    records.clear()

    assistant.get_suggestion(chess.Board(), chess.WHITE)
    assistant.get_suggestion(chess.Board(), chess.WHITE)

    assert handle.plays == 2
    assert _at_least(records, logging.ERROR) == []
    assert len(_warnings_naming(records, str(engine_failure))) == 2


def test_a_defect_while_analysing_is_logged_with_its_traceback(monkeypatch, tmp_path, records):
    """A defect in the analysis thread is an error carrying its traceback.

    Why: the app installs no threading.excepthook, and the traceback went to
    stderr instead of the log, so a defect could not be traced from the log.
    How the regression manifests: the ERROR record has no exc_info.
    """
    assistant, _ = _started_brain(monkeypatch, tmp_path, DEFECT)
    records.clear()

    assistant.get_suggestion(chess.Board(), chess.WHITE)

    errors = _at_least(records, logging.ERROR)
    assert len(errors) == 1
    assert errors[0].exc_info[1] is DEFECT


def _hint_from_callback(callback) -> HintAssistant:
    assistant = HintAssistant()
    assistant.set_analysis_callback(callback)
    assistant.start()
    return assistant


def test_an_engine_failure_behind_the_hint_is_no_hint_and_a_warning(records):
    """An analysis engine that dies gives no hint and one warning.

    Why: guards the narrowed handler, so an engine failure still leaves the
    player without a hint instead of raising. How the regression manifests:
    the call raises, or no warning names the failure.
    """
    failure = chess.engine.EngineTerminatedError("engine died")

    def callback(_board):
        raise failure

    assert _hint_from_callback(callback).get_suggestion(chess.Board(), chess.WHITE) is None
    assert len(_warnings_naming(records, str(failure))) == 1


def test_a_defect_behind_the_hint_raises():
    """A defect in the analysis callback reaches the caller.

    Why: it was reduced to a warning, so a broken hint read as "no hint". How
    the regression manifests: the call returns None instead of raising.
    """

    def callback(_board):
        raise DEFECT

    with pytest.raises(ValueError, match="defect"):
        _hint_from_callback(callback).get_suggestion(chess.Board(), chess.WHITE)


def test_a_defect_reading_a_predefined_hint_raises():
    """A defect matching a predefined hint against the legal moves reaches the caller.

    Why: it was reduced to a warning, so a broken puzzle hint read as an
    illegal one. How the regression manifests: the call returns None instead
    of raising.
    """
    assistant = HintAssistant()
    assistant.set_predefined_hint(chess.E2, chess.E4)
    assistant.start()

    with pytest.raises(ValueError, match="defect"):
        assistant.get_suggestion(_BrokenLegalMoves(), chess.WHITE)
