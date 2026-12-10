# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Serial tap for Centaur translate mode.

A transparent PTY man-in-the-middle on the board serial port that lets UC observe
lift/place and key events (and offer a hold-to-exit gesture) while the original
Centaur binary drives the board. See ``relay.py`` (transport/lifecycle),
``decoder.py`` (pure protocol decode), and ``native_exit.py`` (the return that
lets Centaur save first).
"""

from universalchess.services.centaur_serial.command_decoder import (
    LedCommand,
    LedCommandDecoder,
)
from universalchess.services.centaur_serial.decoder import (
    EventDecoder,
    HoldToExitDetector,
    KeyEvent,
    PieceEvent,
    rotate_field,
)
from universalchess.services.centaur_serial.native_exit import (
    NativeExitSequencer,
    NativeExitState,
    ReturnRequest,
)
from universalchess.services.centaur_serial.relay import (
    SERIAL_HOLD_TIMEOUT_SECONDS,
    TAP_DEVICE,
    SerialTap,
    ThreadedSerialTap,
    heal_swapped_serial_node,
    pump_commands,
    pump_events,
)
from universalchess.services.centaur_serial.web_feedback import PieceInHandTracker

__all__ = [
    "SERIAL_HOLD_TIMEOUT_SECONDS",
    "TAP_DEVICE",
    "EventDecoder",
    "HoldToExitDetector",
    "KeyEvent",
    "LedCommand",
    "LedCommandDecoder",
    "NativeExitSequencer",
    "NativeExitState",
    "PieceEvent",
    "PieceInHandTracker",
    "ReturnRequest",
    "SerialTap",
    "ThreadedSerialTap",
    "heal_swapped_serial_node",
    "pump_commands",
    "pump_events",
    "rotate_field",
]
