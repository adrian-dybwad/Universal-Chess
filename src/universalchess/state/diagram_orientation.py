# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Diagram orientation state.

Holds which colour the e-paper chess diagram draws at the bottom, so the web
board can be drawn from the same side. The DisplayManager decides the
orientation (see ``epaper.orientation``) and publishes it here; the game
broadcast reads it and re-broadcasts when it changes.
"""

import logging
from collections.abc import Callable

from universalchess.utils.holders import Lazy

log = logging.getLogger(__name__)


class DiagramOrientationState:
    """Observable side the chess diagram is drawn from.

    White is at the bottom until a game display publishes otherwise. Observers
    are notified only when the orientation changes, because the Lichess session
    re-applies the orientation on every connect whether or not it changed.
    """

    def __init__(self) -> None:
        """Start with White at the bottom of the diagram."""
        self._board_from_black = False
        self._on_change: list[Callable[[], None]] = []

    @property
    def board_from_black(self) -> bool:
        """True when Black is drawn at the bottom of the diagram."""
        return self._board_from_black

    def on_change(self, callback: Callable[[], None]) -> None:
        """Register ``callback()`` for orientation changes; it reads the new side."""
        if callback not in self._on_change:
            self._on_change.append(callback)

    def remove_observer(self, callback: Callable[[], None]) -> None:
        """Remove a previously registered callback."""
        if callback in self._on_change:
            self._on_change.remove(callback)

    def set_board_from_black(self, board_from_black: bool) -> None:
        """Publish the side the diagram is drawn from; notify when it changed."""
        board_from_black = bool(board_from_black)
        if board_from_black == self._board_from_black:
            return
        self._board_from_black = board_from_black
        for callback in self._on_change:
            try:
                callback()
            except Exception:
                log.exception("Diagram-orientation observer callback failed")


_instance: Lazy[DiagramOrientationState] = Lazy(DiagramOrientationState)


def get_diagram_orientation() -> DiagramOrientationState:
    """Return the process-wide DiagramOrientationState."""
    return _instance.get()
