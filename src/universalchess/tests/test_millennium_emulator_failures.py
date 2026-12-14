# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Millennium emulator handles a failure in the board or the game manager.

The emulator lights the board's LEDs for the app, and reports the game
manager's position. A board whose serial port failed is an expected
condition; a defect in the manager or the emulator is raised to the transport
that delivered the app's command, or, for the game manager's own events, logged
with its traceback at the emulator's entry point.
"""

from unittest.mock import MagicMock

import chess
import pytest

from universalchess.emulators import millennium as millennium_module
from universalchess.emulators.millennium import Millennium
from universalchess.managers.events import EVENT_PLACE_PIECE
from universalchess.tests.log_records import records_carrying
from universalchess.tests.millennium_wire import reply, send

AFTER_E4_FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
LED_INTENSITY = 5
LED_CODE_ON = 0xFF
LED_COUNT = 81
SLOT_TIME = "00"
PIECE_PLACE = 1
APP_REPLY_SQUARES = (chess.E7, chess.E5)


class EmulatorDefectError(Exception):
    """A defect in code the emulator calls."""


class _Board:
    """Board module stand-in whose LED calls raise ``error`` when it is set."""

    def __init__(self):
        self.error: BaseException | None = None
        self.ledFromTo = self._drive_leds
        self.ledArray = self._drive_leds
        self.ledsOff = self._drive_leds

    def _drive_leds(self, *_args, **_kwargs):
        if self.error is not None:
            raise self.error


@pytest.fixture(autouse=True)
def board_stub(monkeypatch):
    stub = _Board()
    monkeypatch.setattr(millennium_module, "board", stub)
    monkeypatch.setattr(millennium_module, "get_led_intensity_from_settings", lambda: LED_INTENSITY)
    return stub


@pytest.fixture
def manager():
    """GameManager stand-in after e2e4, whose pieces stand where the game has them.

    It plays none of the lit moves, so the emulator paints them.
    """
    stub = MagicMock()
    stub.get_fen.return_value = AFTER_E4_FEN
    stub.reported_occupancy.return_value = [
        int(chess.Board(AFTER_E4_FEN).piece_at(square) is not None) for square in chess.SQUARES
    ]
    stub.is_guiding_physical_board = False
    stub.board_guidance_count = 0
    stub.indicate_app_move.return_value = False
    return stub


@pytest.fixture
def emulator(manager):
    sent = []
    built = Millennium(sendMessage_callback=sent.append, manager=manager)
    built.sent = sent
    return built


def _lights(emulator, squares):
    """An L command lighting all four corners of each of ``squares``."""
    codes = [0] * LED_COUNT
    for square in squares:
        for index in emulator.square_led_indices(chess.square_name(square)):
            codes[index] = LED_CODE_ON
    return "L" + SLOT_TIME + "".join(f"{code:02X}" for code in codes)


def _acknowledgement(command):
    """The emulator's one-letter reply to ``command``."""
    return reply(command.lower())


LED_COMMANDS = [
    pytest.param(lambda emulator: _lights(emulator, APP_REPLY_SQUARES), id="move-lights"),
    pytest.param(lambda emulator: _lights(emulator, ()), id="no-lights"),
    pytest.param(lambda _emulator: "X", id="all-off"),
]


@pytest.mark.parametrize("command", LED_COMMANDS)
def test_a_port_failure_lighting_the_app_leds_is_a_warning(emulator, board_stub, caplog, command):
    """An LED command on a board whose port failed is acknowledged, with a warning.

    Why: the packet handler caught every exception and logged an error, so a
    failed port read like a defect and the app never got its acknowledgement.
    How the regression manifests: the OSError escapes, the acknowledgement is
    missing from what was sent, or an error is logged.
    """
    text = command(emulator)
    error = OSError(5, "Input/output error")
    board_stub.error = error

    assert send(emulator, text) is True

    assert emulator.sent == [_acknowledgement(text[0])]
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert str(error) in warnings[0].getMessage()
    assert [r for r in caplog.records if r.levelname == "ERROR"] == []


@pytest.mark.parametrize("command", LED_COMMANDS)
def test_a_defect_lighting_the_app_leds_is_raised(emulator, board_stub, command):
    """A defect while lighting the app's LEDs reaches the transport.

    Why: the packet handler caught every exception and logged one line, so a
    defect left the board dark with no traceback. The lights are painted
    after the acknowledgement, once the game has said whether it plays them
    as the app's move, so the acknowledgement is already sent. How the
    regression manifests: the command is reported handled instead of raising.
    """
    text = command(emulator)
    board_stub.error = EmulatorDefectError("defect lighting the LEDs")

    with pytest.raises(EmulatorDefectError):
        send(emulator, text)
    if text[0] == "L":
        assert emulator.sent == [_acknowledgement(text[0])]
    else:
        assert emulator.sent == []


def test_a_manager_that_cannot_give_its_position_raises_and_nothing_is_sent(emulator, manager):
    """A board-status request whose position cannot be read raises; nothing is sent.

    Why: the packet handler caught every exception and logged one line, so the
    app's request went unanswered with no traceback. How the regression
    manifests: the command is reported handled instead of raising.
    """
    manager.get_fen.side_effect = EmulatorDefectError("defect reading the game's FEN")

    with pytest.raises(EmulatorDefectError):
        send(emulator, "S")
    assert emulator.sent == []


def test_a_defect_handling_a_game_event_is_logged_with_its_traceback(
    emulator, manager, caplog, capsys
):
    """A defect handling the game manager's piece event is logged once, and nothing sent.

    Why: the handler logged one error line without the traceback, then sent
    the game's position as if it were the board's occupancy. How the
    regression manifests: the error escapes to the game manager, no record
    carries the exception, a board status is sent, or a traceback is printed
    to stderr.
    """
    error = EmulatorDefectError("defect reading the board's occupancy")
    manager.reported_occupancy.side_effect = error

    emulator.handle_manager_event(EVENT_PLACE_PIECE, PIECE_PLACE, chess.E4, 0)

    assert len(records_carrying(caplog, error)) == 1
    assert emulator.sent == []
    assert "Traceback" not in capsys.readouterr().err
