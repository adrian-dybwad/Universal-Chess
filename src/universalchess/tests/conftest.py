# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Fixtures shared by the tests in this directory."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from universalchess.services.chess_clock import ChessClockService
from universalchess.state.chess_clock import reset_chess_clock
from universalchess.state.time_control import TimeControl


@pytest.fixture
def display_manager_factory():
    """Build a DisplayManager with widget/engine init stubbed (no panel).

    Returns ``(defer_widgets, **kwargs) -> (dm, init_mock)``. The
    ``_init_widgets`` patch stays active until the test returns so
    ``show_game_widgets`` is observable rather than hitting a real panel.
    """
    reset_chess_clock()
    service = ChessClockService()
    fake_game = SimpleNamespace(
        on_alert_clear=lambda *_a, **_k: None,
        set_position=lambda *_a, **_k: None,
    )
    import universalchess.managers.display as display_module
    from universalchess.managers.display import DisplayManager

    patches = [
        patch.object(DisplayManager, "_init_widgets"),
        patch.object(display_module, "get_chess_game", return_value=fake_game),
        patch.object(display_module, "get_chess_clock_service", return_value=service),
    ]
    started = [p.start() for p in patches]
    try:

        def factory(defer_widgets: bool = False, **kwargs):
            dm = DisplayManager(
                time_control_spec=TimeControl.sudden_death_minutes(5),
                defer_widgets=defer_widgets,
                **kwargs,
            )
            return dm, started[0]

        yield factory
    finally:
        for p in reversed(patches):
            p.stop()
