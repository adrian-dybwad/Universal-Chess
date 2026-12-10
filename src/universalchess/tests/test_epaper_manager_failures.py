# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the e-paper Manager reports failures while tearing widgets and the panel down.

``widget.stop()`` runs each widget's own cleanup, so a failure there is a
defect in that widget: it is logged with its traceback and the remaining
widgets are still stopped, so none is left with a thread running. Panel
drivers raise their own types (spidev OSError, lgpio.error, RuntimeError), so
a failure putting the panel to sleep is logged with its traceback and the
teardown goes on.
"""

from types import SimpleNamespace

import pytest

from universalchess.epaper.framework import manager as manager_module
from universalchess.epaper.framework.manager import Manager
from universalchess.epaper.framework.widget import Widget
from universalchess.tests.log_records import records_carrying

PANEL_WIDTH = 128
PANEL_HEIGHT = 296
SPI_FAILURE = "[Errno 5] Input/output error"


class _Epd:
    """A panel that records sleep calls and raises ``failures[name]`` from them."""

    width = PANEL_WIDTH
    height = PANEL_HEIGHT
    gray_levels = 1
    three_color = False
    supports_partial = True
    partial_only_supported = True
    partial_only = False

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.failures: dict[str, BaseException] = {}

    def _call(self, name: str) -> None:
        self.calls.append(name)
        error = self.failures.get(name)
        if error is not None:
            raise error

    def sleep(self) -> None:
        self._call("sleep")

    def idle_sleep(self) -> None:
        self._call("idle_sleep")


class _Widget(Widget):
    """A widget that records its stop and raises ``error`` from it, if given."""

    def __init__(self, stopped: list, error: BaseException | None = None) -> None:
        super().__init__(0, 0, PANEL_WIDTH, PANEL_HEIGHT, lambda *_args: None)
        self._stopped = stopped
        self._error = error

    def render(self, sprite) -> None:
        del sprite

    def stop(self) -> None:
        self._stopped.append(self)
        if self._error is not None:
            raise self._error


@pytest.fixture
def epd():
    return _Epd()


@pytest.fixture
def released(monkeypatch):
    """The keyword arguments of every module_exit call, with SPI and GPIO left alone."""
    calls: list[dict] = []
    monkeypatch.setattr(
        manager_module.epdconfig, "module_exit", lambda **kwargs: calls.append(kwargs)
    )
    return calls


@pytest.fixture
def manager(epd, released):
    del released
    return Manager(epd=epd)


def _remove_first(manager, widgets):
    manager.remove_widget(widgets[0])


TEARDOWNS = [
    SimpleNamespace(run=_remove_first, stops_all=False),
    SimpleNamespace(
        run=lambda manager, _widgets: manager.clear_widgets(addStatusBar=False), stops_all=True
    ),
    SimpleNamespace(run=lambda manager, _widgets: manager.shutdown(), stops_all=True),
    SimpleNamespace(run=lambda manager, _widgets: manager.release_hardware(), stops_all=True),
]


@pytest.mark.parametrize("teardown", TEARDOWNS, ids=["remove", "clear", "shutdown", "release"])
def test_a_widget_that_fails_to_stop_is_logged_and_the_rest_still_stop(manager, caplog, teardown):
    """A widget whose stop raises is logged with its traceback; the other widgets still stop.

    Why: each of the four teardown paths caught every exception from a
    widget's stop and logged one debug line, so a widget that left its thread
    running could not be traced. How the regression manifests: no record
    carries the error, or a later widget is not stopped.
    """
    error = TypeError("widget defect")
    stopped: list = []
    widgets = [_Widget(stopped, error), _Widget(stopped)]
    for widget in widgets:
        manager.add_widget(widget)

    teardown.run(manager, widgets)

    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]
    assert stopped == (widgets if teardown.stops_all else widgets[:1])


def test_a_panel_that_fails_to_sleep_at_shutdown_is_logged_with_its_traceback(manager, epd, caplog):
    """A panel whose sleep fails at shutdown is logged with its traceback.

    Why: the failure was one error line without its traceback, so a driver
    defect could not be told from a bus error. How the regression manifests:
    no record carries the error, or it escapes shutdown.
    """
    error = OSError(SPI_FAILURE)
    epd.failures["sleep"] = error

    manager.shutdown()

    assert epd.calls == ["sleep"]
    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]


def test_a_panel_that_fails_to_settle_before_handoff_still_frees_the_hardware(
    manager, epd, released, caplog
):
    """A panel that fails to settle before the Centaur handoff is logged; the hardware is freed.

    Why: the failure was a debug line, so a handoff whose panel then never
    updated left nothing to explain it. How the regression manifests: no
    record carries the error, or module_exit is not called and the original
    Centaur software collides with the claimed lines.
    """
    error = OSError(SPI_FAILURE)
    epd.failures["idle_sleep"] = error

    manager.release_hardware()

    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]
    assert released == [{"cleanup": True}]
