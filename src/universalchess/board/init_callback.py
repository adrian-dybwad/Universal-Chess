# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Board initialization callback holder.

This module holds a callback function that can be set before importing the board module.
The board module uses this callback to report initialization status during retries.
"""

from collections.abc import Callable

from universalchess.board.logging import log
from universalchess.utils.holders import Cell

# Callback for board initialization status updates
# Set this BEFORE importing the board module
_init_status_callback: Cell[Callable[[str], object] | None] = Cell(None)


def set_callback(callback):
    """Set the initialization status callback.

    Args:
        callback: Function that takes a string message argument

    """
    _init_status_callback.set(callback)


def notify(message: str):
    """Notify the callback with a status message.

    Args:
        message: Status message to display

    """
    callback = _init_status_callback.get()
    if callback is not None:
        try:
            callback(message)
        except Exception:
            # Boundary: application callback; a status display must not abort board init.
            log.exception("[init_callback] Status callback failed for %r", message)
