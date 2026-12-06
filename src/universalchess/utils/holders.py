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
"""

import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Generic, TypeVar

T = TypeVar("T")


class Lazy(Generic[T]):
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
