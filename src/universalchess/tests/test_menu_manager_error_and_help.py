# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""``MenuManager.show_error`` and ``show_help`` put a dialog over the menu.

Why these tests exist
---------------------
A failing menu action and a Lichess error are reported through ``show_error``;
a Lichess row's explanation goes through ``show_help``. Callers previously
reached into the manager's board, splash binder and help presenter to build
these themselves. The splash must overlay the menu (not clear it), route board
keys through the registered binder so any key dismisses it, and remove itself
afterwards so the menu underneath returns. Help goes to the registered help
presenter, the same dialog as the HELP key, and falls back to that splash.
"""

from types import SimpleNamespace

from PIL import Image

from universalchess.epaper.splash_screen import SplashScreen
from universalchess.managers.menu import MenuManager

MESSAGE = "Something went\nwrong"
HELP_TITLE = "Ongoing Games"
HELP_BODY = "Games you have not\nfinished on Lichess"


class _RecordingPanel:
    """Panel manager fake that records overlays; clearing would be a defect."""

    def __init__(self) -> None:
        self.added: list = []
        self.removed: list = []
        self.cleared = 0

    def update(self, *_args, **_kwargs) -> None:
        """Widgets call this to request a redraw; nothing is drawn here."""

    def add_widget(self, widget) -> None:
        self.added.append(widget)

    def remove_widget(self, widget) -> None:
        self.removed.append(widget)

    def clear_widgets(self, *_args, **_kwargs) -> None:
        self.cleared += 1


def _rendered(splash: SplashScreen) -> bytes:
    sprite = Image.new("1", (splash.width, splash.height), 255)
    splash.render(sprite)
    return sprite.tobytes()


def _manager_on(panel: _RecordingPanel) -> tuple[MenuManager, list]:
    """A manager drawing on ``panel`` whose key binder presses a key at once."""
    manager = MenuManager()
    manager.set_board(SimpleNamespace(display_manager=panel))
    bound: list = []

    def press_any_key_once_bound(widget) -> None:
        bound.append(widget)
        if widget is not None:
            widget.handle_key(object())

    manager.set_error_splash_binder(press_any_key_once_bound)
    return manager, bound


def _assert_overlaid_and_dismissed(panel: _RecordingPanel, bound: list, message: str) -> None:
    assert len(panel.added) == 1
    splash = panel.added[0]
    assert panel.removed == [splash]
    assert panel.cleared == 0
    assert bound == [splash, None]
    reference = SplashScreen(
        panel.update, message=message, leave_room_for_status_bar=False, dismissible=True
    )
    assert _rendered(splash) == _rendered(reference)


def test_show_error_overlays_the_message_and_any_key_dismisses_it():
    """The error shows over the menu and the binder's key press dismisses it.

    How a regression manifests: ``show_error`` returns False, clears the menu,
    leaves the splash on the panel, never unbinds the keys (later presses are
    swallowed), or draws a different message.
    """
    panel = _RecordingPanel()
    manager, bound = _manager_on(panel)

    assert manager.show_error(MESSAGE) is True

    _assert_overlaid_and_dismissed(panel, bound, MESSAGE)


def test_show_error_without_a_board_shows_nothing():
    """Before ``set_board`` there is no panel; reporting must not raise.

    How a regression manifests: ``AttributeError`` on ``None.display_manager``
    escapes from the failure reporter, inside the menu-action boundary.
    """
    assert MenuManager().show_error(MESSAGE) is False


def test_show_help_uses_the_registered_help_presenter():
    """Help shows in the same dialog as the HELP key when one is registered.

    How a regression manifests: the presenter is not called, is called with the
    title and body swapped, or a splash is drawn as well.
    """
    panel = _RecordingPanel()
    manager, _bound = _manager_on(panel)
    presented: list = []
    manager.set_help_presenter(lambda title, body: presented.append((title, body)))

    manager.show_help(HELP_TITLE, HELP_BODY)

    assert presented == [(HELP_TITLE, HELP_BODY)]
    assert panel.added == []


def test_show_help_without_a_presenter_overlays_the_body():
    """Without a presenter the body is still readable, as a dismissible splash.

    How a regression manifests: nothing is shown, the title is drawn instead of
    the body, or the splash is not dismissed and removed.
    """
    panel = _RecordingPanel()
    manager, bound = _manager_on(panel)

    manager.show_help(HELP_TITLE, HELP_BODY)

    _assert_overlaid_and_dismissed(panel, bound, HELP_BODY)
