# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for decoding the controller's battery-info byte.

The byte packs two fields: bits 0-4 are the level (0-20 in practice) and bits
5-7 are the charger state, of which only 1 and 2 mean a charger is plugged in.
The board's polling service and the board probe in tools/dev-tools both read it,
so the layout lives in one decoder.
"""

import pytest

from universalchess.services.system import BatteryReading, decode_battery_packet

FULL_LEVEL = 20


@pytest.mark.parametrize(
    ("first_byte", "expected"),
    [
        pytest.param(0x14, BatteryReading(FULL_LEVEL, 0, False), id="state-0-on-battery"),
        pytest.param(0x34, BatteryReading(FULL_LEVEL, 1, True), id="state-1-charging"),
        pytest.param(0x54, BatteryReading(FULL_LEVEL, 2, True), id="state-2-charging"),
        pytest.param(0x74, BatteryReading(FULL_LEVEL, 3, False), id="state-3-not-a-charger"),
        pytest.param(0xFF, BatteryReading(0x1F, 7, False), id="all-bits-set-masks-each-field"),
        pytest.param(0x00, BatteryReading(0, 0, False), id="zero"),
    ],
)
def test_decode_battery_packet_splits_level_and_charger_state(first_byte, expected):
    """Each field is read from its own bits, and only states 1 and 2 are a charger.

    Why this test exists: the level and charger state share one byte. Reading
    the level without its mask reports the charger bits as charge, and treating
    any non-zero state as plugged in would keep the inactivity power-off from
    firing on battery.

    How a regression manifests: the 0xFF case reports a level above 31 or a
    state above 7 (a missing mask), or state 3 reads as connected.
    """
    assert decode_battery_packet(bytes([first_byte, 0x00])) == expected


@pytest.mark.parametrize("response", [None, b""], ids=["none", "empty"])
def test_decode_battery_packet_returns_none_without_a_reply(response):
    """No reply decodes to None, so a caller records nothing.

    Why this test exists: a timed-out request returns None or no bytes. Decoding
    that as level 0 would report a flat battery the board does not have.

    How a regression manifests: an IndexError, or a BatteryReading for a
    reply that never arrived.
    """
    assert decode_battery_packet(response) is None
