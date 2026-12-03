"""Shared harness for running ``board_app._run_centaur_translate`` without hardware.

The translate launch builds a display gateway, a serial tap, and the panel
splashes, then hands a ``launch_fn`` to ``perform_centaur_translate_handoff``.
Tests of what the panel shows and tests of the environment Centaur is started
with both need that whole path faked, so the setup lives here once.
"""

from unittest.mock import MagicMock

from universalchess.app import board_app

SPLASH = "splash"
RESTART = "restart"


def fake_translate_handoff(monkeypatch):
    """Fake the panel, tap, gateway, and handoff; return what the launch did.

    Returns ``(calls, set_launched, handoff_kwargs)``. ``calls`` is the ordered
    log of splashes and the service restart. ``set_launched`` chooses whether
    the handoff reports that Centaur was launched. ``handoff_kwargs`` receives
    the keyword arguments of the last handoff, including ``launch_fn``, which
    the fake does not call.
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
        return state["launched"]

    def _return(**_kwargs):
        calls.append((RESTART, None))

    monkeypatch.setattr(power, "perform_centaur_translate_handoff", _handoff)
    monkeypatch.setattr(power, "return_to_universal_chess", _return)

    def _set_launched(launched: bool):
        state["launched"] = launched

    return calls, _set_launched, handoff_kwargs
