# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""An exception from a menu action is reported, and the menu stays open.

Why these tests exist
---------------------
An exception leaving a menu action reached the main loop's catch-all, which
ends the app until systemd restarts it. Menus that call outside code each
carried their own catch-all to avoid that, so a menu without one took the board
down. ``BoardMenuContext.run_action`` is the single boundary for every action:
it logs the traceback, reports the failure, and returns None so the menu
redraws. Interrupts that unwind menus on purpose (a web command, Ctrl-C, exit)
extend ``BaseException`` and must still pass through.
"""

import logging

import pytest

from universalchess.managers.menu import WebCommandInterrupt
from universalchess.menus.board_context import BoardMenuContext
from universalchess.tests.log_records import records_carrying

ACTION = "open_widgets"
ITEM_KEY = "HomeNetwork"


class _Reports:
    """Counts the failure reports the context makes."""

    def __init__(self) -> None:
        self.count = 0

    def report(self) -> None:
        self.count += 1


def _failing_handler(error: BaseException, received: list):
    """A handler that records its argument, if any, then raises ``error``."""

    def handler(*args) -> None:
        received.append(args)
        raise error

    return handler


@pytest.mark.parametrize(
    ("arg", "expected_args"),
    [(None, ()), (ITEM_KEY, (ITEM_KEY,))],
    ids=["action-node", "provider-item"],
)
def test_a_failing_action_is_logged_reported_and_keeps_the_menu_open(caplog, arg, expected_args):
    """Both dispatch paths (action node, provider item) share one boundary.

    How a regression manifests: the error propagates out of ``run_action`` (and
    in production ends the app), no record carries its traceback, the failure is
    not reported, or the item key no longer reaches the handler.
    """
    error = RuntimeError("action defect")
    received: list = []
    reports = _Reports()
    ctx = BoardMenuContext(report_action_failure=reports.report)
    ctx.register_action(ACTION, _failing_handler(error, received))

    with caplog.at_level(logging.ERROR):
        result = ctx.run_action(ACTION, arg)

    assert result is None
    assert received == [expected_args]
    assert len(records_carrying(caplog, error)) == 1
    assert reports.count == 1


@pytest.mark.parametrize(
    "interrupt",
    [WebCommandInterrupt(), KeyboardInterrupt(), SystemExit(0)],
    ids=["web-command", "keyboard-interrupt", "system-exit"],
)
def test_an_interrupt_unwinds_past_the_boundary_unreported(interrupt):
    """A web command unwinds nested menus to the main loop by raising.

    How a regression manifests: the boundary catches ``BaseException``, so a web
    shutdown or reset issued from inside a submenu is swallowed and never applied.
    """
    reports = _Reports()
    ctx = BoardMenuContext(report_action_failure=reports.report)
    ctx.register_action(ACTION, _failing_handler(interrupt, []))

    with pytest.raises(type(interrupt)):
        ctx.run_action(ACTION)

    assert reports.count == 0


def test_an_unregistered_action_is_logged_and_reported(caplog):
    """A catalog node naming an action the app never registered is a defect too.

    How a regression manifests: the ``KeyError`` escapes and ends the app, or it
    is caught without being reported.
    """
    reports = _Reports()
    ctx = BoardMenuContext(report_action_failure=reports.report)

    with caplog.at_level(logging.ERROR):
        result = ctx.run_action(ACTION)

    assert result is None
    assert [type(r.exc_info[1]) for r in caplog.records if r.exc_info] == [KeyError]
    assert reports.count == 1


def test_a_failing_action_without_a_reporter_is_still_logged(caplog):
    """The reporter is optional; the traceback is logged without one.

    How a regression manifests: ``run_action`` calls a missing reporter and
    raises ``TypeError`` from inside the boundary, or logs nothing.
    """
    error = RuntimeError("action defect")
    ctx = BoardMenuContext()
    ctx.register_action(ACTION, _failing_handler(error, []))

    with caplog.at_level(logging.ERROR):
        result = ctx.run_action(ACTION)

    assert result is None
    assert len(records_carrying(caplog, error)) == 1


def test_a_succeeding_action_returns_its_result_unreported(caplog):
    """The boundary must not change what a working action returns.

    How a regression manifests: the action's break token is lost (the menu does
    not close), or a success is reported or logged as a failure.
    """
    reports = _Reports()
    ctx = BoardMenuContext(report_action_failure=reports.report)
    ctx.register_action(ACTION, lambda: "BACK")

    with caplog.at_level(logging.ERROR):
        result = ctx.run_action(ACTION)

    assert result == "BACK"
    assert reports.count == 0
    assert caplog.records == []
