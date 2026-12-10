# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the board-initialisation status callback (``board/init_callback.py``).

Board init reports each attempt ("Board init...", "Board retry 2...") through a
callback the startup sequence installs to draw it on the splash. A failing
display must not abort board init, and must still be findable in the log.
"""

import pytest

from universalchess.board import init_callback
from universalchess.tests.log_records import records_carrying


class _DisplayDefectError(Exception):
    """A defect in the status display, not an expected condition."""


@pytest.fixture
def install_callback():
    """Install a status callback for one test, removing it afterwards."""
    yield init_callback.set_callback
    init_callback.set_callback(None)


def test_a_failing_status_display_is_logged_with_its_traceback(install_callback, caplog):
    """A status callback that raises is logged with its traceback; init goes on.

    Why: the failure was logged at debug with no traceback, so a broken splash
    status line left nothing to find.

    How a regression manifests: notify() raising (board init aborts), or no
    record carrying the error.
    """
    error = _DisplayDefectError("splash defect")

    def fail(_message):
        raise error

    install_callback(fail)

    init_callback.notify("Board init...")

    assert len(records_carrying(caplog, error)) == 1


def test_the_status_reaches_the_installed_callback(install_callback):
    """Each status message is passed to the installed callback.

    Why: guards the path the boundary wraps, so a regression that stops
    calling the callback is not hidden by the failure test.

    How a regression manifests: the splash never shows init progress.
    """
    received = []
    install_callback(received.append)

    init_callback.notify("Board retry 2...")

    assert received == ["Board retry 2..."]
