# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""WiFi utility functions for the board's e-paper scan/connect/password UX.

The actual system calls (iwlist scan, nmcli connect, profile cleanup) live in
the UI-agnostic :mod:`universalchess.connectivity.wifi` module so the board and
the Flask web API share one implementation. The functions here add only the
board-specific presentation: splash screens, beeps, and on-board keyboard entry.

Each render wait exists only so a message is seen before the work behind it
starts; the work does not depend on the frame, so a wait that times out goes on.
"""

import time
from collections.abc import Callable

from universalchess.connectivity import wifi as wifi_core
from universalchess.epaper import SplashScreen
from universalchess.epaper.framework.render_wait import wait_for_render
from universalchess.i18n import t

_SPLASH_RENDER_TIMEOUT_SECONDS = 5.0
_MESSAGE_RENDER_TIMEOUT_SECONDS = 2.0


def scan_wifi_networks(board, log) -> list[dict]:
    """Scan for WiFi networks, showing a board "Scanning..." splash first."""
    _show_splash(board, t("common.scanning"), "[WiFi] Scanning splash")
    return wifi_core.scan_networks(log)


def remove_wifi_profiles(log, ssid: str) -> None:
    """Delete saved NetworkManager profiles for the SSID (see connectivity.wifi)."""
    wifi_core.remove_profiles(ssid, log)


def connect_to_wifi(board, log, ssid: str, password: str | None = None) -> bool:
    """Connect to a WiFi network, with board splash/beep feedback.

    Delegates the nmcli work (including stale-profile cleanup and error mapping)
    to :func:`connectivity.wifi.connect_network`, then renders the outcome on the
    e-paper display.
    """
    _show_splash(board, t("common.connecting"), "[WiFi] Connecting splash")

    success, message = wifi_core.connect_network(ssid, password, log)
    if success:
        board.beep(board.SOUND_GENERAL, event_type="key_press")
        return True

    # Re-wrap the single-line core message onto two lines for the small display.
    _show_message(board, message.replace(" ", "\n", 1), hold_seconds=3.0)
    board.beep(board.SOUND_WRONG, event_type="error")
    return False


def _show_splash(board, message: str, description: str) -> None:
    """Show a full-screen splash and wait for it to render before the work starts."""
    board.display_manager.clear_widgets(addStatusBar=False)
    promise = board.display_manager.add_widget(
        SplashScreen(
            board.display_manager.update,
            message=message,
            leave_room_for_status_bar=False,
        )
    )
    wait_for_render(promise, _SPLASH_RENDER_TIMEOUT_SECONDS, description)


def _show_message(board, message: str, hold_seconds: float = 0.0) -> None:
    """Show a full-screen status message, optionally holding it briefly."""
    board.display_manager.clear_widgets(addStatusBar=False)
    promise = board.display_manager.add_widget(
        SplashScreen(board.display_manager.update, message=message, leave_room_for_status_bar=False)
    )
    wait_for_render(promise, _MESSAGE_RENDER_TIMEOUT_SECONDS, "[WiFi] Message splash")
    if hold_seconds > 0:
        time.sleep(hold_seconds)


def get_wifi_password_from_board(
    board,
    log,
    ssid: str,
    keyboard_factory: Callable[[Callable, str, int], object],
    set_active_keyboard: Callable[[object], None],
    clear_active_keyboard: Callable[[], None],
) -> str | None:
    """Display keyboard widget to collect WiFi password.

    The active keyboard is cleared on every exit, including a render wait that
    raises, so key presses never stay routed to a keyboard no one waits on.
    """
    log.info(f"[WiFi] Opening keyboard for password entry: {ssid}")
    board.display_manager.clear_widgets(addStatusBar=False)
    keyboard = keyboard_factory(
        board.display_manager.update, t("wifi.password_prompt", ssid=ssid[:10]), 64
    )
    set_active_keyboard(keyboard)
    try:
        promise = board.display_manager.add_widget(keyboard)
        wait_for_render(promise, _MESSAGE_RENDER_TIMEOUT_SECONDS, "[WiFi] Keyboard")
        result = keyboard.wait_for_input(timeout=300.0)
        log.info(f"[WiFi] Keyboard input complete, got {'password' if result else 'cancelled'}")
        return result
    finally:
        clear_active_keyboard()
