# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""An optional step at web start-up never stops the app, and a defect keeps its traceback.

Why these tests exist:
    The web app reconciles the USB gadget mode and starts the legacy-CA probe
    listener while it is imported. Each ran in a ``try`` that caught every
    exception: the gadget logged one debug line, the probe one warning, so a
    defect in either read like a board without the helper or an unreadable
    probe key, with no traceback to locate it.

How a regression manifests:
    The step's exception escapes (the web app does not start), an expected
    failure carries a traceback, or a defect is logged without one.
"""

import logging

import pytest

from universalchess.web.start_up_steps import run_start_up_step

LOGGER_NAME = "universalchess.tests.start_up"
FAILURE_MESSAGE = "Legacy CA probe listener not started"


class _StartUpDefectError(Exception):
    """A failure no start-up step expects, standing in for a defect."""


def _raise(error):
    def step():
        raise error

    return step


@pytest.fixture
def records(caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    return lambda: [r for r in caplog.records if r.name == LOGGER_NAME]


def test_a_step_that_succeeds_returns_its_value_and_logs_nothing(records):
    # The reconcile step's True ("reconciled") is what the app logs on, so the
    # value must come back; a wrapper that dropped it would lose that line.
    result = run_start_up_step(
        lambda: True,
        failure_message=FAILURE_MESSAGE,
        logger=logging.getLogger(LOGGER_NAME),
        expected=(OSError,),
    )

    assert result is True
    assert records() == []


@pytest.mark.parametrize(
    ("error", "level", "has_traceback"),
    [
        (OSError("probe key unreadable"), logging.WARNING, False),
        (_StartUpDefectError(), logging.ERROR, True),
    ],
    ids=["expected", "defect"],
)
def test_a_failing_step_is_one_record_and_only_a_defect_carries_a_traceback(
    records, error, level, has_traceback
):
    # The expected failure names its cause in one warning; a defect is an error
    # whose exc_info is the defect itself. Either way the step returns None and
    # nothing escapes, which is what keeps the web app serving.
    result = run_start_up_step(
        _raise(error),
        failure_message=FAILURE_MESSAGE,
        logger=logging.getLogger(LOGGER_NAME),
        expected=(OSError,),
    )

    assert result is None
    (record,) = records()
    assert record.levelno == level
    if has_traceback:
        assert record.getMessage() == FAILURE_MESSAGE
        assert record.exc_info[1] is error
    else:
        assert record.getMessage() == f"{FAILURE_MESSAGE}: probe key unreadable"
        assert record.exc_info is None


def test_a_step_with_no_expected_failure_logs_every_failure_as_a_defect(records):
    # The gadget service handles its own command failures, so nothing it raises
    # is expected; an OSError reaching this point must still carry a traceback.
    error = OSError("raised past the service's own handling")

    run_start_up_step(
        _raise(error),
        failure_message="USB gadget mode not reconciled",
        logger=logging.getLogger(LOGGER_NAME),
    )

    (record,) = records()
    assert record.levelno == logging.ERROR
    assert record.exc_info[1] is error
