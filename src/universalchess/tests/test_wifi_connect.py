#!/usr/bin/env python3
# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the board WiFi UX wrapper (universalchess.utils.wifi).

The system-level WiFi logic now lives in universalchess.connectivity.wifi (tested
in test_connectivity_wifi.py). These tests cover only the board-specific
behavior of the thin wrapper: it must delegate to the core and then render the
outcome on the e-paper display (success beep vs. error beep + message). Why this
matters: a regression that swallowed the core result, or beeped success on a
failed connect, would mislead the on-board user.
"""

import unittest
from concurrent.futures import Future
from unittest.mock import MagicMock, patch

import pytest

from universalchess.utils import wifi


def _board():
    board = MagicMock()
    board.SOUND_GENERAL = "general"
    board.SOUND_WRONG = "wrong"
    promise = MagicMock()
    promise.result.return_value = None
    board.display_manager.add_widget.return_value = promise
    return board


class TestConnectToWifiWrapper(unittest.TestCase):
    @patch("universalchess.utils.wifi.wifi_core.connect_network")
    def test_success_beeps_general_and_returns_true(self, mock_connect):
        """A successful core connect yields True and the success beep.

        Failure manifestation: if the wrapper ignored the core's success flag or
        played the error beep, the user would think a good connect failed.
        """
        mock_connect.return_value = (True, "Connected")
        board = _board()

        result = wifi.connect_to_wifi(board, MagicMock(), "HomeNet", password="secret")

        assert result is True
        mock_connect.assert_called_once()
        board.beep.assert_called_with(board.SOUND_GENERAL, event_type="key_press")

    @patch("universalchess.utils.wifi.time.sleep", return_value=None)
    @patch("universalchess.utils.wifi.wifi_core.connect_network")
    def test_failure_beeps_wrong_and_shows_message(self, mock_connect, _sleep):
        """A failed core connect yields False, the error beep, and a shown message.

        Failure manifestation: a silent failure (no error beep / no message)
        would leave the user with no feedback that the connect did not work.
        """
        mock_connect.return_value = (False, "Wrong password")
        board = _board()

        result = wifi.connect_to_wifi(board, MagicMock(), "HomeNet", password="wrongpw")

        assert result is False
        board.beep.assert_called_with(board.SOUND_WRONG, event_type="error")
        # The failure path renders a splash (clear + add_widget) for feedback.
        assert board.display_manager.add_widget.called

    @patch("universalchess.utils.wifi.wifi_core.scan_networks")
    def test_scan_delegates_to_core(self, mock_scan):
        """Scan shows the board splash then returns the core's network list.

        Failure manifestation: if the wrapper did not return the core result, the
        scan menu would always appear empty.
        """
        mock_scan.return_value = [{"ssid": "HomeNet", "signal": 80, "security": "WPA"}]
        board = _board()

        networks = wifi.scan_wifi_networks(board, MagicMock())

        assert networks == [{"ssid": "HomeNet", "signal": 80, "security": "WPA"}]
        mock_scan.assert_called_once()


class _RenderDefectError(Exception):
    """A failure no render wait expects, standing in for a defect."""


ENTERED_PASSWORD = "entered-password"


def _board_whose_renders_raise(error: BaseException):
    board = _board()
    promise = Future()
    promise.set_exception(error)
    board.display_manager.add_widget.return_value = promise
    return board


def _password_entry(board, keyboard_cleared: list[bool]):
    keyboard = MagicMock()
    keyboard.wait_for_input.return_value = ENTERED_PASSWORD
    return wifi.get_wifi_password_from_board(
        board,
        MagicMock(),
        "HomeNet",
        keyboard_factory=lambda *_args: keyboard,
        set_active_keyboard=lambda _keyboard: None,
        clear_active_keyboard=lambda: keyboard_cleared.append(True),
    )


@pytest.mark.parametrize(
    "enter",
    [
        pytest.param(
            lambda board, _cleared: wifi.scan_wifi_networks(board, MagicMock()), id="scan"
        ),
        pytest.param(
            lambda board, _cleared: wifi.connect_to_wifi(board, MagicMock(), "HomeNet", "pw"),
            id="connect",
        ),
        pytest.param(_password_entry, id="password"),
    ],
)
def test_a_defect_in_a_render_wait_propagates(enter):
    """A render wait raising anything but a timeout is a defect, not a slow panel.

    Why: every splash wait caught ``Exception`` and logged it at debug, so a
    defect in the display path was hidden behind "continuing".

    How a regression manifests: the call returns normally instead of raising.
    """
    board = _board_whose_renders_raise(_RenderDefectError("defect"))

    with pytest.raises(_RenderDefectError):
        enter(board, [])


def test_a_defect_in_the_keyboard_render_still_clears_the_active_keyboard():
    """The active keyboard is cleared even when its render wait raises.

    Why: the render wait sat outside the ``finally`` that clears the keyboard,
    which was harmless only while every exception was swallowed.

    How a regression manifests: ``keyboard_cleared`` stays empty, leaving key
    presses routed to a keyboard no one is waiting on.
    """
    board = _board_whose_renders_raise(_RenderDefectError("defect"))
    keyboard_cleared: list[bool] = []

    with pytest.raises(_RenderDefectError):
        _password_entry(board, keyboard_cleared)

    assert keyboard_cleared == [True]


def test_a_keyboard_that_renders_late_still_collects_the_password():
    """A keyboard render that times out still waits for and returns the input.

    Why: a late frame is routine on e-paper; only the wait gives up.

    How a regression manifests: the password is None, or the timeout raises.
    """
    board = _board_whose_renders_raise(TimeoutError())
    keyboard_cleared: list[bool] = []

    assert _password_entry(board, keyboard_cleared) == ENTERED_PASSWORD
    assert keyboard_cleared == [True]


def test_a_connect_whose_splashes_render_late_still_reports_the_failure():
    """Timed-out "Connecting" and failure splashes do not stop the outcome.

    Why: the splash waits exist only so the message is seen; the connect and
    its feedback do not depend on the frame landing.

    How a regression manifests: the timeout raises, or the error beep is missing.
    """
    board = _board_whose_renders_raise(TimeoutError())

    with (
        patch("universalchess.utils.wifi.time.sleep"),
        patch(
            "universalchess.utils.wifi.wifi_core.connect_network",
            return_value=(False, "Wrong password"),
        ),
    ):
        connected = wifi.connect_to_wifi(board, MagicMock(), "HomeNet", "pw")

    assert connected is False
    board.beep.assert_called_with(board.SOUND_WRONG, event_type="error")


if __name__ == "__main__":
    unittest.main()
