# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Holders for process-wide values, in place of module globals and ``global``.

``Lazy`` holds one shared instance, built on first use. It replaces the
module-global singleton::

    _instance = None

    def get_thing():
        global _instance
        if _instance is None:   # two threads can both see None here
            _instance = Thing() # and each build one
        return _instance

The check and the build run under one lock, so concurrent first calls share
one instance; and the holder is an object, so the getter and the reset
function need no ``global`` statement.

``Cell`` holds a value a setter assigns and other functions read, in place of
a module global that every writer had to declare ``global``.
"""

import threading
from collections.abc import Callable
from contextlib import AbstractContextManager


class Lazy[T]:
    """Holds the one instance ``factory`` builds, building it when first asked for."""

    def __init__(
        self,
        factory: Callable[[], T],
        lock: AbstractContextManager | None = None,
    ) -> None:
        """Create an empty holder.

        Args:
            factory: Builds the instance. Called at most once per empty holder.
            lock: The mutex guarding the build. Injected only so a test can
                hold a build open while a second caller waits, which is the
                interleaving the lock exists for and cannot be produced by
                timing alone.

        """
        self._factory = factory
        self._lock = lock if lock is not None else threading.Lock()
        self._value: T | None = None

    def get(self) -> T:
        """Return the instance, building it if the holder is empty."""
        value = self._value
        if value is not None:
            return value
        with self._lock:
            if self._value is None:
                self._value = self._factory()
            return self._value

    def current(self) -> T | None:
        """Return the instance if one has been built or installed, without building."""
        return self._value

    def replace(self, value: T) -> T:
        """Install ``value`` as the instance and return it."""
        with self._lock:
            self._value = value
        return value

    def clear(self) -> None:
        """Forget the instance; the next ``get`` builds a new one."""
        with self._lock:
            self._value = None


class Cell[T]:
    """Holds one value, replaced by ``set`` and read by ``get``.

    Takes no lock: ``set`` is a single attribute assignment, so a concurrent
    reader sees either the previous value or the new one. A caller that reads,
    decides and writes back needs its own lock around all three.
    """

    def __init__(self, initial: T) -> None:
        """Create a cell holding ``initial``, which may be None or any falsy value."""
        self._value = initial

    def get(self) -> T:
        """Return the value most recently set, or the initial value."""
        return self._value

    def set(self, value: T) -> None:
        """Replace the value."""
        self._value = value
