# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Shared harness for running the Original Centaur launches without hardware.

The translate launch builds a display gateway, a serial tap, and the panel
splashes, then hands a ``launch_fn`` to ``perform_centaur_translate_handoff``;
the direct launch releases the panel and hands an exit hook to
``perform_centaur_handoff``. Tests of what the panel shows, of the environment
Centaur is started with, and of what happens during a session all need those
paths faked, so the setup lives here once.
"""

from collections.abc import Callable
from unittest.mock import MagicMock

from universalchess.app import board_app

SPLASH = "splash"
RESTART = "restart"
REACQUIRE = "reacquire"


def fake_translate_handoff(monkeypatch, during_session: Callable[[], None] | None = None):
    """Fake the panel, tap, gateway, and handoff; return what the launch did.

    Returns ``(calls, set_launched, handoff_kwargs)``. ``calls`` is the ordered
    log of splashes and the service restart. ``set_launched`` chooses whether
    the handoff reports that Centaur was launched. ``handoff_kwargs`` receives
    the keyword arguments of the last handoff, including ``launch_fn``, which
    the fake does not call.

    ``during_session``, when given, runs between the handoff's serial start and
    stop -- where a command from the web or the engine proxy arrives in a real
    session.
    """
    from universalchess.services import centaur_display, centaur_serial, power
    from universalchess.services.centaur_display import shim_builder

    calls = []
    state = {"launched": True}
    handoff_kwargs = {}

    monkeypatch.setattr(shim_builder, "ensure_display_shim", lambda: None)

    # The panel manager: a MagicMock satisfies clear_widgets/add_widget and the
    # promise the splash code waits on, without touching a real driver.
    monkeypatch.setattr(board_app, "board", MagicMock())
    monkeypatch.setattr(board_app, "SplashScreen", MagicMock())
    monkeypatch.setattr(board_app.time, "sleep", lambda _s: None)

    monkeypatch.setattr(centaur_display, "CentaurDisplayGateway", MagicMock())
    monkeypatch.setattr(centaur_display, "ThreadedGatewayServer", MagicMock())
    monkeypatch.setattr(centaur_display, "render_and_signal", MagicMock())
    monkeypatch.setattr(centaur_serial, "SerialTap", MagicMock())
    monkeypatch.setattr(centaur_serial, "ThreadedSerialTap", MagicMock())

    def _splash(_manager, message, **_kwargs):
        calls.append((SPLASH, message))
        return True

    monkeypatch.setattr(board_app, "show_fullscreen_splash", _splash)
    monkeypatch.setattr(board_app, "t", lambda key, **_kw: key)

    def _handoff(**kwargs):
        handoff_kwargs.clear()
        handoff_kwargs.update(kwargs)
        if during_session is not None and state["launched"]:
            kwargs["start_serial_fn"]()
            during_session()
            kwargs["stop_serial_fn"]()
        return state["launched"]

    def _return(**_kwargs):
        calls.append((RESTART, None))

    monkeypatch.setattr(power, "perform_centaur_translate_handoff", _handoff)
    monkeypatch.setattr(power, "return_to_universal_chess", _return)

    def _set_launched(launched: bool):
        state["launched"] = launched

    return calls, _set_launched, handoff_kwargs


def fake_direct_handoff(monkeypatch, during_session: Callable[[], None] | None = None):
    """Fake the panel and the direct handoff, which never executes Centaur.

    The handoff stand-in keeps the real contract -- release the panel, then run
    the exit hook -- because the returning splash lives inside that hook.
    ``during_session``, when given, runs after the release and before the hook,
    where a command from the engine proxy arrives in a real session.

    Returns ``(calls, fake_board)``: the ordered log of panel re-acquires,
    splashes and the service restart, and the faked board.
    """
    from universalchess.services import power

    calls = []

    fake_board = MagicMock()
    fake_board.display_manager.reacquire_hardware.side_effect = lambda: calls.append(
        (REACQUIRE, None)
    )
    monkeypatch.setattr(board_app, "board", fake_board)
    monkeypatch.setattr(board_app, "SplashScreen", MagicMock())
    monkeypatch.setattr(board_app.time, "sleep", lambda _s: None)
    monkeypatch.setattr(board_app, "t", lambda key, **_kw: key)

    def _splash(_manager, message, **_kwargs):
        calls.append((SPLASH, message))
        return True

    monkeypatch.setattr(board_app, "show_fullscreen_splash", _splash)

    def _handoff(display_manager, on_centaur_exit_fn, **_kw):
        display_manager.release_hardware()
        if during_session is not None:
            during_session()
        on_centaur_exit_fn()
        return True

    monkeypatch.setattr(power, "perform_centaur_handoff", _handoff)
    monkeypatch.setattr(
        power, "return_to_universal_chess", lambda **_kw: calls.append((RESTART, None))
    )

    return calls, fake_board
