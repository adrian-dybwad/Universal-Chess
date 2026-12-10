# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the status bar and its install and update indicators handle a defect.

The status bar is rebuilt on every screen change and stopped with the screen it
belongs to. A defect in one indicator must not stop the screen from drawing or
leave the indicators after it subscribed, and it must reach the log with its
traceback so it can be found.
"""

import pytest

from universalchess.epaper.install_status import InstallStatusWidget
from universalchess.epaper.status_bar import StatusBarWidget
from universalchess.epaper.update_status import UpdateStatusWidget
from universalchess.tests.log_records import records_carrying

ICON_SIZE = 16


def _ignore_update(*_args, **_kwargs):
    return None


class _EngineManager:
    """Stand-in engine manager with nothing installing; one method may raise."""

    def __init__(self, failing_method: str | None = None, error: Exception | None = None):
        self._failing_method = failing_method
        self._error = error

    def _maybe_fail(self, method: str) -> None:
        if method == self._failing_method:
            raise self._error

    def add_progress_listener(self, _callback) -> None:
        self._maybe_fail("add_progress_listener")

    def remove_progress_listener(self, _callback) -> None:
        self._maybe_fail("remove_progress_listener")

    def active_install_engine(self) -> None:
        return None


class _UpdateService:
    """Stand-in update service with no update; one method may raise."""

    def __init__(self, failing_method: str | None = None, error: Exception | None = None):
        self._failing_method = failing_method
        self._error = error
        self.removed_listeners = []

    def _maybe_fail(self, method: str) -> None:
        if method == self._failing_method:
            raise self._error

    def add_listener(self, _callback) -> None:
        self._maybe_fail("add_listener")

    def remove_listener(self, callback) -> None:
        self.removed_listeners.append(callback)

    def get_status_dict(self) -> dict:
        self._maybe_fail("get_status_dict")
        return {"available_version": None, "has_pending_update": False, "is_downloading": False}


def _install_widget(error):
    return InstallStatusWidget(
        0,
        0,
        ICON_SIZE,
        _ignore_update,
        engine_manager=_EngineManager("add_progress_listener", error),
    )


def _update_widget(error):
    return UpdateStatusWidget(
        0, 0, ICON_SIZE, _ignore_update, update_service=_UpdateService("get_status_dict", error)
    )


@pytest.mark.parametrize("build", [_install_widget, _update_widget], ids=["install", "update"])
def test_a_defect_registering_an_indicator_is_logged_with_its_traceback(caplog, build):
    """The indicator is built hidden and the defect is logged as an error.

    Why: registration is a boundary. Every screen change builds a new status bar,
    so a defect that escaped would stop every screen from drawing; one that is
    logged as a one-line warning names the error but not the code that raised it.

    How a regression manifests: no record carries the error, because it was
    logged as a warning without its traceback, or the build raises it.
    """
    error = RuntimeError("defect in the service")

    widget = build(error)

    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]
    assert widget.visible is False


def test_a_defect_stopping_one_indicator_is_logged_and_the_rest_still_stop(caplog):
    """The status bar logs the failing child and goes on to the children after it.

    Why: each child's stop removes that child's subscription or ends its thread,
    and the install indicator comes before the update indicator. The update
    service records its listener's removal, which is what shows the stop went on.

    How a regression manifests: no record carries the error, because the install
    indicator or the status bar logged it at debug without its traceback, or the
    update service never sees its listener removed, because the stop ended at
    the failing child.
    """
    error = RuntimeError("defect in the engine manager")
    update_service = _UpdateService()
    status_bar = StatusBarWidget(
        0,
        0,
        _ignore_update,
        engine_manager=_EngineManager("remove_progress_listener", error),
        update_service=update_service,
    )

    status_bar.stop()

    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]
    assert len(update_service.removed_listeners) == 1
