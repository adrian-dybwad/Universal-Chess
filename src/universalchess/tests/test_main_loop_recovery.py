# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The main loop carries on after a menu's settings write is refused.

Why these tests exist
---------------------
Most menus save through the menu context, which reports a refused write where
it happens. The Lichess lobby and the engine manager save outside it, so their
``SettingsWriteError`` unwinds every nested menu to the main loop. The loop
reports it and goes back to the main menu; without that handler the error
reaches the loop's catch-all and the app ends. ``_run_main_loop_pass`` is the
loop's guard, entered here with a pass that raises as those menus do.
"""

import logging

import pytest

from universalchess.app import board_app
from universalchess.app.session import AppState, Session
from universalchess.board.settings import Settings, SettingsWriteError
from universalchess.i18n import t
from universalchess.utils.holders import Lazy
from universalchess.utils.settings_persistence import MenuContext

CONFIG_FILE_NAME = "centaur.ini"
SUBMENU = "Engines"
DEFECT_MESSAGE = "defect"


class _RecordingMenuManager:
    """Stands in for the MenuManager, recording the error splashes shown."""

    def __init__(self):
        self.errors = []

    def show_error(self, message):
        self.errors.append(message)


@pytest.fixture
def app(tmp_path, monkeypatch):
    """A board app with a fresh session, a menu inside a submenu, and a recorded display."""
    monkeypatch.setattr(Settings, "configfile", str(tmp_path / CONFIG_FILE_NAME))
    monkeypatch.setattr(Settings, "defconfigfile", str(tmp_path / "no-defaults.ini"))
    menu_context = MenuContext()
    menu_context.push(SUBMENU)
    menu_manager = _RecordingMenuManager()
    monkeypatch.setattr(board_app, "_session", Session())
    monkeypatch.setattr(board_app, "_menu_context", Lazy(lambda: menu_context))
    monkeypatch.setattr(board_app._services, "menu_manager", menu_manager)
    return board_app._session, menu_context, menu_manager


def _refused_write():
    raise SettingsWriteError(str(Settings.configfile), "Read-only file system")


@pytest.mark.parametrize(
    ("screen", "expected_screen", "expected_path"),
    [
        (AppState.SETTINGS, AppState.MENU, []),
        (AppState.MENU, AppState.MENU, [SUBMENU]),
    ],
    ids=["from a settings submenu", "from the main menu"],
)
def test_a_refused_write_is_reported_and_the_main_menu_is_shown(
    app, caplog, screen, expected_screen, expected_path
):
    """A refused write is logged with its traceback, reported, and leaves the main menu up.

    Why: the handler is the only thing between a lobby or engine-manager save
    and the end of the app. How the regression manifests: the error propagates
    out of the pass; or the splash list is empty; or the log has no traceback;
    or a submenu stays recorded as on screen with its path, so the next pass
    waits on a settings loop that has already unwound.
    """
    session, menu_context, menu_manager = app
    session.state = screen

    with caplog.at_level(logging.ERROR):
        board_app._run_main_loop_pass(_refused_write)

    assert menu_manager.errors == [t("common.save_failed")]
    [record] = [r for r in caplog.records if r.getMessage() == "[App] A setting could not be saved"]
    assert record.exc_info is not None
    assert record.exc_info[0] is SettingsWriteError
    assert session.state is expected_screen
    assert menu_context.path_stack == expected_path


def test_a_failure_that_is_not_a_refused_write_ends_the_app(app):
    """Only a refused write is recovered here; a defect still reaches the loop's catch-all.

    How the regression manifests: a broadened handler swallows the defect, the
    pass returns normally and a save-failed splash is shown for a bug that
    saved nothing.
    """
    _, _, menu_manager = app

    def defect():
        raise RuntimeError(DEFECT_MESSAGE)

    with pytest.raises(RuntimeError, match=DEFECT_MESSAGE):
        board_app._run_main_loop_pass(defect)

    assert menu_manager.errors == []
