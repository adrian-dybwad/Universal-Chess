# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Which Bluetooth client the board is talking to.

Why these tests exist
---------------------
Every outbound emulator message is logged under the client it goes to, and
entering a game switches to remote control when a client is already connected.
Both questions were answered inline in the application, from the BLE manager
and the RFCOMM server read separately, so a board with BLE up but no client
could be mistaken for a connected one. They are answered once on
:class:`AppServices`.
"""

from types import SimpleNamespace

import pytest

from universalchess.app.app_services import AppServices

BLE_CLIENT = "pegasus"


def _transport(*, connected: bool, client_type: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(connected=connected, client_type=client_type)


@pytest.mark.parametrize(
    ("ble", "rfcomm", "connected", "label"),
    [
        pytest.param(None, None, False, "unknown", id="no-bluetooth"),
        pytest.param(
            _transport(connected=False), _transport(connected=False), False, "unknown", id="idle"
        ),
        pytest.param(
            _transport(connected=True, client_type=BLE_CLIENT), None, True, BLE_CLIENT, id="ble"
        ),
        pytest.param(_transport(connected=True), None, True, "unknown", id="ble-unidentified"),
        pytest.param(
            _transport(connected=False), _transport(connected=True), True, "rfcomm", id="rfcomm"
        ),
        pytest.param(
            _transport(connected=True, client_type=BLE_CLIENT),
            _transport(connected=True),
            True,
            BLE_CLIENT,
            id="both-ble-named",
        ),
    ],
)
def test_the_connected_client_is_read_from_both_transports(ble, rfcomm, connected, label):
    # Guards both answers together. A transport that exists but has no client
    # must not count (the idle case reads True if presence were checked instead
    # of the connection), and BLE names the client when both are connected (the
    # both case reads "rfcomm" if the order flipped).
    services = AppServices(ble_manager=ble, rfcomm_server=rfcomm)

    assert (services.client_connected, services.client_label) == (connected, label)
