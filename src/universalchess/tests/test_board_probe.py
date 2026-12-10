# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The board probe in tools/dev-tools reports a failed board call with its traceback.

The probe is a debugging tool: when a board call fails, the traceback is the
information the developer ran it for. These tests load the probe with a fake
board module, so no serial port is opened.
"""

import importlib.util
import logging
import sys
import types
from pathlib import Path

import pytest

import universalchess.board as board_package

PROBE_PATH = Path(__file__).resolve().parents[3] / "tools" / "dev-tools" / "probes" / "board.py"
SERIAL_FAILURE = "serial port vanished"
SNAPSHOT_REPLY = b"\x00"


def _fake_board() -> types.ModuleType:
    """Return a board module whose calls are recorded in ``calls``.

    Naming a call in ``failures`` makes it raise that exception.
    """
    fake = types.ModuleType("universalchess.board.board")
    fake.calls = []
    fake.failures = {}

    def recorded(name, result=None):
        def call(*args):
            fake.calls.append((name, *args))
            if name in fake.failures:
                raise fake.failures[name]
            return result

        return call

    fake.led = recorded("led")
    fake.ledsOff = recorded("ledsOff")
    fake.getChessState = recorded("getChessState", [])
    fake.printChessState = lambda *_state: None
    fake.getBoardState = list
    fake.get_controller = object
    fake.sendCommand = lambda *_command: SNAPSHOT_REPLY
    return fake


@pytest.fixture
def probe(monkeypatch):
    """Load the probe against a fresh fake board; return ``(module, fake_board)``."""
    fake = _fake_board()
    monkeypatch.setitem(sys.modules, "universalchess.board.board", fake)
    monkeypatch.setattr(board_package, "board", fake, raising=False)
    spec = importlib.util.spec_from_file_location("board_probe_under_test", PROBE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, fake


def _run_session(monkeypatch, module, lines):
    replies = iter([*lines, "q"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(replies))
    module.interactive_mode()


def test_a_failed_command_is_logged_with_its_traceback_and_the_session_continues(
    probe, monkeypatch, caplog
):
    """A board error in the session is logged with its exception; the next command runs.

    Why: each command caught every exception and printed only its message, so the
    traceback a developer runs the probe for was discarded. How the regression
    manifests: no ERROR record carrying the OSError, or the session stops and the
    following ``state`` command never reaches the board.
    """
    module, fake = probe
    fake.failures["led"] = OSError(SERIAL_FAILURE)

    with caplog.at_level(logging.ERROR):
        _run_session(monkeypatch, module, ["led 3", "state"])

    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1
    assert isinstance(errors[0].exc_info[1], OSError)
    assert "led 3" in errors[0].getMessage()
    assert fake.calls == [("led", 3, 5), ("getChessState",)]


def test_a_board_value_error_is_not_reported_as_bad_input(probe, monkeypatch, caplog, capsys):
    """A ValueError raised by the board is a board failure, not a typing mistake.

    Why: the board call sat inside the ``except ValueError`` meant for parsing the
    square, so a board ValueError printed "must be integers". How the regression
    manifests: that message is printed and no ERROR record is logged.
    """
    module, fake = probe
    fake.failures["led"] = ValueError(SERIAL_FAILURE)

    with caplog.at_level(logging.ERROR):
        _run_session(monkeypatch, module, ["led 3"])

    assert "must be integers" not in capsys.readouterr().out
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert [type(r.exc_info[1]) for r in errors] == [ValueError]


def test_unparseable_input_is_reported_without_calling_the_board(probe, monkeypatch, capsys):
    """A square that is not a number is a usage error and reaches no board call.

    Why: parsing and the board call are now separate steps; this keeps the usage
    message for real bad input. How the regression manifests: the message is
    missing, or ``led`` is called.
    """
    module, fake = probe

    _run_session(monkeypatch, module, ["led x"])

    assert "Error: square and intensity must be integers" in capsys.readouterr().out
    assert fake.calls == []


def test_a_failed_one_shot_command_ends_the_run_with_its_error(probe, monkeypatch):
    """``--leds-off`` that fails raises out of main, so the run exits non-zero with a traceback.

    Why: the one-shot path printed the message and returned, so a failed run
    exited 0. How the regression manifests: main returns normally.
    """
    module, fake = probe
    fake.failures["ledsOff"] = OSError(SERIAL_FAILURE)
    monkeypatch.setattr(sys, "argv", ["board.py", "--leds-off"])

    with pytest.raises(OSError, match=SERIAL_FAILURE):
        module.main()
