# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Original Centaur handoff reports a launch or shim failure.

The handoff releases the board and panel, runs the Centaur binary, and then
restarts Universal Chess. In direct mode nothing restarts the service if the
launch raises, so the launch must report every failure and return. It logged
any failure as one error line with no traceback. The translate launch logged a
display shim that cannot be built as an error, though it is an outside
condition the board explains on its splash.

A binary that cannot be started (``OSError``) and a shim that cannot be built
are warnings; any other launch failure is logged with its traceback. Each launch
failure still goes to the Event Log.
"""

import logging

import pytest

from universalchess.app.board_app import _run_centaur_binary, _run_centaur_translate
from universalchess.services.centaur_display import shim_builder
from universalchess.services.centaur_display.shim_builder import ShimBuildError
from universalchess.tests.centaur_translate_fixture import fake_translate_handoff

LAUNCH_FAILED = -1
MISSING_BINARY = "definitely-not-a-centaur-binary"
SHIM_FAILURE = "gcc not found"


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
def event_log(monkeypatch, tmp_path):
    """Point the Event Log, and centaur.log beside it, at a temp directory."""
    path = tmp_path / "events.log"
    monkeypatch.setenv("UC_EVENT_LOG_PATH", str(path))
    return path


def test_a_binary_that_cannot_start_is_a_warning(event_log, tmp_path, records):
    """A Centaur binary the OS cannot start is one warning and an Event Log entry.

    Why: a missing or non-executable binary is an outside condition, but it was
    logged as an error. How the regression manifests: an ERROR record, no
    warning naming the command, or nothing in the Event Log.
    """
    code = _run_centaur_binary([str(tmp_path / MISSING_BINARY)], cwd=tmp_path)

    assert code == LAUNCH_FAILED
    assert _at_least(records, logging.ERROR) == []
    warnings = _warnings(records)
    assert len(warnings) == 1
    assert MISSING_BINARY in warnings[0].getMessage()
    assert "failed to launch" in event_log.read_text()


def test_a_launch_defect_is_logged_with_its_traceback_and_returns(event_log, tmp_path, records):
    """A defect launching Centaur is an error with a traceback, and the launch returns.

    Why: in direct mode a raise skips the restart and leaves the board dead, so
    the launch must return, but the defect was one error line with no
    traceback. How the regression manifests: the call raises, or the ERROR
    record has no exc_info.
    """
    code = _run_centaur_binary(None, cwd=tmp_path)

    assert code == LAUNCH_FAILED
    errors = _at_least(records, logging.ERROR)
    assert len(errors) == 1
    assert isinstance(errors[0].exc_info[1], TypeError)
    assert "failed to launch" in event_log.read_text()


def test_a_shim_that_cannot_be_built_is_a_warning(monkeypatch, records):
    """A display shim that cannot be built stops the launch with one warning.

    Why: the build fails for outside reasons (no compiler, no source), which
    the board explains on its splash, but it was logged as an error. How the
    regression manifests: an ERROR record, or the launch goes ahead (the
    handoff receives arguments).
    """
    _, _, handoff_kwargs = fake_translate_handoff(monkeypatch)

    def no_shim():
        raise ShimBuildError(SHIM_FAILURE)

    monkeypatch.setattr(shim_builder, "ensure_display_shim", no_shim)

    _run_centaur_translate()

    assert handoff_kwargs == {}
    assert _at_least(records, logging.ERROR) == []
    assert [r for r in _warnings(records) if SHIM_FAILURE in r.getMessage()] != []
