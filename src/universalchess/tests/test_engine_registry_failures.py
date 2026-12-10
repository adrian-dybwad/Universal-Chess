# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the engine registry handles engines that fail to launch, to quit, or in a callback.

A launch the engine refuses (a missing or non-executable binary, a crash during
the handshake) is a classified ``EngineLoadError``; a defect launching raises
as itself. The async loader hands the consumer the real error, and logs a
defect in the consumer's ``on_ready`` with its traceback. Quitting an engine
that is already gone is logged at debug; any other failure quitting is logged
with its traceback and does not stop the others from being quit.

``popen_uci`` is replaced with a fake that returns ``_Engine`` objects or raises.
"""

import errno
import logging
import threading

import chess.engine
import pytest

from universalchess.services import engine_registry
from universalchess.services.engine_registry import (
    LOAD_FAILURE_BINARY_MISSING,
    LOAD_FAILURE_CRASHED_AT_STARTUP,
    EngineLoadError,
    EngineRegistry,
)
from universalchess.tests.log_records import records_carrying

ENGINE_PATH = "/opt/engines/stockfish"
OTHER_ENGINE_PATH = "/opt/engines/ethereal"
CALLBACK_WAIT_SECONDS = 5.0


class _Engine:
    """An engine process whose ``quit`` raises ``quit_error`` when one is set."""

    def __init__(self):
        self.quit_error: BaseException | None = None
        self.quits = 0

    def quit(self):
        self.quits += 1
        if self.quit_error is not None:
            raise self.quit_error


class _Launcher:
    """``popen_uci``: raises the next queued error, else returns a new ``_Engine``."""

    def __init__(self):
        self.errors: list[BaseException] = []
        self.engines: list[_Engine] = []

    def __call__(self, _path, timeout=None):
        del timeout
        if self.errors:
            raise self.errors.pop(0)
        engine = _Engine()
        self.engines.append(engine)
        return engine


@pytest.fixture
def launcher(monkeypatch):
    built = _Launcher()
    monkeypatch.setattr(engine_registry.chess.engine.SimpleEngine, "popen_uci", built)
    return built


@pytest.fixture
def registry(launcher):
    del launcher
    return EngineRegistry()


class _Outcome:
    """What an async load handed its consumer."""

    def __init__(self, ready_error=None):
        self._ready_error = ready_error
        self.handles = []
        self.errors = []
        self.done = threading.Event()

    def on_ready(self, handle):
        self.handles.append(handle)
        if self._ready_error is not None:
            raise self._ready_error
        self.done.set()

    def on_error(self, error):
        self.errors.append(error)
        self.done.set()

    def wait(self):
        assert self.done.wait(CALLBACK_WAIT_SECONDS)


def _engine_errors(caplog):
    return [r for r in caplog.records if r.levelname == "ERROR"]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        pytest.param(
            FileNotFoundError(errno.ENOENT, "No such file or directory"),
            LOAD_FAILURE_BINARY_MISSING,
            id="binary-missing",
        ),
        pytest.param(
            chess.engine.EngineTerminatedError("engine process died unexpectedly"),
            LOAD_FAILURE_CRASHED_AT_STARTUP,
            id="crashed-at-startup",
        ),
    ],
)
def test_a_launch_the_engine_refuses_is_a_classified_load_error(
    registry, launcher, caplog, error, reason
):
    """A launch failure raises EngineLoadError with its reason, logged once without a traceback.

    Why: the handler was narrowed from every exception to the errors a launch
    raises; this guards that those are still classified and reported. How a
    regression manifests: the original error escapes, the reason code is
    wrong, or the failure is not logged exactly once as an error.
    """
    launcher.errors.append(error)

    with pytest.raises(EngineLoadError) as raised:
        registry.acquire_or_raise(ENGINE_PATH)

    assert raised.value.reason_code == reason
    assert len(_engine_errors(caplog)) == 1
    assert [r for r in caplog.records if r.exc_info] == []


def test_a_defect_launching_an_engine_raises_and_frees_the_engine_for_the_next_load(
    registry, launcher
):
    """A defect during launch raises as itself, and the next acquire loads the engine.

    Why: the handler turned every exception into a load failure, so a defect
    read as a broken engine ("launch_failed") and its traceback was lost. How
    a regression manifests: EngineLoadError is raised instead of the defect,
    or the next acquire waits on a load that never finishes.
    """
    launcher.errors.append(TypeError("defect building the engine command"))

    with pytest.raises(TypeError):
        registry.acquire_or_raise(ENGINE_PATH)

    assert registry.acquire_or_raise(ENGINE_PATH).engine is launcher.engines[0]


def test_a_defect_launching_a_dedicated_engine_raises(registry, launcher):
    """A defect launching a dedicated engine raises instead of returning None.

    Why: the handler caught every exception and returned None, the same as an
    engine that will not start. How a regression manifests: None is returned.
    """
    launcher.errors.append(TypeError("defect building the engine command"))

    with pytest.raises(TypeError):
        registry.acquire_dedicated(ENGINE_PATH)


def test_an_async_load_the_engine_refuses_hands_the_consumer_the_load_error(registry, launcher):
    """A failed async load passes the classified EngineLoadError to on_error.

    Why: on_error received a new, unclassified Exception, so the consumer
    lost the reason the engine would not start. How a regression manifests:
    the error passed is not the EngineLoadError, or carries the wrong reason.
    """
    launcher.errors.append(FileNotFoundError(errno.ENOENT, "No such file or directory"))
    outcome = _Outcome()

    registry.acquire_async(ENGINE_PATH, on_ready=outcome.on_ready, on_error=outcome.on_error)
    outcome.wait()

    assert outcome.handles == []
    assert [type(e) for e in outcome.errors] == [EngineLoadError]
    assert outcome.errors[0].reason_code == LOAD_FAILURE_BINARY_MISSING


def test_a_defect_in_on_ready_is_logged_and_the_engine_released(registry, caplog):
    """An on_ready that raises is logged with its traceback and released, and reaches on_error.

    Why: the failure was one error line with no traceback. How a regression
    manifests: no record carries the error, the engine stays referenced, or
    on_error does not receive the error.
    """
    error = ValueError("consumer rejected an engine option")
    outcome = _Outcome(ready_error=error)

    registry.acquire_async(ENGINE_PATH, on_ready=outcome.on_ready, on_error=outcome.on_error)
    outcome.wait()

    assert outcome.errors == [error]
    assert len(records_carrying(caplog, error)) == 1
    assert list(registry.get_loaded_engines().values()) == [0]


def test_a_defect_in_an_async_load_is_logged_and_reaches_the_consumer(registry, launcher, caplog):
    """A defect launching in the async loader is logged with its traceback and passed to on_error.

    Why: it was logged as one error line and replaced by an unclassified
    Exception, so neither the log nor the consumer saw the defect. How a
    regression manifests: no record carries the error, or on_error receives
    another error.
    """
    error = TypeError("defect building the engine command")
    launcher.errors.append(error)
    outcome = _Outcome()

    registry.acquire_async(ENGINE_PATH, on_ready=outcome.on_ready, on_error=outcome.on_error)
    outcome.wait()

    assert outcome.errors == [error]
    assert len(records_carrying(caplog, error)) == 1


def test_evicting_an_engine_that_already_died_is_logged_at_debug(registry, caplog):
    """Quitting an engine whose process is gone is a debug line, and it is still evicted.

    Why: the handler was narrowed to the error a dead engine raises; this
    guards that it is still quiet. How a regression manifests: the error
    escapes, the engine stays pooled, or a warning or error is logged.
    """
    handle = registry.acquire_or_raise(ENGINE_PATH)
    handle.engine.quit_error = chess.engine.EngineTerminatedError("engine event loop dead")
    registry.release(handle)

    assert registry.evict_unused() == 1
    assert registry.get_loaded_engines() == {}
    assert [r for r in caplog.records if r.levelno > logging.INFO] == []


def test_a_defect_quitting_an_engine_at_shutdown_is_logged_and_the_rest_are_quit(
    registry, launcher, caplog
):
    """A quit that fails with a defect is logged with its traceback; shutdown quits the rest.

    Why: it was a debug line with no traceback. How a regression manifests:
    no record carries the error, shutdown raises, or the other engines are
    not quit.
    """
    error = RuntimeError("Event loop is closed")
    registry.acquire_or_raise(ENGINE_PATH).engine.quit_error = error
    registry.acquire_or_raise(OTHER_ENGINE_PATH)
    registry.acquire_dedicated(ENGINE_PATH)

    registry.shutdown()

    assert [engine.quits for engine in launcher.engines] == [1, 1, 1]
    assert len(records_carrying(caplog, error)) == 1
    assert registry.get_loaded_engines() == {}
