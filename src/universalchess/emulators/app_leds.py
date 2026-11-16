# App LED Painter
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Paints a connected app's LED commands, holding them while UC's correction
# guidance owns the board LEDs.
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

from typing import Callable, Optional


def manager_guides_board(manager) -> bool:
    """Whether ``manager`` (a GameManager, or None) is showing correction guidance."""
    return manager is not None and bool(manager.is_guiding_physical_board)


class AppLedPainter:
    """Paints an app's LED commands unless the board's own guidance is showing.

    Apps keep sending LED commands during correction (HIARCS blinks the
    destination of a refused move several times a second); painted, each one
    erases the guidance the user is following. While ``is_held()`` is True the
    latest command is kept instead, and :meth:`resume` paints it once
    ``is_held()`` is False again. Commands are zero-argument callables that
    drive the board.
    """

    def __init__(self, is_held: Callable[[], bool]):
        self._is_held = is_held
        self._held: Optional[Callable[[], None]] = None

    def paint(self, command: Callable[[], None]) -> None:
        """Run ``command`` now, or keep it as the latest held one."""
        if self._is_held():
            self._held = command
            return
        self._held = None
        command()

    def resume(self) -> None:
        """Paint the latest held command if the hold has ended; otherwise do nothing."""
        if self._held is None or self._is_held():
            return
        command, self._held = self._held, None
        command()
