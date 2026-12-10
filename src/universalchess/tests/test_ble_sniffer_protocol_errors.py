# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for how the Millennium and Pegasus BLE sniffers record a failed protocol test.

Each sniffer writes protocol commands to a board and records what fails. A
Bluetooth error is a finding about the board; any other error is a defect in
the sniffer and must not be filed as one.
"""

import asyncio
import importlib.util
from pathlib import Path

import pytest
from bleak.exc import BleakError

SNIFFERS = Path(__file__).resolve().parents[3] / "tools" / "dev-tools" / "sniffers"
LINK_LOST = "link lost"
SNIFFER_DEFECT = "sniffer defect"
RSSI = -60


class FailingWriteClient:
    """A Bleak client that accepts notification setup and fails every write."""

    def __init__(self, error):
        """Raise ``error`` from every write."""
        self.error = error

    async def start_notify(self, _uuid, _handler):
        """Accept notification setup."""

    async def stop_notify(self, _uuid):
        """Accept notification teardown."""

    async def write_gatt_char(self, _uuid, _data, response):
        """Fail the write."""
        assert response is False
        raise self.error


@pytest.fixture(
    params=[
        pytest.param(("millennium_ble", "MillenniumAnalyzer"), id="millennium"),
        pytest.param(("pegasus_ble", "PegasusAnalyzer"), id="pegasus"),
    ]
)
def analyzer(request):
    """Load one sniffer; return ``(module, analyzer)``."""
    file_stem, class_name = request.param
    spec = importlib.util.spec_from_file_location(
        f"{file_stem}_under_test", SNIFFERS / f"{file_stem}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, getattr(module, class_name)()


def _run(module, analyzer, client):
    analysis = module.DeviceAnalysis(address="AA:BB", name="board", rssi=RSSI)
    asyncio.run(analyzer.run_protocol_test(client, analysis))
    return analysis


def test_a_bluetooth_error_is_recorded_as_a_protocol_error(analyzer):
    """A failed write is recorded against the board under "Protocol test error".

    Why: guards the recording that the narrowed handler must keep. How the
    regression manifests: the error escapes, or ``protocol_errors`` lacks it.
    """
    module, sniffer = analyzer

    analysis = _run(module, sniffer, FailingWriteClient(BleakError(LINK_LOST)))

    assert analysis.protocol_errors == [f"Protocol test error: {LINK_LOST}"]


def test_an_error_that_is_not_bluetooth_propagates(analyzer):
    """A defect in the sniffer raises instead of being filed against the board.

    Why: ``except Exception`` wrapped the whole protocol test, including reply
    parsing, so a sniffer defect read as the board failing. How the regression
    manifests: no TypeError; the message lands in ``protocol_errors``.
    """
    module, sniffer = analyzer

    with pytest.raises(TypeError, match=SNIFFER_DEFECT):
        _run(module, sniffer, FailingWriteClient(TypeError(SNIFFER_DEFECT)))
