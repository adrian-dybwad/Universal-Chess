# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""A board menu save that centaur.ini refuses is reported, and the menu stays open.

Why these tests exist
---------------------
A refused settings write raises ``SettingsWriteError``. Store setters had no
boundary, so the exception would reach the main loop and end the app, and an
action's refused save was reported as "Something went wrong" -- not that the
setting was left unsaved. ``BoardMenuContext`` catches exactly that error from a
store setter or an action, logs it with its traceback, and reports it through
``report_save_refused``; any other exception from a setter is a defect and
still propagates.
"""

import logging

import pytest

from universalchess.board.settings import SettingsWriteError
from universalchess.menus.board_context import BoardMenuContext
from universalchess.tests.log_records import records_carrying

STORE = "game"
KEY = "notation"
ACTION = "edit_name"
CONFIG_PATH = "/opt/universalchess/config/centaur.ini"
REFUSAL = "Read-only file system"


class _Reports:
    """Counts each kind of failure report the context makes."""

    def __init__(self) -> None:
        self.save_refused = 0
        self.action_failed = 0

    def report_save_refused(self) -> None:
        self.save_refused += 1

    def report_action_failure(self) -> None:
        self.action_failed += 1


def _raising(error: BaseException):
    def handler(*_args) -> None:
        raise error

    return handler


def _context(reports: _Reports) -> BoardMenuContext:
    return BoardMenuContext(
        report_action_failure=reports.report_action_failure,
        report_save_refused=reports.report_save_refused,
    )


def test_a_refused_store_save_is_logged_and_reported_as_not_saved(caplog):
    """A store setter whose write is refused leaves the menu running.

    How a regression manifests: the error escapes ``set`` (in production
    ending the app), no record carries its traceback, or it is reported as a
    failed action or not at all.
    """
    error = SettingsWriteError(CONFIG_PATH, REFUSAL)
    reports = _Reports()
    ctx = _context(reports)
    ctx.register_store(STORE, lambda _key: "san", _raising(error))

    with caplog.at_level(logging.ERROR):
        ctx.set(STORE, KEY, "figurine")

    assert len(records_carrying(caplog, error)) == 1
    assert (reports.save_refused, reports.action_failed) == (1, 0)


def test_a_refused_save_inside_an_action_is_reported_as_not_saved(caplog):
    """An action whose save is refused says the setting was not saved.

    How a regression manifests: the generic action-failure report is made
    instead, the traceback is not logged, or the menu does not stay open.
    """
    error = SettingsWriteError(CONFIG_PATH, REFUSAL)
    reports = _Reports()
    ctx = _context(reports)
    ctx.register_action(ACTION, _raising(error))

    with caplog.at_level(logging.ERROR):
        result = ctx.run_action(ACTION)

    assert result is None
    assert len(records_carrying(caplog, error)) == 1
    assert (reports.save_refused, reports.action_failed) == (1, 0)


def test_a_defect_in_a_store_setter_is_not_reported_as_a_refused_save():
    """Only a refused write is caught; a setter's defect still propagates.

    How a regression manifests: the boundary catches ``Exception`` and a
    programming error is shown to the user as an unsaved setting.
    """
    reports = _Reports()
    ctx = _context(reports)
    ctx.register_store(STORE, lambda _key: "san", _raising(RuntimeError("defect")))

    with pytest.raises(RuntimeError):
        ctx.set(STORE, KEY, "figurine")

    assert (reports.save_refused, reports.action_failed) == (0, 0)
