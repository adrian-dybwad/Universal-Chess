# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the Chessnut BLE sniffer's protocol test in tools/dev-tools.

The sniffer writes Chessnut commands to a board and records the notifications
it answers with. A fake Bleak client stands in for the board: it replies on the
FEN channel to ENABLE_REPORTING and on the operation channel to the rest.
"""

import asyncio
import importlib.util
from pathlib import Path

import pytest
from bleak.exc import BleakError

TOOL_PATH = (
    Path(__file__).resolve().parents[3] / "tools" / "dev-tools" / "sniffers" / "chessnut_ble.py"
)
FEN_REPLY = bytes([0x01, 0x24]) + bytes(32)
BATTERY_REPLY = bytes([0x2A, 0x02, 0x55])
LINK_LOST = "link lost"
PARSER_DEFECT = "parser defect"
RSSI = -60


class FakeChessnut:
    """A Bleak client whose writes are recorded and answered by notification."""

    def __init__(self, module, failing_command=None):
        """Answer every write; raise BleakError for ``failing_command``."""
        self.module = module
        self.failing_command = failing_command
        self.handlers = {}
        self.written = []

    async def start_notify(self, uuid, handler):
        """Remember the handler for a notify characteristic."""
        self.handlers[uuid] = handler

    async def stop_notify(self, uuid):
        """Forget the handler."""
        self.handlers.pop(uuid, None)

    async def write_gatt_char(self, uuid, data, response):
        """Record the write, then answer it the way a board would."""
        assert uuid == self.module.CHESSNUT_OP_TX_UUID
        assert response is False
        if data == self.failing_command:
            raise BleakError(LINK_LOST)
        self.written.append(bytes(data))
        if data == self.module.CMD_ENABLE_REPORTING:
            self.handlers[self.module.CHESSNUT_FEN_RX_UUID](None, bytearray(FEN_REPLY))
        else:
            self.handlers[self.module.CHESSNUT_OP_RX_UUID](None, bytearray(BATTERY_REPLY))


@pytest.fixture
def sniffer(monkeypatch):
    """Load the sniffer with its pauses skipped."""
    spec = importlib.util.spec_from_file_location("chessnut_ble_under_test", TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(module.asyncio, "sleep", lambda _seconds: real_sleep(0))
    return module


def _test_protocol(module, client):
    analyzer = module.ChessnutAnalyzer()
    analysis = module.DeviceAnalysis(address="AA:BB", name="Chessnut Air", rssi=RSSI)
    analysis.has_fen_characteristic = True
    analysis.has_op_rx_characteristic = True
    asyncio.run(analyzer.run_protocol_test(client, analysis))
    return analyzer, analysis


def _all_commands(module):
    return [
        module.CMD_ENABLE_REPORTING,
        module.CMD_INIT,
        module.CMD_BATTERY_REQUEST,
        module.CMD_SOUND,
        module.CMD_HAPTIC_ON,
        module.CMD_HAPTIC_OFF,
        *(command for command, _description in module.PROBE_COMMANDS),
    ]


def test_every_command_is_sent_and_both_replies_are_recorded(sniffer):
    """A board that answers everything has its FEN and battery replies recorded.

    Why: guards the command sequence that the send and reply helpers replaced.
    How the regression manifests: a command missing or out of order, a reply
    not recorded, or a protocol error on a clean run.
    """
    client = FakeChessnut(sniffer)

    _, analysis = _test_protocol(sniffer, client)

    assert client.written == _all_commands(sniffer)
    assert analysis.fen_response == FEN_REPLY
    assert analysis.battery_response == BATTERY_REPLY
    assert analysis.protocol_errors == []


def test_a_bluetooth_error_is_recorded_and_the_remaining_commands_still_run(sniffer):
    """A failed write is recorded against its command; the sequence carries on.

    Why: a dropped write is a finding about the board, not a reason to stop.
    How the regression manifests: the error text is missing from
    ``protocol_errors``, or the commands after it are not sent.
    """
    client = FakeChessnut(sniffer, failing_command=sniffer.CMD_ENABLE_REPORTING)

    _, analysis = _test_protocol(sniffer, client)

    assert analysis.protocol_errors == [f"Enable reporting failed: {LINK_LOST}"]
    assert analysis.fen_response is None
    assert client.written == _all_commands(sniffer)[1:]


def test_a_defect_in_reply_parsing_propagates(sniffer, monkeypatch):
    """An error while parsing a reply raises instead of being filed against the board.

    Why: the parser ran inside ``except Exception``, so a sniffer defect read as
    "Enable reporting failed". How the regression manifests: no TypeError; the
    message lands in ``protocol_errors``.
    """
    client = FakeChessnut(sniffer)

    def broken_parser(_self, _data):
        raise TypeError(PARSER_DEFECT)

    monkeypatch.setattr(sniffer.ChessnutAnalyzer, "_parse_fen_response", broken_parser)

    with pytest.raises(TypeError, match=PARSER_DEFECT):
        _test_protocol(sniffer, client)
