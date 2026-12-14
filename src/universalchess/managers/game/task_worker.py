# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Serial task worker used by GameManager.

GameManager has to execute a variety of side-effects (DB writes, callbacks, board I/O)
in strict order, even when multiple physical-board events arrive rapidly.

This worker provides:
- a single FIFO queue
- a single daemon thread that executes tasks sequentially
- a stop event shared with the owning manager for coordinated shutdown
"""

import queue
import threading
from collections.abc import Callable

from universalchess.board.logging import log


class GameTaskWorker:
    """Runs queued callables sequentially on a background thread."""

    def __init__(self, stop_event: threading.Event, name: str = "GameManager-TaskWorker"):
        self._stop_event = stop_event
        self._name = name
        self._queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the worker thread (idempotent)."""
        if self._thread is not None and self._thread.is_alive():
            return

        def worker():
            while not self._stop_event.is_set():
                try:
                    task = self._queue.get(timeout=0.1)
                except queue.Empty:  # noqa: S112 - the timeout is the idle poll that rechecks the stop event
                    continue

                try:
                    task()
                except Exception:
                    # Each task is the boundary for what it calls: one move's
                    # failing work must not stop every later move's.
                    log.exception("[GameTaskWorker] Error executing task")
                finally:
                    self._queue.task_done()

        self._thread = threading.Thread(target=worker, daemon=True, name=self._name)
        self._thread.start()

    def submit(self, task: Callable[[], None]) -> None:
        """Submit a task to be executed in FIFO order."""
        self._queue.put(task)


__all__ = ["GameTaskWorker"]
