# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the board applies a web command that fails.

A web board command (set up a position, abort, new game, a web move, ...) is
applied on the main loop, where an exception that escapes ends the app. The
web's position setup reported an invalid FEN as an error, and a review page's
gap-fill reported the database failing to answer as an error, both without a
traceback; aborting a game hid any failure behind a warning.

A defect in a command is now logged with its traceback and the app keeps
running. An invalid FEN and a database that does not answer are warnings.

The game runtime and pending-work slots are replaced on ``board_app``, the way
the existing board_app tests reach them. The database is an empty in-memory
SQLite engine, so every query fails the way an unreadable database does.
"""

import logging
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

from universalchess.app import board_app
from universalchess.app.board_app import (
    _abort_current_game,
    _game,
    _handle_web_analyze_game,
    _persist_gap_fill_result,
    _process_pending_board_command,
    _start_from_position,
)
from universalchess.app.pending_work import PendingWork
from universalchess.db import models

GAME_ID = 7
INVALID_FEN = "not a fen"
WEB_MOVE = "e2e4"


class _CommandDefectError(RuntimeError):
    """Stands in for a programming error behind a web command."""


class _GameManager:
    """A game manager whose web move and abandon raise ``error``."""

    def __init__(self, error):
        self.error = error

    def submit_web_move(self, _uci):
        raise self.error

    def abandon_current_game(self):
        raise self.error


def _at_least(caplog, level) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= level]


def _warnings(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == logging.WARNING]


@pytest.fixture
def records(caplog):
    # board_app logs through the root logger.
    caplog.set_level(logging.DEBUG)
    return caplog


@pytest.fixture
def unreadable_database(monkeypatch):
    monkeypatch.setattr(models, "engine", create_engine("sqlite://"))


def _running_game(monkeypatch, error):
    protocol = SimpleNamespace(game_manager=_GameManager(error), player_manager=None)
    monkeypatch.setattr(_game, "protocol", protocol)


def test_a_web_command_defect_is_logged_and_the_app_keeps_running(monkeypatch, records):
    """A defect applying a web command is an error with a traceback, not raised.

    Why: the command runs on the main loop, which ends the app on any
    exception, so a defect in one web command restarted the board. How the
    regression manifests: the call raises, or the ERROR record has no exc_info.
    """
    error = _CommandDefectError()
    _running_game(monkeypatch, error)
    pending = PendingWork()
    pending.board_command.request({"command": "make_move", "uci": WEB_MOVE})
    monkeypatch.setattr(board_app, "_pending", pending)

    _process_pending_board_command()

    errors = _at_least(records, logging.ERROR)
    assert len(errors) == 1
    assert "make_move" in errors[0].getMessage()
    assert errors[0].exc_info[1] is error
    assert pending.board_command.take() is None


def test_a_defect_aborting_the_game_raises_to_the_command_boundary(monkeypatch):
    """A defect abandoning the running game raises.

    Why: the abandon's database write already contains its own failures, so
    what reaches the handler is a defect, which it reduced to a warning and
    went on to start the next game over. How the regression manifests: the
    call returns normally.
    """
    error = _CommandDefectError()
    _running_game(monkeypatch, error)

    with pytest.raises(_CommandDefectError):
        _abort_current_game()


def test_an_invalid_fen_is_a_warning(records):
    """A FEN that does not parse is refused with one warning.

    Why: the FEN arrives from the web or a position file, so a bad one is an
    expected input, but it was logged as an error. How the regression
    manifests: an ERROR record, or the position is reported as loaded.
    """
    loaded = _start_from_position(INVALID_FEN, "Bad position")

    assert loaded is False
    assert _at_least(records, logging.ERROR) == []
    assert [r for r in _warnings(records) if "Invalid FEN" in r.getMessage()] != []


@pytest.mark.usefixtures("unreadable_database")
def test_a_gap_fill_read_failure_is_a_warning(records):
    """A review gap-fill whose game cannot be read is one warning and no fill.

    Why: the database not answering is an outside condition, but it was logged
    as an error. How the regression manifests: an ERROR record. Going on to
    fill after the failed read would raise on the unread rows, so the call
    returning at all shows the fill was skipped.
    """
    _handle_web_analyze_game(GAME_ID)

    assert _at_least(records, logging.ERROR) == []
    warnings = _warnings(records)
    assert len(warnings) == 1
    assert str(GAME_ID) in warnings[0].getMessage()


@pytest.mark.usefixtures("unreadable_database")
def test_a_gap_fill_write_failure_is_a_warning(records):
    """A gap-fill result that cannot be written is one warning.

    Why: the database not answering is an outside condition, but it was logged
    as an error. How the regression manifests: an ERROR record, or no warning.
    """
    result = SimpleNamespace(fen="8/8/8/8/8/8/8/8 w - - 0 1", eval_score_cp=0, best_move=None)

    _persist_gap_fill_result(GAME_ID, result)

    assert _at_least(records, logging.ERROR) == []
    warnings = _warnings(records)
    assert len(warnings) == 1
    assert str(GAME_ID) in warnings[0].getMessage()
