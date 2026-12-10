# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for GameTaskWorker, the thread that runs a game's post-move work in order.

Each task is the boundary for whatever it calls: a task that raises is logged
with its traceback and the next task still runs, so one failing move's work
cannot stop every later move's database write and callbacks.
"""

import threading

from universalchess.managers.game.task_worker import GameTaskWorker

TASK_WAIT_SECONDS = 2.0


class TaskDefectError(RuntimeError):
    """Stands in for a programming error inside a task."""


def test_a_failing_task_is_logged_with_its_traceback_and_the_next_task_runs(caplog):
    """A raising task does not stop the worker, and its error says where it came from.

    How the regression manifests: the second task never runs (the worker
    died), or the record carries no exc_info (the one-line "Error executing
    task" it used to be).
    """
    stop = threading.Event()
    worker = GameTaskWorker(stop_event=stop)
    defect = TaskDefectError("task bug")
    second_ran = threading.Event()

    def failing_task():
        raise defect

    worker.start()
    try:
        worker.submit(failing_task)
        worker.submit(second_ran.set)
        assert second_ran.wait(TASK_WAIT_SECONDS)
    finally:
        stop.set()

    assert [r.exc_info[1] for r in caplog.records if r.exc_info] == [defect]
