# App LED Painter
#
# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Paints a connected app's LED commands, holding them while UC's correction
# guidance owns the board LEDs and repainting them once it ends.
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

from collections.abc import Callable

from universalchess.board.logging import log


def drive_leds(emulator: str, description: str, drive: Callable[[], None]) -> None:
    """Send an LED command to the board, warning when its serial port has failed.

    A failed port is expected on real hardware, and the app's command is still
    acknowledged; any other failure is a defect and raises.
    """
    try:
        drive()
    except OSError as e:
        log.warning("[%s] %s failed: %s", emulator, description, e)


def manager_guides_board(manager) -> bool:
    """Whether ``manager`` (a GameManager, or None) is showing correction guidance."""
    return manager is not None and bool(manager.is_guiding_physical_board)


def manager_guidance_count(manager) -> int:
    """How many times ``manager`` (a GameManager, or None) has started guidance."""
    return 0 if manager is None else manager.board_guidance_count


class AppLedPainter:
    """Paints an app's LED commands, keeping them clear of the board's own guidance.

    Apps keep sending LED commands during correction (HIARCS blinks the
    destination of a refused move several times a second); painted, each one
    erases the guidance the user is following. While ``is_held()`` is True a
    command is kept instead of painted.

    Guidance also covers lights painted before it began, and an app sends a
    steady indication once. So the latest command is always kept, and
    :meth:`resume` paints it again whenever ``guidance_count()`` has changed
    since it was last painted and ``is_held()`` is False. Commands are
    zero-argument callables that drive the board.
    """

    def __init__(self, is_held: Callable[[], bool], guidance_count: Callable[[], int]):
        self._is_held = is_held
        self._guidance_count = guidance_count
        self._latest: Callable[[], None] | None = None
        # guidance_count() when _latest was last painted; None while unpainted.
        self._painted_at: int | None = None

    def paint(self, command: Callable[[], None]) -> None:
        """Run ``command`` now, or keep it until guidance ends."""
        self._latest = command
        self._painted_at = None
        self._paint_latest_unless_held()

    def forget(self) -> None:
        """Keep no command: the app's latest lights show a move the game shows itself.

        The game played the app's move and correction guides the pieces to it
        (``GameManager.indicate_app_move``); those lights repainted once
        guidance ends would show a move already made.
        """
        self._latest = None
        self._painted_at = None

    def resume(self) -> None:
        """Paint the latest command if guidance has hidden it and has now ended."""
        if self._latest is None or self._painted_at == self._guidance_count():
            return
        self._paint_latest_unless_held()

    def _paint_latest_unless_held(self) -> None:
        if self._is_held():
            return
        self._painted_at = self._guidance_count()
        self._latest()
