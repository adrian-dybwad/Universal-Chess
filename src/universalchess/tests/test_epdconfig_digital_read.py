# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Reading a line through the Raspberry Pi e-paper backend.

The backend claims RST and DC as outputs and BUSY as an input. ``digital_read``
read RST, DC and PWR through the pin numbers themselves (``self.RST_PIN.value``),
which are ints, so reading any line but BUSY raised AttributeError. PWR, like
CS, is never claimed, so there is no device to read it from.
"""

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from universalchess.epaper.framework.waveshare.epdconfig import RaspberryPi

LINE_LEVELS = {
    RaspberryPi.RST_PIN: 1,
    RaspberryPi.DC_PIN: 0,
    RaspberryPi.BUSY_PIN: 1,
}


def _device(pin, **_kwargs):
    return SimpleNamespace(value=LINE_LEVELS[pin])


@pytest.fixture
def backend():
    fake_gpiozero = MagicMock()
    fake_gpiozero.LED.side_effect = _device
    fake_gpiozero.InputDevice.side_effect = _device
    with patch.dict(sys.modules, {"gpiozero": fake_gpiozero, "spidev": MagicMock()}):
        yield RaspberryPi()


@pytest.mark.parametrize("pin", list(LINE_LEVELS))
def test_a_claimed_line_reads_its_device(backend, pin):
    """Each claimed line reads the level of the device that holds it.

    How the regression manifests: AttributeError for RST and DC, whose branch
    read ``.value`` off the pin number.
    """
    assert backend.digital_read(pin) == LINE_LEVELS[pin]


def test_an_unclaimed_line_is_refused(backend):
    """Reading a line the backend never claimed is a ValueError naming the pin.

    How the regression manifests: AttributeError from the PWR branch reading
    ``.value`` off the pin number, instead of a refusal naming the pin.
    """
    with pytest.raises(ValueError, match=str(RaspberryPi.PWR_PIN)):
        backend.digital_read(RaspberryPi.PWR_PIN)
