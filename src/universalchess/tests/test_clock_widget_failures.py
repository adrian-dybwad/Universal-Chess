# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the status bar's time-of-day clock handles a refresh that fails."""

import time

from universalchess.epaper.clock import ClockWidget
from universalchess.tests.log_records import records_carrying

LOG_WAIT_SECONDS = 2.0
POLL_SECONDS = 0.01


def _wait_for_records_carrying(caplog, error) -> list:
    deadline = time.monotonic() + LOG_WAIT_SECONDS
    while time.monotonic() < deadline:
        records = records_carrying(caplog, error)
        if records:
            return records
        time.sleep(POLL_SECONDS)
    return records_carrying(caplog, error)


def test_a_refresh_failing_in_the_update_thread_is_logged_with_its_traceback(caplog):
    """The update thread logs a failed refresh as an error carrying the exception.

    Why: the clock's thread asks for a refresh the moment it starts and on every
    change of minute. Nothing above the thread catches a failure, so the
    thread's own handler is the only place it can be traced; it used to log the
    message alone.

    How a regression manifests: no record carries the error, because it was
    logged without its traceback, or the thread died and the failure went to
    stderr, which the board's log does not keep.
    """
    error = RuntimeError("defect refreshing the display")

    def fail_refresh(*_args, **_kwargs):
        raise error

    widget = ClockWidget(0, 0, 40, 16, fail_refresh, show_seconds=False)
    try:
        records = _wait_for_records_carrying(caplog, error)
    finally:
        widget.stop()

    assert [r.levelname for r in records] == ["ERROR"]
