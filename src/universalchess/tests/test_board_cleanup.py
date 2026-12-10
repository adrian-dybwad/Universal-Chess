# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""``board.cleanup`` passes the caller's LED choice through to the controller.

``cleanup(leds_off=...)`` is the module's public release call. It once forwarded
``leds_off=True`` regardless of its argument, so a caller asking to leave the
LEDs lit had them switched off anyway.
"""

import pytest

from universalchess.board import board
from universalchess.utils.holders import Cell


class _RecordingController:
    """Controller stand-in that records the ``leds_off`` each cleanup receives."""

    def __init__(self):
        self.leds_off_calls = []

    def cleanup(self, *, leds_off):
        self.leds_off_calls.append(leds_off)


@pytest.mark.parametrize("leds_off", [True, False])
def test_cleanup_forwards_leds_off_to_controller(monkeypatch, leds_off):
    # Guards the forwarding of ``leds_off``. When it regresses to a constant,
    # the False case records ``[True]``: the LEDs go dark for a caller that
    # asked to keep them on.
    controller = _RecordingController()
    monkeypatch.setattr(board, "_controller", Cell(controller))

    board.cleanup(leds_off=leds_off)

    assert controller.leds_off_calls == [leds_off]
