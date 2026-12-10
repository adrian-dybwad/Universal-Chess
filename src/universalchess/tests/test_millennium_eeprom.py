# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Millennium emulator answers the app's E²ROM reads and writes.

``W`` + address + value (two hex digits each) writes a configuration byte and is
echoed back as ``w`` + address + value. ``R`` + address reads one back as
``r`` + address + value. The emulator applies none of the settings to the board,
but it must echo each write as sent and answer a read with the address asked
for and the last value written there.
"""

import pytest

from universalchess.emulators.millennium import Millennium
from universalchess.tests.millennium_wire import reply, send

UNWRITTEN_VALUE = "00"
# Addresses 0x00-0x04 are the documented settings (serial setup, scan time,
# report mode, report interval, LED brightness); 0x1F is outside them.
UNWRITTEN_ADDRESSES = ["00", "02", "1F"]


@pytest.fixture
def emulator():
    sent = []
    built = Millennium(sendMessage_callback=sent.append, manager=None)
    built.sent = sent
    return built


@pytest.mark.parametrize("address", UNWRITTEN_ADDRESSES)
def test_a_read_of_an_unwritten_address_reports_the_address_and_zero(emulator, address):
    """A read the app has not written answers with that address and 00.

    Why: the read handler dropped the address and replied with a bare ``r``,
    which no app can match to the address it asked for. On regression the
    reply is ``r`` alone and the assertion on the sent bytes fails.
    """
    assert send(emulator, "R" + address) is True

    assert emulator.sent == [reply("r" + address + UNWRITTEN_VALUE)]


def test_a_read_returns_the_last_value_written_to_each_address(emulator):
    """Each address reads back the last value the app wrote to it.

    Why: an app that sets the scan time and reads it back to confirm the
    write must see its own value. If writes are not stored, both reads answer
    00. If one store is shared, the first address reads back the second
    address's value. If a rewrite is ignored, address 01 reads 14 and not 28.
    """
    for command in ("W0114", "W040F", "W0128"):
        send(emulator, command)
    emulator.sent.clear()

    send(emulator, "R01")
    send(emulator, "R04")

    assert emulator.sent == [reply("r0128"), reply("r040F")]


def test_a_write_is_still_echoed_with_its_address_and_value(emulator):
    """Storing a write leaves the ``w`` echo the app waits for unchanged.

    Why: the echo is the app's acknowledgement; if storing the value broke it,
    the app would resend the write. On regression the sent list is empty or
    carries a different echo.
    """
    send(emulator, "W0114")

    assert emulator.sent == [reply("w0114")]


@pytest.mark.parametrize(
    ("address", "value"),
    [pytest.param("02", "03", id="report-mode"), pytest.param("03", "3C", id="report-period")],
)
def test_a_report_setting_is_echoed_and_read_back_as_written(emulator, address, value):
    """The report mode and period echo and read back the value the app wrote.

    Why: the write handler replaced the value with 2 for address 02 and 3 for
    address 03 before echoing it, so the app's acknowledgement named a setting
    it never asked for. On regression the echo and the read carry 02 or 03 in
    place of the value written.
    """
    send(emulator, "W" + address + value)
    send(emulator, "R" + address)

    assert emulator.sent == [reply("w" + address + value), reply("r" + address + value)]


@pytest.mark.parametrize(
    "command",
    [
        pytest.param("R", id="no-address"),
        pytest.param("R0", id="half-address"),
        pytest.param("RZZ", id="not-hex"),
    ],
)
def test_a_read_without_a_valid_address_sends_nothing(emulator, command):
    """A malformed read is dropped, as a malformed write is.

    Why: answering it would mean inventing an address the app never sent. On
    regression a reply is sent and the sent list is not empty.
    """
    send(emulator, command)

    assert emulator.sent == []
