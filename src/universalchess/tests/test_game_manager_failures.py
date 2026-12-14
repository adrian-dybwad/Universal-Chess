# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How GameManager handles failures around the game it runs.

A game plays with no database at all (position games disable it), so a failed
save must never stop one: every database write logs its failure with the
traceback and rolls the session back, and the game goes on. Callbacks into the
application are isolated the same way. Anything else -- the clock, the board's
own logic -- is not wrapped: a defect there raises to the caller instead of
being logged as one line at debug level.

The manager is built with a task worker that runs each post-move task at once,
so a move's database write, callback and game-end handling happen before
``submit_web_move`` returns.
"""

from types import SimpleNamespace

import pytest

pytest.importorskip("chess")

import chess

from universalchess.managers.game import game_manager as game_manager_module
from universalchess.managers.game.game_manager import GameManager
from universalchess.services.chess_clock import ChessClockService
from universalchess.state.chess_clock import reset_chess_clock
from universalchess.state.chess_game import get_chess_game, reset_chess_game
from universalchess.state.time_control import TimeControl
from universalchess.tests.log_records import records_carrying
from universalchess.tests.physical_pieces import ImmediateTaskWorker
from universalchess.utils.led import LedCallbacks

START_OCCUPANCY = bytearray([1] * 16 + [0] * 32 + [1] * 16)
FOOLS_MATE = ("f2f3", "e7e5", "g2g4", "d8h4")
SAVED_GAME_ID = 5
TIMED_CONTROL = TimeControl.fischer_minutes(5, 0)


class GameDefectError(RuntimeError):
    """Stands in for a programming error in code the manager calls."""


class RollbackError(RuntimeError):
    """Stands in for a session whose rollback fails too."""


class _FakeSession:
    """Records rollbacks; ``query`` raises ``query_error`` when one is given."""

    def __init__(self, rollback_error=None, query_error=None):
        self.rollbacks = 0
        self._rollback_error = rollback_error
        self._query_error = query_error

    def rollback(self):
        self.rollbacks += 1
        if self._rollback_error is not None:
            raise self._rollback_error

    def query(self, *_args):
        raise self._query_error


def _noop_led():
    noop = lambda *_a, **_k: None  # noqa: E731 - one stub for every LED slot
    return LedCallbacks(
        from_to=noop,
        array=noop,
        single=noop,
        off=noop,
        from_to_hint=noop,
        array_hint=noop,
        array_fast=noop,
        from_to_fast=noop,
        single_fast=noop,
    )


def _raise(error):
    def raiser(*_args, **_kwargs):
        raise error

    return raiser


@pytest.fixture
def board_stubbed(mock_controller, monkeypatch):  # noqa: ARG001 - installs the mock board controller
    """Board calls answered by a mock controller, with the start position on the squares."""
    board = game_manager_module.board
    monkeypatch.setattr(board, "ledsOff", lambda: None)
    monkeypatch.setattr(board, "beep", lambda *_a, **_k: None)
    monkeypatch.setattr(board, "getChessState", lambda: bytearray(START_OCCUPANCY))
    return board


def _manager(clock_service):
    reset_chess_game()
    manager = GameManager(
        save_to_database=False,
        task_worker=ImmediateTaskWorker(),
        clock_service=clock_service,
    )
    manager.set_led_callbacks(_noop_led())
    return manager


@pytest.fixture
def clock_service():
    reset_chess_clock()
    service = ChessClockService()
    yield service
    service.stop()


@pytest.fixture
def gm(board_stubbed, clock_service):  # noqa: ARG001 - board_stubbed patches the board module
    manager = _manager(clock_service)
    yield manager
    manager.unsubscribe_game()


def _play(manager, *moves):
    for uci in moves:
        assert manager.submit_web_move(uci), uci


def test_a_failing_move_save_is_logged_rolled_back_and_the_move_still_reported(
    gm, monkeypatch, caplog
):
    """A move whose save raises is still played and reported to the application.

    Why: the save logged one line with no traceback, and the session was rolled
    back only by a separate handler. How the regression manifests: no record
    carries the error's exc_info, no rollback, or the move callback is skipped.
    """
    defect = GameDefectError("save bug")
    session = _FakeSession()
    gm.database_session = session
    reported = []
    gm.move_callback = lambda uci, _board_after_move: reported.append(uci)
    monkeypatch.setattr(game_manager_module, "persist_move_and_maybe_create_game", _raise(defect))

    _play(gm, "e2e4")

    assert len(records_carrying(caplog, defect)) == 1
    assert session.rollbacks == 1
    assert reported == ["e2e4"]
    assert gm.game_db_id == -1


def test_a_failing_rollback_is_logged_beside_the_save_failure(gm, monkeypatch, caplog):
    """A rollback that fails after a failed save is logged too, and the move goes on.

    Why: the rollback failure was dropped with ``pass``. How the regression
    manifests: no record carries the rollback's exc_info, or it raises out of
    the move.
    """
    save_error = GameDefectError("save bug")
    rollback_error = RollbackError("connection gone")
    gm.database_session = _FakeSession(rollback_error=rollback_error)
    reported = []
    gm.move_callback = lambda uci, _board_after_move: reported.append(uci)
    monkeypatch.setattr(
        game_manager_module, "persist_move_and_maybe_create_game", _raise(save_error)
    )

    _play(gm, "e2e4")

    assert len(records_carrying(caplog, save_error)) == 1
    assert len(records_carrying(caplog, rollback_error)) == 1
    assert reported == ["e2e4"]


def test_a_failing_move_callback_is_logged_and_the_game_still_ends(gm, caplog):
    """The application's move callback raising does not skip the game-end step.

    Why: the callback is application code; its failure must not stop the
    post-move work after it, and must be recorded with where it came from.
    Fool's mate ends the game on the move whose callback fails. How the
    regression manifests: no record carries the defect's exc_info, or the
    game is not over.
    """
    defect = GameDefectError("display bug")

    def callback(uci, _board_after_move):
        if uci == FOOLS_MATE[-1]:
            raise defect

    gm.move_callback = callback

    _play(gm, *FOOLS_MATE)

    assert len(records_carrying(caplog, defect)) == 1
    assert get_chess_game().is_game_over
    assert get_chess_game().result == "0-1"


def test_a_failing_result_save_is_logged_and_the_game_still_ends(gm, monkeypatch, caplog):
    """A resignation whose result save raises still ends the game.

    Why: the result save logged one line and never rolled back, leaving the
    session failed for the next write. How the regression manifests: no record
    carries the defect's exc_info, no rollback, or the game is not over.
    """
    defect = GameDefectError("result bug")
    session = _FakeSession()
    gm.database_session = session
    gm.game_db_id = SAVED_GAME_ID
    monkeypatch.setattr(game_manager_module, "update_game_result", _raise(defect))

    gm.handle_resign(chess.WHITE)

    assert len(records_carrying(caplog, defect)) == 1
    assert session.rollbacks == 1
    assert get_chess_game().result == "0-1"
    assert get_chess_game().is_game_over


def test_a_failing_takeback_save_is_logged_and_the_move_still_taken_back(gm, monkeypatch, caplog):
    """A takeback whose database update raises still undoes the move.

    Why: the update logged one line and never rolled back. How the regression
    manifests: no record carries the defect's exc_info, no rollback, or the
    move is still on the board.
    """
    _play(gm, "e2e4", "e7e5")
    defect = GameDefectError("takeback bug")
    session = _FakeSession()
    gm.database_session = session
    monkeypatch.setattr(game_manager_module, "delete_last_move", _raise(defect))

    assert gm.takeback_to_ply(1) == 1

    assert len(records_carrying(caplog, defect)) == 1
    assert session.rollbacks == 1
    assert [m.uci() for m in gm.chess_board.move_stack] == ["e2e4"]


def test_a_failing_abandon_is_logged_rolled_back_and_keeps_the_game(gm, monkeypatch, caplog):
    """Marking a game abandoned that fails reports False and keeps its id.

    Why: the failure was a warning with no traceback and no rollback. How the
    regression manifests: no record carries the error's exc_info, no
    rollback, or the game id is dropped although the row was not marked.
    """
    monkeypatch.setattr(
        game_manager_module, "_get_models", lambda: SimpleNamespace(Game=SimpleNamespace(id=0))
    )
    defect = GameDefectError("query bug")
    session = _FakeSession(query_error=defect)
    gm.database_session = session
    gm.game_db_id = SAVED_GAME_ID

    assert gm.abandon_current_game() is False

    assert len(records_carrying(caplog, defect)) == 1
    assert session.rollbacks == 1
    assert gm.game_db_id == SAVED_GAME_ID


def test_a_failing_live_clock_save_is_logged_and_retried_on_the_next_tick(
    gm, clock_service, monkeypatch, caplog
):
    """A live-clock save that raises is an error with a traceback, and the next tick tries again.

    Why: the failure was logged at debug, so a resume could restore stale times
    with nothing in the log saying why. How the regression manifests: no record
    carries the error's exc_info, no rollback, or the second tick writes
    nothing (the in-flight flag stuck).
    """
    clock_service.configure(TIMED_CONTROL)
    defect = GameDefectError("clock save bug")
    session = _FakeSession()
    gm.database_session = session
    gm.game_db_id = SAVED_GAME_ID
    attempts = []

    def failing_update(*args):
        attempts.append(args)
        raise defect

    monkeypatch.setattr(game_manager_module, "update_live_clocks", failing_update)

    gm.persist_live_clocks()
    gm.persist_live_clocks()

    assert len(attempts) == 2
    assert len(records_carrying(caplog, defect)) == 2
    assert session.rollbacks == 2


@pytest.mark.parametrize("active", [True, False])
def test_a_failing_session_callback_is_logged_and_the_session_still_changes(gm, caplog, active):
    """The application's session callback raising leaves the session switched.

    Why: the callback is application code; its failure was one line with no
    traceback. How the regression manifests: no record carries the defect's
    exc_info, or the session flag did not change.
    """
    if not active:
        gm.set_remote_app_session(True)
    defect = GameDefectError("session bug")
    gm.on_remote_app_session = _raise(defect)

    gm.set_remote_app_session(active)

    assert len(records_carrying(caplog, defect)) == 1
    assert gm.is_remote_app_session is active


def test_a_board_gone_when_a_session_starts_still_starts_it(
    gm, board_stubbed, clock_service, monkeypatch
):
    """A serial error clearing the lights does not leave the session half applied.

    Why: clearing the lights is the first step; the session flag is already
    set, so stopping there would leave the clock running on the board. How the
    regression manifests: the OSError escapes, or the clock is not marked as
    kept by the app.
    """
    monkeypatch.setattr(board_stubbed, "ledsOff", _raise(OSError(5, "Input/output error")))

    gm.set_remote_app_session(True)

    assert gm.is_remote_app_session is True
    assert clock_service.kept_by_app is True


def test_a_failing_web_piece_event_listener_is_logged_and_gets_the_next_event(gm, caplog):
    """The listener raising on one lift/place still receives the rest of the move.

    Why: it is application code, and a move's events go out one by one. How
    the regression manifests: no record carries the defect's exc_info, or the
    place after the failing lift never arrives.
    """
    defect = GameDefectError("forwarding bug")
    received = []

    def listener(piece_event, field):
        received.append((piece_event, field))
        if len(received) == 1:
            raise defect

    gm.on_web_piece_event = listener

    _play(gm, "e2e4")

    assert len(received) == 2
    assert len(records_carrying(caplog, defect)) == 1


def test_a_failing_setup_display_handler_is_logged(gm, caplog):
    """The setup display handler raising is logged with its traceback and does not escape.

    How the regression manifests: no record carries the defect's exc_info, or
    the defect reaches the emulator that asked for the display.
    """
    defect = GameDefectError("display bug")
    gm.set_setup_display_handler(_raise(defect))

    gm.update_setup_display(active=True, fen=chess.STARTING_BOARD_FEN)

    assert len(records_carrying(caplog, defect)) == 1


class _BrokenClockService(ChessClockService):
    """A clock service whose ``set_times`` raises ``defect``."""

    defect = GameDefectError("clock bug")

    def set_times(self, *_args):
        raise self.defect


@pytest.mark.usefixtures("board_stubbed")
def test_a_defect_setting_the_remote_clock_raises():
    """A clock that raises while taking a remote snapshot is not hidden.

    Why: ``set_clock`` caught every exception and logged it at debug, so a
    defect left the e-paper clock frozen with nothing in the log. How the
    regression manifests: the call returns normally.
    """
    reset_chess_clock()
    service = _BrokenClockService()
    manager = _manager(service)
    try:
        with pytest.raises(GameDefectError) as raised:
            manager.set_clock(300, 300)
        assert raised.value is service.defect
    finally:
        manager.unsubscribe_game()
        service.stop()
