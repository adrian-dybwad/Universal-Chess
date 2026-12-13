# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Pegasus emulator answers the DGT app's battery request.

The DGT app asks for the battery with ``0x4C`` ('L') right after the board
dump, as the board log shows and as the Pegasus simulator and sniffer (built
from a real board) define it. The emulator listened for ``0x32`` instead, so the
request went unanswered, and ``0x32`` -- square 50 in Pegasus order -- inside an
LED packet was taken for a battery request.
"""

import chess
import pytest

from universalchess.emulators import pegasus as pegasus_module
from universalchess.emulators.pegasus import Pegasus, command

BATTERY_REQUEST = 0x4C
BATTERY_STATUS_MESSAGE = 0xA0
# A Pegasus message is its type, a two-byte length counting those three bytes,
# then the payload; the battery status carries nine payload bytes.
MESSAGE_HEADER_LENGTH = 3
BATTERY_PAYLOAD_LENGTH = 9
# Square 50 in Pegasus order (0 = a8) is c2, and its index is the byte 0x32.
SQUARE_SENT_AS_0X32 = 0x32
SQUARE_0X32_IN_CHESS_ORDER = chess.C2
LED_SPEED = 3
LED_MODE = 0
LED_INTENSITY = 5
PACKET_TERMINATOR = 0x00


class _Board:
    """Board module stand-in recording the LED calls."""

    def __init__(self):
        self.calls = []
        self.led = lambda field, **_kwargs: self.calls.append(("led", field))
        self.ledArray = lambda fields, **_kwargs: self.calls.append(("ledArray", fields))
        self.ledsOff = lambda: self.calls.append(("ledsOff",))


@pytest.fixture
def board(monkeypatch):
    stub = _Board()
    monkeypatch.setattr(pegasus_module, "board", stub)
    monkeypatch.setattr(pegasus_module, "get_led_intensity_from_settings", lambda: LED_INTENSITY)
    monkeypatch.setattr(pegasus_module, "get_pegasus_override_brightness", lambda: True)
    return stub


@pytest.fixture
def sent():
    return []


@pytest.fixture
def emulator(board, sent):
    """An emulator past the app's initial command, recording what it sends."""
    built = Pegasus(sendMessage_callback=lambda data: sent.append(bytes(data)))
    built.parse_byte(command.INITIAL_COMMAND)
    board.calls.clear()
    return built


def test_the_apps_battery_request_is_answered_with_the_battery_status(emulator, sent):
    """The app's 0x4C battery request gets one battery status message.

    Why: the emulator answered battery on 0x32, so the DGT app's 0x4C went
    unanswered; the app dropped the link about twelve seconds later.

    How a regression manifests: nothing sent, or a message that is not a
    battery status of the right length.
    """
    emulator.parse_byte(BATTERY_REQUEST)

    assert len(sent) == 1
    (reply,) = sent
    expected_length = MESSAGE_HEADER_LENGTH + BATTERY_PAYLOAD_LENGTH
    assert reply[0] == BATTERY_STATUS_MESSAGE
    assert reply[1:MESSAGE_HEADER_LENGTH] == bytes([0, expected_length])
    assert len(reply) == expected_length


def test_an_led_packet_lighting_square_50_lights_it_and_sends_nothing(emulator, board, sent):
    """An LED packet naming square 50 (byte 0x32) lights that square and gets no reply.

    Why: 0x32 was registered as the battery request, and short requests are
    taken the moment their byte arrives, so the square's byte was pulled out of
    the LED packet and answered as a battery request. The packet left behind no
    longer matched its length and lit nothing.

    How a regression manifests: a battery status is sent, or the LED is not lit
    on the square the app named.
    """
    payload = [5, LED_SPEED, LED_MODE, LED_INTENSITY, SQUARE_SENT_AS_0X32]
    packet = [command.LED_CONTROL, len(payload) + 1, *payload, PACKET_TERMINATOR]

    for byte in packet:
        emulator.parse_byte(byte)

    assert sent == []
    assert board.calls == [("led", SQUARE_0X32_IN_CHESS_ORDER)]
