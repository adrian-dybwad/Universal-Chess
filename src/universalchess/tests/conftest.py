# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Fixtures shared by the tests in this directory."""

from pathlib import Path
from unittest.mock import patch

import pytest

from universalchess.resources import ResourceLoader, get_resource_loader, set_resource_loader
from universalchess.services.chess_clock import ChessClockService
from universalchess.state.chess_clock import reset_chess_clock
from universalchess.state.time_control import TimeControl
from universalchess.tests.fake_game_state import fake_game_state

RESOURCES_DIR = str(Path(__file__).resolve().parents[1] / "resources")


@pytest.fixture(autouse=True)
def bundled_fonts():
    """Draw with the board's bundled font and clock-digit sheet in every test.

    Without a registered loader, get_font returns PIL's default bitmap font, which
    ignores the requested size, and the clock draws times as text, not the digits
    the board shows. A fit check then passes whatever the text or the font size.
    It is autouse because an opt-in fixture was repeatedly left off fit tests.
    Yields the registered loader, for tests that also need the bundled sprites.
    """
    previous = get_resource_loader()
    loader = ResourceLoader(RESOURCES_DIR)
    set_resource_loader(loader)
    yield loader
    set_resource_loader(previous)


@pytest.fixture
def display_manager_factory():
    """Build a DisplayManager with widget/engine init stubbed (no panel).

    Returns ``(defer_widgets, **kwargs) -> (dm, init_mock)``. The
    ``_init_widgets`` patch stays active until the test returns so
    ``show_game_widgets`` is observable rather than hitting a real panel.
    """
    reset_chess_clock()
    service = ChessClockService()
    fake_game = fake_game_state()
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
