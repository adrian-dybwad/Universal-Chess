# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Chessnut emulator handles a failure in the board or the game manager.

The emulator lights the board's LEDs for the app, and reports the game
manager's position. A board whose serial port failed is an expected
condition; a defect in the manager or the emulator is raised to the transport
that delivered the app's command, or, for the game manager's own events, logged
with its traceback at the emulator's entry point.
"""

from unittest.mock import MagicMock

import chess
import pytest

from universalchess.emulators import chessnut as chessnut_module
from universalchess.emulators.chessnut import CMD_ENABLE_REPORTING, CMD_LED_CONTROL, Chessnut
from universalchess.managers.events import EVENT_PLACE_PIECE
from universalchess.tests.log_records import records_carrying

AFTER_E4_FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
LED_INTENSITY = 5
PIECE_PLACE = 1
APP_REPLY_SQUARES = (chess.E7, chess.E5)


class EmulatorDefectError(Exception):
    """A defect in code the emulator calls."""


class _Board:
    """Board module stand-in whose LED calls raise ``error`` when it is set."""

    def __init__(self):
        self.error: BaseException | None = None
        self.ledArray = self._drive_leds
        self.ledsOff = self._drive_leds

    def _drive_leds(self, *_args, **_kwargs):
        if self.error is not None:
            raise self.error


@pytest.fixture(autouse=True)
def board_stub(monkeypatch):
    stub = _Board()
    monkeypatch.setattr(chessnut_module, "board", stub)
    monkeypatch.setattr(chessnut_module, "get_led_intensity_from_settings", lambda: LED_INTENSITY)
    return stub


@pytest.fixture
def manager():
    """GameManager stand-in after e2e4; it plays no lit move, so the emulator paints them."""
    stub = MagicMock()
    stub.get_fen.return_value = AFTER_E4_FEN
    stub.is_guiding_physical_board = False
    stub.board_guidance_count = 0
    stub.indicate_app_move.return_value = False
    return stub


@pytest.fixture
def emulator(manager):
    sent = []
    built = Chessnut(sendMessage_callback=sent.append, manager=manager)
    built.sent = sent
    return built


def _send(emulator, cmd, payload=()):
    """Deliver one Chessnut command byte by byte, as a transport does."""
    handled = [emulator.parse_byte(byte) for byte in [cmd, len(payload), *payload]]
    return handled[-1]


def _led_rows(squares):
    rows = [0] * 8
    for square in squares:
        rows[7 - chess.square_rank(square)] |= 1 << (7 - chess.square_file(square))
    return rows


LIGHTS = [
    pytest.param(APP_REPLY_SQUARES, id="move-lights"),
    pytest.param((), id="all-off"),
]


@pytest.mark.parametrize("squares", LIGHTS)
def test_a_port_failure_lighting_the_app_leds_is_a_warning(emulator, board_stub, caplog, squares):
    """An LED command on a board whose port failed is handled, with a warning.

    Why: the handlers caught every exception and logged an error, so a failed
    port read like a defect. How the regression manifests: the OSError
    escapes, the command is not reported handled, or an error is logged.
    """
    error = OSError(5, "Input/output error")
    board_stub.error = error

    assert _send(emulator, CMD_LED_CONTROL, _led_rows(squares)) is True

    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert str(error) in warnings[0].getMessage()
    assert [r for r in caplog.records if r.levelname == "ERROR"] == []


@pytest.mark.parametrize("squares", LIGHTS)
def test_a_defect_lighting_the_app_leds_is_raised(emulator, board_stub, squares):
    """A defect while lighting the app's LEDs reaches the transport.

    Why: the handlers caught every exception and logged one line, so a defect
    left the board dark with no traceback. How the regression manifests: the
    command is reported handled instead of raising.
    """
    board_stub.error = EmulatorDefectError("defect lighting the LEDs")

    with pytest.raises(EmulatorDefectError):
        _send(emulator, CMD_LED_CONTROL, _led_rows(squares))


@pytest.mark.parametrize(
    ("cmd", "payload"),
    [
        pytest.param(CMD_ENABLE_REPORTING, (), id="enable-reporting"),
        pytest.param(CMD_LED_CONTROL, _led_rows(APP_REPLY_SQUARES), id="led-command"),
    ],
)
def test_a_manager_that_cannot_give_its_position_is_not_reported_at_the_start(
    emulator, manager, cmd, payload
):
    """A manager that fails to give its position raises; the start is not reported.

    Why: the position readers caught every exception and returned the starting
    position, so the app was told the board was at the start, and an LED matrix
    was classified against the start. How the regression manifests: the
    command is handled, or a FEN notification is sent.
    """
    manager.get_fen.side_effect = EmulatorDefectError("defect reading the game's FEN")

    with pytest.raises(EmulatorDefectError):
        _send(emulator, cmd, payload)
    assert emulator.sent == []


def _place_piece(emulator):
    emulator.handle_manager_event(EVENT_PLACE_PIECE, PIECE_PLACE, chess.E4, 0)


def _move(emulator):
    emulator.handle_manager_move(chess.Move.from_uci("e2e4"))


@pytest.mark.parametrize("deliver", [_place_piece, _move])
def test_a_defect_handling_a_game_event_is_logged_with_its_traceback(
    emulator, manager, caplog, capsys, deliver
):
    """A defect handling the game manager's event is logged once with its traceback.

    Why: the entry points logged one error line and printed the traceback on
    stderr, which the board's log does not keep. How the regression
    manifests: the error escapes to the game manager, no record carries the
    exception, or a traceback is printed to stderr.
    """
    assert _send(emulator, CMD_ENABLE_REPORTING) is True
    error = EmulatorDefectError("defect reading the game's FEN")
    manager.get_fen.side_effect = error

    deliver(emulator)

    assert len(records_carrying(caplog, error)) == 1
    assert "Traceback" not in capsys.readouterr().err
