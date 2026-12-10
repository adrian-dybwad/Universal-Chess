# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Waiting for a frame the e-paper scheduler queued.

Callers wait briefly so a widget is on the panel before they take input, and go
on when it is late. The scheduler resolves every render future with a status
string and never with an exception, so a timeout is the only expected failure.
"""

import logging
from concurrent.futures import Future

import pytest

from universalchess.epaper.framework.render_wait import wait_for_render

INSTANT_TIMEOUT_SECONDS = 0.01
DESCRIPTION = "Keyboard widget"


class RenderDefectError(RuntimeError):
    """Stands in for a programming error raised through a render future."""


def _resolved(status):
    future = Future()
    future.set_result(status)
    return future


@pytest.mark.parametrize("status", ["full", "partial", "coalesced", "shutdown"])
def test_a_resolved_render_is_reported_as_rendered(status):
    """Every status the scheduler resolves with counts as rendered.

    How the regression manifests: False for a status, which callers would read
    as the frame being late.
    """
    assert wait_for_render(_resolved(status), INSTANT_TIMEOUT_SECONDS, DESCRIPTION) is True


def test_no_promise_is_not_rendered():
    """A display path that queued nothing returns None; there is nothing to wait for.

    How the regression manifests: AttributeError on ``None.result``.
    """
    assert wait_for_render(None, INSTANT_TIMEOUT_SECONDS, DESCRIPTION) is False


def test_a_late_render_is_not_an_error(caplog):
    """A frame still pending at the timeout returns False and logs at debug.

    Why: the panel takes up to seconds per refresh, so lateness is routine and
    the caller continues. How the regression manifests: TimeoutError escapes,
    or the timeout is logged above debug.
    """
    caplog.set_level(logging.DEBUG, logger="universalchess.epaper.framework.render_wait")

    assert wait_for_render(Future(), INSTANT_TIMEOUT_SECONDS, DESCRIPTION) is False
    assert [(r.levelno, DESCRIPTION in r.getMessage()) for r in caplog.records] == [
        (logging.DEBUG, True)
    ]


def test_a_defect_raised_through_the_future_propagates():
    """Only a timeout is absorbed; anything else reaches the caller.

    Why: every wait site caught ``Exception``, so a defect surfaced through a
    future would have been logged at debug as a slow render. How the regression
    manifests: False instead of the exception.
    """
    future = Future()
    future.set_exception(RenderDefectError())

    with pytest.raises(RenderDefectError):
        wait_for_render(future, INSTANT_TIMEOUT_SECONDS, DESCRIPTION)
