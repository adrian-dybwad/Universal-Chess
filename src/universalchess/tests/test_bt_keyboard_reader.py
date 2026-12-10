# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the Bluetooth keyboard reader thread's failure handling.

The reader discovers ``/dev/input`` keyboards through ``evdev``, which these
tests replace with a fake module in ``sys.modules`` (the reader imports it
lazily). Each fake device's ``fileno`` is the read end of a real pipe, so the
reader's ``select`` runs against the OS and returns nothing until its poll
interval elapses, which drives the device re-scan.

Why these exist: the evdev calls fail with ``OSError`` for expected reasons (a
node vanishing as a keyboard disconnects, a node the service cannot open), and
those must be skipped with the reader carrying on. Anything else is a defect and
must reach the reader thread's boundary, logged with its traceback, instead of
being skipped as if the node were unreadable. The two application callbacks are
boundaries of their own: a defect there is logged with its traceback and the
reader keeps going.
"""

import os
import sys
import threading
import time
from types import ModuleType, SimpleNamespace

import pytest

from universalchess.managers.bt_keyboard import BluetoothKeyboardManager
from universalchess.tests.log_records import records_carrying

EV_KEY = 1
KEY_A = 30
KEY_Z = 44
KEY_UP = 103
VALUE_PRESS = 1
KEYBOARD_KEYS = [KEY_A, KEY_Z]
POLL_SECONDS = 0.01
WAIT_SECONDS = 2.0
KEYBOARD_PATH = "/dev/input/event3"


class _ReaderDefectError(Exception):
    """A defect in code the reader runs, distinct from an unreadable device node."""


class _FakeDevice:
    """An evdev ``InputDevice`` whose fd is a pipe, with injectable failures."""

    def __init__(self, path, keys=(), capabilities_error=None, close_error=None):
        self.path = path
        self.name = f"Fake keyboard {path}"
        self._keys = list(keys)
        self._capabilities_error = capabilities_error
        self._close_error = close_error
        self._read_fd, self._write_fd = os.pipe()
        self.closed = threading.Event()

    def fileno(self):
        return self._read_fd

    def capabilities(self):
        if self._capabilities_error is not None:
            raise self._capabilities_error
        return {EV_KEY: self._keys}

    def read(self):
        return []

    def close(self):
        self.closed.set()
        if self._close_error is not None:
            raise self._close_error

    def release(self):
        os.close(self._read_fd)
        os.close(self._write_fd)


class _FakeEvdev:
    """The ``evdev`` module, whose ``list_devices`` answers from a script then repeats the last."""

    def __init__(self, scans, devices):
        self._scans = list(scans)
        self._devices = devices
        self.scan_count = 0

    def list_devices(self):
        self.scan_count += 1
        answer = self._scans[0] if len(self._scans) == 1 else self._scans.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def open(self, path):
        device = self._devices[path]
        if isinstance(device, BaseException):
            raise device
        return device

    def module(self):
        evdev = ModuleType("evdev")
        evdev.list_devices = self.list_devices
        evdev.InputDevice = self.open
        evdev.ecodes = SimpleNamespace(EV_KEY=EV_KEY, KEY_A=KEY_A, KEY_Z=KEY_Z)
        return evdev


@pytest.fixture
def devices():
    """Fake devices created by a test, their pipes closed afterwards."""
    created = []

    def make(*args, **kwargs):
        device = _FakeDevice(*args, **kwargs)
        created.append(device)
        return device

    yield make
    for device in created:
        device.release()


@pytest.fixture
def run_reader(monkeypatch):
    """Start a manager reading through ``fake_evdev``; stop it at teardown."""
    managers = []

    def run(fake_evdev, **kwargs):
        monkeypatch.setitem(sys.modules, "evdev", fake_evdev.module())
        manager = BluetoothKeyboardManager(
            on_button=lambda _key: None, poll_interval_seconds=POLL_SECONDS, **kwargs
        )
        managers.append(manager)
        manager.start()
        return manager

    yield run
    for manager in managers:
        manager.stop()


def _wait_for(condition):
    """Poll ``condition`` until it is truthy or ``WAIT_SECONDS`` pass; return its last value."""
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        result = condition()
        if result or time.monotonic() >= deadline:
            return result
        time.sleep(POLL_SECONDS)


def test_a_device_node_that_cannot_be_opened_is_skipped(devices, run_reader):
    # Why: the service may lack permission on a node, or the node vanishes
    # between listing and opening. Manifests as the reader stopping instead of
    # opening the keyboard once the node becomes readable.
    keyboard = devices(KEYBOARD_PATH, keys=KEYBOARD_KEYS)
    connected = threading.Event()
    fake = _FakeEvdev(scans=[[KEYBOARD_PATH]], devices={KEYBOARD_PATH: keyboard})
    fake.open = _open_failing_once(fake.open, PermissionError("denied"))

    run_reader(fake, on_keyboard_connected=connected.set)

    assert connected.wait(WAIT_SECONDS)


def _open_failing_once(open_device, error):
    failures = [error]

    def open_once(path):
        if failures:
            raise failures.pop()
        return open_device(path)

    return open_once


def test_a_device_list_that_fails_is_retried_on_the_next_scan(devices, run_reader):
    # Why: listing stats each node, which races with a keyboard disconnecting.
    # Manifests as the reader stopping instead of finding the keyboard later.
    keyboard = devices(KEYBOARD_PATH, keys=KEYBOARD_KEYS)
    connected = threading.Event()
    fake = _FakeEvdev(
        scans=[FileNotFoundError(KEYBOARD_PATH), [KEYBOARD_PATH]],
        devices={KEYBOARD_PATH: keyboard},
    )

    run_reader(fake, on_keyboard_connected=connected.set)

    assert connected.wait(WAIT_SECONDS)


def test_a_device_whose_capabilities_cannot_be_read_is_closed_as_not_a_keyboard(
    devices, run_reader
):
    # Why: the capabilities ioctl fails on a node that went away; such a node
    # is not a keyboard, and closing it may fail too. Manifests as the reader
    # stopping, the node left open, or the node treated as a keyboard.
    node = devices(
        KEYBOARD_PATH,
        capabilities_error=OSError("No such device"),
        close_error=OSError("Bad file descriptor"),
    )
    connected = threading.Event()
    fake = _FakeEvdev(scans=[[KEYBOARD_PATH]], devices={KEYBOARD_PATH: node})

    run_reader(fake, on_keyboard_connected=connected.set)

    assert node.closed.wait(WAIT_SECONDS)
    scans_after_close = fake.scan_count
    assert _wait_for(lambda: fake.scan_count > scans_after_close)
    assert not connected.is_set()


def _defect_listing(_devices, error):
    return _FakeEvdev(scans=[error], devices={})


def _defect_opening(_devices, error):
    return _FakeEvdev(scans=[[KEYBOARD_PATH]], devices={KEYBOARD_PATH: error})


def _defect_reading_capabilities(devices, error):
    node = devices(KEYBOARD_PATH, capabilities_error=error)
    return _FakeEvdev(scans=[[KEYBOARD_PATH]], devices={KEYBOARD_PATH: node})


def _defect_closing(devices, error):
    # A node that is not a keyboard is closed at once, which reaches close().
    node = devices(KEYBOARD_PATH, capabilities_error=OSError("gone"), close_error=error)
    return _FakeEvdev(scans=[[KEYBOARD_PATH]], devices={KEYBOARD_PATH: node})


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(_defect_listing, id="list"),
        pytest.param(_defect_opening, id="open"),
        pytest.param(_defect_reading_capabilities, id="capabilities"),
        pytest.param(_defect_closing, id="close"),
    ],
)
def test_a_defect_in_an_evdev_call_reaches_the_reader_boundary_with_its_traceback(
    devices, run_reader, caplog, build
):
    # Why: each evdev call caught every exception, so a defect read as an
    # unreadable node: a debug line at most, and the reader carried on. Only
    # OSError is that condition now. Manifests as no record carrying the
    # defect's traceback.
    error = _ReaderDefectError("bug")

    run_reader(build(devices, error))

    assert _wait_for(lambda: records_carrying(caplog, error))


def _raiser(error):
    def raise_error(*_args, **_kwargs):
        raise error

    return raise_error


def test_a_defect_in_the_keyboard_connected_callback_is_logged_and_reading_continues(
    devices, run_reader, caplog
):
    # Why: the callback is the application's (it dismisses the pairing
    # passkey); a defect there is a boundary failure, logged with its traceback,
    # and the keyboard must still be read. It was logged without a traceback
    # (TRY400). Manifests as no record carrying the traceback, or the reader
    # stopping.
    error = _ReaderDefectError("bug")
    keyboard = devices(KEYBOARD_PATH, keys=KEYBOARD_KEYS)
    fake = _FakeEvdev(scans=[[KEYBOARD_PATH]], devices={KEYBOARD_PATH: keyboard})

    run_reader(fake, on_keyboard_connected=_raiser(error))

    assert _wait_for(lambda: records_carrying(caplog, error))
    scans_after_callback = fake.scan_count
    assert _wait_for(lambda: fake.scan_count > scans_after_callback)
    assert not keyboard.closed.is_set()


def test_a_defect_in_the_button_callback_is_logged_and_later_keys_still_arrive(caplog):
    # Why: the button callback is the application's key handler; a defect in
    # it must not stop the keyboard, and must be findable. It was logged
    # without a traceback (TRY400). Manifests as no record carrying the
    # traceback, or the second key press not delivered.
    error = _ReaderDefectError("bug")
    outcomes = [error, None]
    delivered = []

    def on_button(key):
        outcome = outcomes.pop(0)
        if outcome is not None:
            raise outcome
        delivered.append(key)

    manager = BluetoothKeyboardManager(on_button=on_button, resolve_button=lambda name: name)

    manager.handle_event(KEY_UP, VALUE_PRESS)
    manager.handle_event(KEY_UP, VALUE_PRESS)

    assert len(records_carrying(caplog, error)) == 1
    assert delivered == ["UP"]
