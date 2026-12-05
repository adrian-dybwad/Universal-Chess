"""``MenuManager.show_error`` overlays a dismissible error on the board.

Why these tests exist
---------------------
A failing menu action is reported through ``show_error``. Callers previously
reached into the manager's board and splash binder to build the splash
themselves. The splash must overlay the menu (not clear it), route board keys
through the registered binder so any key dismisses it, and remove itself
afterwards so the menu underneath returns.
"""

from types import SimpleNamespace

from PIL import Image

from universalchess.epaper.splash_screen import SplashScreen
from universalchess.managers.menu import MenuManager

MESSAGE = "Something went\nwrong"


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


def test_show_error_overlays_the_message_and_any_key_dismisses_it():
    """The error shows over the menu and the binder's key press dismisses it.

    How a regression manifests: ``show_error`` returns False, clears the menu,
    leaves the splash on the panel, never unbinds the keys (later presses are
    swallowed), or draws a different message.
    """
    panel = _RecordingPanel()
    manager = MenuManager()
    manager.set_board(SimpleNamespace(display_manager=panel))
    bound: list = []

    def press_any_key_once_bound(widget) -> None:
        bound.append(widget)
        if widget is not None:
            widget.handle_key(object())

    manager.set_error_splash_binder(press_any_key_once_bound)

    assert manager.show_error(MESSAGE) is True

    assert len(panel.added) == 1
    splash = panel.added[0]
    assert panel.removed == [splash]
    assert panel.cleared == 0
    assert bound == [splash, None]
    reference = SplashScreen(
        panel.update, message=MESSAGE, leave_room_for_status_bar=False, dismissible=True
    )
    assert _rendered(splash) == _rendered(reference)


def test_show_error_without_a_board_shows_nothing():
    """Before ``set_board`` there is no panel; reporting must not raise.

    How a regression manifests: ``AttributeError`` on ``None.display_manager``
    escapes from the failure reporter, inside the menu-action boundary.
    """
    assert MenuManager().show_error(MESSAGE) is False
