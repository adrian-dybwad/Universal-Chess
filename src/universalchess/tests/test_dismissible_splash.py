# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""A dismissible splash shows the message and waits for any key.

Why these tests exist
---------------------
Lichess errors (missing scope, no token, start failure) were a one-row menu
whose only entry was ``selectable=False``, so the copy was truncated and no
key could dismiss it. The error splash overlays the panel, names the message,
and blocks until any key or the idle timeout, then removes itself so the menu
underneath returns.
"""

import logging
from unittest.mock import MagicMock

from universalchess.epaper.splash_screen import SplashScreen, show_dismissible_splash
from universalchess.tests.log_records import records_carrying
from universalchess.tests.splash_rendering import draws_like_splash


def _make_manager():
    manager = MagicMock(name="PanelManager")
    promise = MagicMock(name="RenderPromise")
    manager.add_widget.return_value = promise
    return manager, promise


class _KeyPressingBinder:
    """Records every bind, and presses a key on each splash it is given.

    Stands in for the app's binder, which routes the next board key to the
    splash, so the wait ends at once instead of after the idle timeout.
    """

    def __init__(self):
        self.bound = []

    def __call__(self, widget) -> None:
        self.bound.append(widget)
        if widget is not None:
            widget.handle_key(object())


def test_any_key_dismisses_a_dismissible_splash():
    """handle_key on a dismissible splash must unblock wait_for_dismiss.

    How a regression manifests: the splash stays up until the idle timeout, so
    the user cannot continue after reading the error.
    """
    splash = SplashScreen(
        lambda *_a, **_k: None,
        message="Token needs\nchallenge:read",
        leave_room_for_status_bar=False,
        dismissible=True,
    )

    assert splash.wait_for_dismiss(timeout=0.01) is False
    assert splash.handle_key(object()) is True
    assert splash.wait_for_dismiss(timeout=0.01) is True


def test_overlays_without_clearing_and_removes_after_dismiss():
    """The error splash must overlay, wait for a key, then remove itself.

    How a regression manifests: clear_widgets wipes the menu so dismiss returns
    to a blank panel; skipping remove_widget leaves the splash up forever; a
    splash without the dismiss instruction no longer draws like the expected one.
    """
    manager, promise = _make_manager()
    binder = _KeyPressingBinder()

    shown = show_dismissible_splash(manager, "Token needs\nchallenge:read", bind_keys=binder)

    assert shown is True
    manager.clear_widgets.assert_not_called()
    (splash,) = manager.add_widget.call_args.args
    assert isinstance(splash, SplashScreen)
    assert draws_like_splash(
        splash,
        message="Token needs\nchallenge:read",
        leave_room_for_status_bar=False,
        dismissible=True,
    )
    promise.result.assert_called_once()
    manager.remove_widget.assert_called_once_with(splash)
    assert binder.bound == [splash, None]


def test_bind_keys_none_is_cleared_even_when_render_fails(caplog):
    """A render failure must still unbind keys so later presses reach the menu.

    Why: the splash reports an error, usually from a handler already dealing
    with one, so a defect showing it is logged with its traceback and returns
    False rather than raising a second error.

    How a regression manifests: bind_keys is called with the widget and never
    with None, so every later key is swallowed by a splash that is not on screen;
    or no record carries the error, because it was logged without its traceback.
    """
    manager, _ = _make_manager()
    error = RuntimeError("defect adding the splash")
    manager.add_widget.side_effect = error
    binder = _KeyPressingBinder()

    shown = show_dismissible_splash(manager, "Start failed", bind_keys=binder)

    assert shown is False
    assert len(binder.bound) == 2
    assert isinstance(binder.bound[0], SplashScreen)
    assert binder.bound[-1] is None
    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]


def test_a_render_that_times_out_is_a_warning(caplog):
    """A panel that does not confirm the frame in time is a warning, not a defect.

    Why: the refresh future reports every panel outcome as a result, so the
    wait timing out is the one expected failure, and its traceback would only
    point at the wait. The splash is still removed and the keys unbound.

    How a regression manifests: the timeout is logged with its traceback, or not
    logged above debug, so the record list is not one warning; or the splash is
    left on the panel.
    """
    manager, promise = _make_manager()
    error = TimeoutError()
    promise.result.side_effect = error
    binder = _KeyPressingBinder()

    shown = show_dismissible_splash(manager, "Start failed", bind_keys=binder)

    assert shown is False
    assert records_carrying(caplog, error) == []
    warnings = [
        r
        for r in caplog.records
        if r.levelno >= logging.WARNING and "Start failed" in r.getMessage()
    ]
    assert [r.levelname for r in warnings] == ["WARNING"]
    (splash,) = manager.add_widget.call_args.args
    manager.remove_widget.assert_called_once_with(splash)
    assert binder.bound[-1] is None


def test_a_defect_removing_the_splash_is_logged_and_the_wait_still_counts(caplog):
    """A failure taking the splash down is logged with its traceback, not raised.

    Why: the removal runs in a ``finally``, where raising would replace the
    function's result, or an exception already in flight, with this one.

    How a regression manifests: the call raises the removal's error instead of
    returning True, or no record carries the error, because it was logged
    without its traceback.
    """
    manager, _ = _make_manager()
    error = RuntimeError("defect removing the splash")
    manager.remove_widget.side_effect = error

    shown = show_dismissible_splash(manager, "Start failed", bind_keys=_KeyPressingBinder())

    assert shown is True
    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]
