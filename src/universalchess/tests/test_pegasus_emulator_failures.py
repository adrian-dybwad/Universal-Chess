# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Pegasus emulator handles a board whose serial port failed, and defects.

The emulator lights the board's LEDs for the app. A board whose serial port
failed is an expected condition: a warning, and the emulator goes on serving
the app. Any other failure is a defect and raises to the transport that
delivered the app's bytes, as in the Chessnut and Millennium emulators.
"""

import pytest

from universalchess.emulators import pegasus as pegasus_module
from universalchess.emulators.pegasus import Pegasus, command

LED_INTENSITY = 5
LED_SPEED = 10
LED_MODE = 1
# One square, in Pegasus hardware order (0 = a8).
LIT_FIELD = 12
PACKET_TERMINATOR = 0x00
PORT_FAILURE = "[Errno 5] Input/output error"


class _Board:
    """Board module stand-in whose LED calls raise ``error`` when it is set."""

    def __init__(self):
        self.error: BaseException | None = None
        self.calls = []
        self.led = self._drive("led")
        self.ledArray = self._drive("ledArray")
        self.ledsOff = self._drive("ledsOff")

    def _drive(self, name):
        def drive(*_args, **_kwargs):
            self.calls.append(name)
            if self.error is not None:
                raise self.error

        return drive


@pytest.fixture
def board(monkeypatch):
    stub = _Board()
    monkeypatch.setattr(pegasus_module, "board", stub)
    monkeypatch.setattr(pegasus_module, "get_led_intensity_from_settings", lambda: LED_INTENSITY)
    monkeypatch.setattr(pegasus_module, "get_pegasus_override_brightness", lambda: True)
    return stub


@pytest.fixture
def emulator(board):
    """An emulator past the app's initial command, sending nowhere."""
    del board
    built = Pegasus(sendMessage_callback=lambda _data: None)
    built.parse_byte(command.INITIAL_COMMAND)
    return built


def _led_packet(*fields):
    """A mode-5 LED packet lighting ``fields``: type, length, payload, terminator."""
    payload = [5, LED_SPEED, LED_MODE, LED_INTENSITY, *fields]
    return [command.LED_CONTROL, len(payload) + 1, *payload, PACKET_TERMINATOR]


def _send(emulator, packet):
    for byte in packet:
        emulator.parse_byte(byte)


def _levels(caplog, text):
    return [r.levelname for r in caplog.records if text in r.getMessage()]


def test_a_failed_port_lighting_the_app_leds_is_a_warning(emulator, board, caplog):
    """A board whose port fails while lighting the app's LEDs logs one warning.

    Why: the failure was logged at info, under every other exception caught
    by the same handler. How the regression manifests: the error escapes, the
    LED is not driven, or the failure is not one warning.
    """
    board.error = OSError(PORT_FAILURE)

    _send(emulator, _led_packet(LIT_FIELD))

    assert board.calls[-1] == "led"
    assert _levels(caplog, PORT_FAILURE) == ["WARNING"]


def test_a_failed_port_on_the_initial_command_is_one_warning(board, caplog):
    """A board whose port fails turning LEDs off for the initial command logs one warning.

    Why: the initial command turned the LEDs off twice, and a failure fell
    into the parser's catch of every exception, logged as an error with its
    traceback on stderr. How the regression manifests: the failure is not
    one warning, or the emulator does not answer the next command.
    """
    board.error = OSError(PORT_FAILURE)
    emulator = Pegasus(sendMessage_callback=lambda _data: None)

    emulator.parse_byte(command.INITIAL_COMMAND)

    assert board.calls == ["ledsOff"]
    assert _levels(caplog, PORT_FAILURE) == ["WARNING"]
    assert emulator.parse_byte(command.VERSION) is True


@pytest.mark.parametrize(
    "packet",
    [
        pytest.param(_led_packet(LIT_FIELD), id="one-square"),
        pytest.param(_led_packet(LIT_FIELD, LIT_FIELD + 1), id="squares"),
        pytest.param(_led_packet(), id="leds-off"),
    ],
)
def test_a_defect_lighting_the_app_leds_is_raised(emulator, board, packet):
    """A failure lighting the app's LEDs that is not a failed port raises to the transport.

    Why: the LED handler and the parser each caught every exception, so a
    defect was one info or error line and the packet was dropped. How the
    regression manifests: parse_byte returns instead of raising.
    """
    board.error = TypeError("defect in the LED call")

    with pytest.raises(TypeError):
        _send(emulator, packet)
