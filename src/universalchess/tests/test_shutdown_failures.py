# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How powering the controller down reports a board that fails along the way.

The beep and the LED cascade are feedback; the sleep command after them is what
stops the battery draining while the Pi is off. A failed serial port is an
expected condition at shutdown and is one warning. Anything else is a defect,
logged with its traceback, and the sequence still reaches the sleep command.
"""

import logging
from types import SimpleNamespace

import pytest

from universalchess.app.shutdown import LED_CASCADE_SQUARES, quiesce_controller
from universalchess.tests.log_records import records_carrying

PORT_FAILURE = "serial port is gone"
FIRST_CASCADE_SQUARE = LED_CASCADE_SQUARES[0]


class _Board:
    """A board module stand-in whose ``failing`` call raises ``error``."""

    SOUND_POWER_OFF = "power-off"

    def __init__(self, failing: str, error: BaseException) -> None:
        self.calls: list[str] = []
        self.lit: list[int] = []
        self._failing = failing
        self._error = error

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if name == self._failing:
            raise self._error

    def beep(self, _sound) -> None:
        self._call("beep")

    def led(self, square, **_kwargs) -> None:
        self.lit.append(square)
        self._call("led")

    def sleep_controller(self) -> bool:
        self._call("sleep")
        return True


def _quiesce(board: _Board) -> bool:
    return quiesce_controller(board, sleep=lambda _seconds: None)


def _levels(caplog, text: str) -> list[str]:
    return [r.levelname for r in caplog.records if text in r.getMessage()]


FEEDBACK_CASES = [
    SimpleNamespace(failing="beep", lit=LED_CASCADE_SQUARES),
    SimpleNamespace(failing="led", lit=[FIRST_CASCADE_SQUARE]),
]
FEEDBACK_IDS = ["beep", "cascade"]


@pytest.mark.parametrize("case", FEEDBACK_CASES, ids=FEEDBACK_IDS)
def test_a_failed_port_during_feedback_is_one_warning(caplog, case):
    """A port that fails during the beep or cascade logs one warning and still sleeps the board.

    Why: the beep failure was logged at debug, where no one reads it, and the
    cascade failure at error, as if it were a defect. How the regression
    manifests: the failure is not one warning, the cascade keeps writing to a
    dead port, or the sleep command is not sent.
    """
    board = _Board(case.failing, OSError(PORT_FAILURE))

    with caplog.at_level(logging.DEBUG, logger="universalchess.app.shutdown"):
        assert _quiesce(board) is True

    assert _levels(caplog, PORT_FAILURE) == ["WARNING"]
    assert board.lit == case.lit
    assert board.calls[-1] == "sleep"


@pytest.mark.parametrize("case", FEEDBACK_CASES, ids=FEEDBACK_IDS)
def test_a_defect_during_feedback_is_logged_with_its_traceback(caplog, case):
    """A defect in the beep or cascade is logged with its traceback, and the board still sleeps.

    Why: the beep defect was logged at debug and the cascade defect at error
    without a traceback, so neither could be traced. How the regression
    manifests: no record carries the error, the error escapes before the sleep
    command, or the sleep command is not sent.
    """
    error = TypeError("feedback defect")
    board = _Board(case.failing, error)

    assert _quiesce(board) is True

    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]
    assert board.lit == case.lit
    assert board.calls[-1] == "sleep"


def test_a_defect_sending_the_sleep_command_is_logged_with_its_traceback(caplog):
    """A defect in the sleep command is logged with its traceback and reported as not slept.

    Why: it was logged as an error without a traceback. Shutdown still goes on
    to release the display and close the port, so it must not raise. How the
    regression manifests: no record carries the error, the error escapes, or
    the board is reported as slept.
    """
    error = TypeError("sleep defect")
    board = _Board("sleep", error)

    assert _quiesce(board) is False

    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]
