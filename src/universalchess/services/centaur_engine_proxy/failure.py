# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The report the engine proxy sends the board when Centaur's engine dies.

The DGT Centaur software does not exit when its engine does: it waits, before
it has painted anything, so the board's launch splash stays up and Universal
Chess stays stopped. The proxy is the only process that sees the engine exit,
and the board process is the only one that can stop Centaur and come back, so
the proxy sends ``ENGINE_FAILED_COMMAND`` over the board-command socket and the
board's ``EngineFailureMonitor`` acts on it.

The report arrives on a socket any local process can write to, so the board
reads only the exit status from it, and only when that is an integer in a
process's exit-status range. The engine is named from the board's own
Original Centaur setting.
"""

import threading
from collections.abc import Callable, Mapping

from universalchess.board.logging import log

ENGINE_FAILED_COMMAND = "centaur_engine_failed"
EXIT_STATUS_PARAM = "exit_status"

# Exit statuses a process can report: 0..255 from exit(), or the negated
# signal number for a process a signal killed.
_EXIT_STATUS_RANGE = range(-255, 256)

ENGINE_FAILED_EVENT = (
    "Original Centaur was stopped because its engine, {engine}, exited ({status}). "
    "Install the engine again in Settings > Chess Engines, or choose another engine "
    "in Settings > Original Centaur."
)
ENGINE_MISSING_EVENT = (
    "Original Centaur was not started because its engine, {engine}, is not installed. "
    "Install it in Settings > Chess Engines, or choose another engine in "
    "Settings > Original Centaur."
)


def exit_status_from(report: Mapping[str, object]) -> int | None:
    """Return the report's exit status, or None when it is not a usable one.

    ``bool`` is rejected explicitly because it is a subclass of ``int``.
    """
    status = report.get(EXIT_STATUS_PARAM)
    if isinstance(status, bool) or not isinstance(status, int):
        return None
    return status if status in _EXIT_STATUS_RANGE else None


def engine_failed_event(engine: str, exit_status: int | None) -> str:
    """Event Log text for an engine that exited during a session."""
    status = "exit status unknown" if exit_status is None else f"exit status {exit_status}"
    return ENGINE_FAILED_EVENT.format(engine=engine, status=status)


def engine_missing_event(engine: str) -> str:
    """Event Log text for a launch refused because the engine is not installed."""
    return ENGINE_MISSING_EVENT.format(engine=engine)


class EngineFailureMonitor:
    """One Original Centaur session's engine-failure state, on the board side.

    ``report`` records the failure in the Event Log and stops Centaur through
    ``stop_centaur_fn``. A stuck Centaur makes no save, so the stop is direct,
    not the native exit. Repeated reports stop it once. ``failed`` tells the
    launch, after Centaur has exited, which splash to show. A monitor is made
    per session so a failure cannot outlive the session it happened in.
    """

    def __init__(
        self,
        engine_display_name: str,
        stop_centaur_fn: Callable[[], None],
        log_event_fn: Callable[..., object],
    ) -> None:
        """Watch a session that plays ``engine_display_name``."""
        self.engine_display_name = engine_display_name
        self._stop_centaur = stop_centaur_fn
        self._log_event = log_event_fn
        self._lock = threading.Lock()
        self._failed = False

    @property
    def failed(self) -> bool:
        """Whether the engine was reported to have exited during the session."""
        with self._lock:
            return self._failed

    def report(self, report: Mapping[str, object]) -> None:
        """Act on one ``ENGINE_FAILED_COMMAND`` report from the engine proxy."""
        with self._lock:
            if self._failed:
                return
            self._failed = True
        message = engine_failed_event(self.engine_display_name, exit_status_from(report))
        log.error("[centaur] %s", message)
        self._log_event("centaur", message, level="error")
        self._stop_centaur()
