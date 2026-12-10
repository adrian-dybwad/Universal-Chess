# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""``Lazy`` holds one shared instance, built on first use; ``Cell`` holds a set value.

``Lazy`` replaces the module-global singletons (``_instance = None`` plus a
getter with ``global _instance``). The getters tested ``_instance is None`` and
built without a lock, so two threads asking at once could each build one and
keep different objects. ``Cell`` replaces the globals a setter assigns, which
needed a ``global`` statement in every function that wrote them.
"""

import threading

import pytest

from universalchess.utils.holders import Cell, Lazy

THREAD_WAIT_SECONDS = 5.0


class _CountingFactory:
    """Builds a fresh object per call and counts the calls."""

    def __init__(self):
        self.calls = 0

    def __call__(self) -> object:
        self.calls += 1
        return object()


def test_the_first_get_builds_and_later_gets_return_the_same_instance():
    """Nothing is built until asked for, then one instance is shared.

    Why: the singletons are built lazily because some build engines or read
    files. How a regression manifests: the factory runs at construction, runs
    again on the second get, or the two gets return different objects.
    """
    factory = _CountingFactory()
    lazy = Lazy(factory)
    assert factory.calls == 0
    assert lazy.current() is None

    first = lazy.get()
    second = lazy.get()

    assert first is second
    assert lazy.current() is first
    assert factory.calls == 1


def test_replace_installs_the_given_instance_and_clear_forgets_it():
    """``replace`` is what the reset functions do; ``clear`` defers the rebuild.

    Why: the reset functions swap in a fresh instance (tests, settings reload)
    and the registries drop their cache so the next access rediscovers. How a
    regression manifests: get returns the old instance after replace, or the
    cleared value survives and no rebuild happens.
    """
    factory = _CountingFactory()
    lazy = Lazy(factory)
    built = lazy.get()
    replacement = object()

    assert lazy.replace(replacement) is replacement
    assert lazy.get() is replacement

    lazy.clear()
    assert lazy.current() is None
    rebuilt = lazy.get()
    assert rebuilt is not replacement
    assert rebuilt is not built
    assert factory.calls == 2


class _AnnouncingLock:
    """A lock that signals when a second thread starts waiting for it."""

    def __init__(self):
        self._lock = threading.Lock()
        self._entries = 0
        self.second_entry = threading.Event()

    def __enter__(self):
        self._entries += 1
        if self._entries >= 2:
            self.second_entry.set()
        self._lock.acquire()
        return self

    def __exit__(self, *_exc):
        self._lock.release()


def test_two_threads_asking_at_once_share_one_instance():
    """A get that arrives while another is building waits for that build.

    Why: the unlocked check-then-build let two threads each build an instance;
    the one discarded kept its own observers and stopped seeing updates. The
    first factory call is held open until the second thread is waiting on the
    lock, so the overlap is produced, not hoped for. How a regression
    manifests: the factory runs twice, or the threads hold different objects.
    """
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def slow_factory() -> object:
        calls.append(threading.current_thread().name)
        entered.set()
        release.wait(THREAD_WAIT_SECONDS)
        return object()

    lock = _AnnouncingLock()
    lazy = Lazy(slow_factory, lock=lock)
    results = {}

    def ask(name: str) -> None:
        results[name] = lazy.get()

    first = threading.Thread(target=ask, args=("first",), name="first")
    second = threading.Thread(target=ask, args=("second",), name="second")
    first.start()
    assert entered.wait(THREAD_WAIT_SECONDS)
    second.start()
    assert lock.second_entry.wait(THREAD_WAIT_SECONDS)
    release.set()
    first.join(THREAD_WAIT_SECONDS)
    second.join(THREAD_WAIT_SECONDS)

    assert calls == ["first"]
    assert results["first"] is results["second"]


INITIAL_VALUES = [
    pytest.param(None, id="none"),
    pytest.param(False, id="false"),
    pytest.param(0, id="zero"),
]


@pytest.mark.parametrize("initial", INITIAL_VALUES)
def test_a_cell_reads_its_initial_value_until_set_and_then_the_value_set(initial):
    """A cell answers its initial value, then the latest ``set``.

    Why: the setter-style globals start as None, False or 0 and are written by
    one function and read by others. The falsy initials are the edge: a cell
    that treated a falsy value as unset would hand back something else. How a
    regression manifests: the initial value is not returned as given, or a read
    after ``set`` returns the previous value.
    """
    cell = Cell(initial)
    assert cell.get() is initial

    first, second = object(), object()
    cell.set(first)
    assert cell.get() is first
    cell.set(second)
    assert cell.get() is second
    cell.set(initial)
    assert cell.get() is initial
