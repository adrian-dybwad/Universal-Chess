# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Run ``board.eventsThread`` in the test's own thread on a fake clock.

The controller is scripted: each ``(at_seconds, action)`` step runs once on the
first key poll at or after its time, so a test can press keys or deliver piece
events through ``controller.piece_listener`` exactly as the hardware would. The
inactivity timeout is inside the warning window, so the countdown shows from
the first loop and the thread returns once the board powers off.
"""

from types import SimpleNamespace

from universalchess.board import board
from universalchess.state.system import POWER_BATTERY
from universalchess.utils.holders import Cell

TIMEOUT_SECONDS = 5


class Clock:
    """Monotonic time that advances only when the events thread sleeps."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class ScriptedController:
    """The controller as the events thread uses it: a key queue and a piece listener."""

    def __init__(self, clock, script):
        self.piece_listener = None
        self.keys = []
        self._clock = clock
        self._script = sorted(script, key=lambda step: step[0])

    def get_next_key(self, **_kwargs):
        while self._script and self._script[0][0] <= self._clock.now:
            _at, action = self._script.pop(0)
            action(self)
        return self.keys.pop(0) if self.keys else None


class Splash:
    """Stands in for the inactivity countdown splash and records its messages."""

    def __init__(self, _update, message, **_kwargs):
        self.messages = [message]

    def set_message(self, message):
        self.messages.append(message)


def prepare_events_thread(monkeypatch):
    """Install the fake clock and quiet board; return a runner for the events thread.

    The environment is patched here, before the test body runs, so a test can
    still replace one of these (``board.beep``, say) before calling the runner.
    The runner runs the thread to its power-off and returns what the default
    callback recorded as ``(value, at)``; a callback left as None records.
    """
    clock = Clock()
    monkeypatch.setattr(board.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(board.time, "sleep", clock.sleep)
    monkeypatch.setattr(
        board, "_get_system_state", lambda: SimpleNamespace(power_source=POWER_BATTERY)
    )
    monkeypatch.setattr(board, "get_inactivity_timeout", lambda: TIMEOUT_SECONDS)
    monkeypatch.setattr(board, "beep", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("universalchess.epaper.SplashScreen", Splash)

    def run(*, script=(), display=None, keycallback=None, fieldcallback=None):
        delivered = []

        def record(value):
            delivered.append((value, clock.now))

        monkeypatch.setattr(board, "_controller", Cell(ScriptedController(clock, script)))
        monkeypatch.setattr(board, "display_manager", display)
        board.eventsThread(keycallback or record, fieldcallback or record, TIMEOUT_SECONDS)
        return delivered

    return run
