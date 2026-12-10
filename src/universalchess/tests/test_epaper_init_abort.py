# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How every panel driver reports a BUSY timeout during init.

Why these tests exist
---------------------
A panel that never signals on BUSY -- an empty connector, a disconnected
ribbon, or the wrong glass for the selected driver -- is a hardware condition,
not a defect. Each driver records it for the System card, returns -1 so the
display manager disables the display, and logs it once as a warning. The four
drivers used to repeat that handling, logging an error each time; the display
manager's "Failed to initialize display" is the error boot reports, and a
traceback through the driver's init points at no bug.
"""

import logging

import pytest

from universalchess.app import display_boot
from universalchess.epaper.framework.waveshare import epdconfig
from universalchess.epaper.framework.waveshare import panel_models as panels
from universalchess.epaper.framework.waveshare.epd2in9d import EPDTimeoutError

# One panel per driver module, so each driver's init() is exercised.
_PANEL_PER_DRIVER = {
    "epd2in9d": "gdew029i6fd",
    "epd2in9_ssd1680": "gdey029t94",
    "epd2in9_ssd1685": "gdey029t71h",
    "epd2in9_jd7966x": "gdey029f51h",
}

_SPI_WRITES = ("reset", "send_command", "send_data", "send_data2", "commands")


def _driver_whose_busy_wait_times_out(panel_key, timeout):
    epd = display_boot.build_panel_epd(panels.get_model(panel_key), "", three_color=False)
    for name in _SPI_WRITES:
        if hasattr(epd, name):
            setattr(epd, name, lambda *_args, **_kwargs: None)

    def busy_never_signals(*_args, **_kwargs):
        raise timeout

    epd.ReadBusy = busy_never_signals
    return epd


@pytest.mark.parametrize("panel_key", _PANEL_PER_DRIVER.values(), ids=_PANEL_PER_DRIVER.keys())
def test_a_busy_timeout_aborts_init_with_one_warning(monkeypatch, caplog, panel_key):
    # Regression: each driver logged the abort with log.error, so the single
    # record's level is ERROR, not WARNING. A driver that stopped catching the
    # timeout would raise out of init() instead of returning -1, and one that
    # stopped recording it would leave busy_timeout_occurred False or
    # init_error unset, which the System card and the display manager read.
    monkeypatch.setattr(epdconfig, "module_init", lambda *_args: 0)
    caplog.set_level(logging.DEBUG)
    timeout = EPDTimeoutError("BUSY never released within 0.05s")
    epd = _driver_whose_busy_wait_times_out(panel_key, timeout)

    assert epd.init() == -1

    assert epd.busy_timeout_occurred is True
    assert epd.init_error == str(timeout)
    problems = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert [(r.levelno, r.exc_info) for r in problems] == [(logging.WARNING, None)]
    assert str(timeout) in problems[0].getMessage()
