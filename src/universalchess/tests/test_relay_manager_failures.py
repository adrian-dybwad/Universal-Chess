# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the relay manager handles a failing shadow-target link and failing callbacks.

The relay manager connects to a real board (the shadow target) and hands each
block of data it sends to the application. A link that fails is an expected
condition; a defect in a callback is logged with its traceback, and the relay
goes on delivering data. A defect anywhere else raises.

PyBluez and the pairing manager are replaced on the module, and its receiver
thread is held until the test runs it, so each case runs in a fixed order.
"""

from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from universalchess.managers import relay
from universalchess.managers.relay import RelayManager
from universalchess.tests.log_records import records_carrying

TARGET_ADDRESS = "00:11:22:33:44:55"
TARGET_PORT = 1
FIRST_DATA = b"\x21\x00"
SECOND_DATA = b"\x29\x00"


class BluetoothError(OSError):
    """PyBluez's error for a failed Bluetooth socket call."""


class CallbackDefectError(Exception):
    """A defect in an application callback."""


class _Socket:
    """A shadow-target link that returns ``reads`` in turn, then ``b""`` (the target gone)."""

    def __init__(self, reads=()):
        self._reads = list(reads)
        self.connect_error: BaseException | None = None
        self.send_error: BaseException | None = None
        self.closed = False
        self.sent = []

    def connect(self, _address):
        if self.connect_error is not None:
            raise self.connect_error

    def recv(self, _size):
        read = self._reads.pop(0) if self._reads else b""
        if isinstance(read, BaseException):
            raise read
        return read

    def send(self, data):
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(data)

    def close(self):
        self.closed = True


@dataclass
class _Target:
    """The shadow target as the relay sees it, and what the application received."""

    socket: _Socket
    scan_error: BaseException | None = None
    data_error: BaseException | None = None
    disconnect_error: BaseException | None = None
    data: list = field(default_factory=list)
    disconnections: int = 0
    receivers: list = field(default_factory=list)

    def on_data(self, data):
        self.data.append(data)
        if self.data_error is not None:
            raise self.data_error

    def on_disconnected(self):
        self.disconnections += 1
        if self.disconnect_error is not None:
            raise self.disconnect_error

    def run_receiver(self):
        (receiver,) = self.receivers
        receiver()


@pytest.fixture
def target(monkeypatch):
    """A shadow target found among known devices, offering RFCOMM on TARGET_PORT."""
    built = _Target(socket=_Socket())

    def discover_devices(**_kwargs):
        raise built.scan_error

    def find_device_by_name(_name):
        return None if built.scan_error is not None else TARGET_ADDRESS

    def thread(target, daemon, name):
        del daemon, name
        return SimpleNamespace(start=lambda: built.receivers.append(target))

    monkeypatch.setattr(
        relay,
        "bluetooth",
        SimpleNamespace(
            BluetoothError=BluetoothError,
            RFCOMM=3,
            BluetoothSocket=lambda _protocol: built.socket,
            discover_devices=discover_devices,
            find_service=lambda **_kwargs: [{"protocol": "RFCOMM", "port": TARGET_PORT}],
        ),
    )
    monkeypatch.setattr(
        relay, "RfcommManager", lambda: SimpleNamespace(find_device_by_name=find_device_by_name)
    )
    monkeypatch.setattr(relay, "threading", SimpleNamespace(Thread=thread))
    return built


def _relay_to(target):
    return RelayManager(on_data_from_target=target.on_data, on_disconnected=target.on_disconnected)


def _levels(caplog, text):
    return [r.levelname for r in caplog.records if text in r.getMessage()]


def test_a_shadow_link_that_fails_ends_the_session_with_a_warning(target, caplog):
    """A link that fails mid-read ends the relay session, logged as a warning.

    Why: a shadow target that goes out of range is not a fault of the board,
    but it was logged as an error. How the regression manifests: the
    disconnection is not reported, or the failure is logged as an error.
    """
    error = BluetoothError("Connection reset by peer")
    target.socket = _Socket([FIRST_DATA, error])
    manager = _relay_to(target)
    assert manager.connect() is True

    target.run_receiver()

    assert target.data == [FIRST_DATA]
    assert target.disconnections == 1
    assert manager.connected is False
    assert _levels(caplog, str(error)) == ["WARNING"]


def test_a_failing_data_callback_is_logged_and_the_next_data_still_delivered(target, caplog):
    """A data callback that raises is logged with its traceback; later data is still delivered.

    Why: the callback's failure was one error line, and it ended the relay
    session. How the regression manifests: the second block is not
    delivered, or no record carries the exception for each block.
    """
    error = CallbackDefectError("defect forwarding shadow data")
    target.socket = _Socket([FIRST_DATA, SECOND_DATA])
    target.data_error = error
    manager = _relay_to(target)
    assert manager.connect() is True

    target.run_receiver()

    assert target.data == [FIRST_DATA, SECOND_DATA]
    assert target.disconnections == 1
    assert len(records_carrying(caplog, error)) == len(target.data)


def test_a_failing_disconnect_callback_is_logged_with_its_traceback(target, caplog):
    """A disconnect callback that raises is logged once with its traceback.

    Why: it ran in the receiver thread's ``finally`` with nothing around it,
    so its failure left the thread and missed the log. How the regression
    manifests: running the receiver raises, or no record carries the error.
    """
    error = CallbackDefectError("defect handling disconnection")
    target.socket = _Socket([FIRST_DATA])
    target.disconnect_error = error
    manager = _relay_to(target)
    assert manager.connect() is True

    target.run_receiver()

    assert target.disconnections == 1
    assert len(records_carrying(caplog, error)) == 1


def test_a_connection_the_target_refuses_closes_its_socket(target, caplog):
    """A refused connection returns False, closes the socket, and logs one error naming why.

    Why: the socket was kept on the manager unconnected and never closed, and
    the error was logged twice, once as a bare traceback. How the regression
    manifests: the socket is still open, or the error is not logged exactly
    once, without a traceback.
    """
    error = BluetoothError("Connection refused")
    target.socket.connect_error = error

    manager = _relay_to(target)

    assert manager.connect() is False
    assert target.socket.closed is True
    assert manager.connected is False
    assert _levels(caplog, str(error)) == ["ERROR"]
    assert [r for r in caplog.records if r.exc_info] == []


def test_a_scan_that_fails_is_logged_once(target, caplog):
    """A device scan that fails returns False and logs one error naming why.

    Why: the error was logged twice, once as a bare traceback, though an
    adapter that cannot scan is a condition, not a defect. How the regression
    manifests: connect raises, or the error is not logged exactly once,
    without a traceback.
    """
    error = BluetoothError("No such device")
    target.scan_error = error

    manager = _relay_to(target)

    assert manager.connect() is False
    assert _levels(caplog, str(error)) == ["ERROR"]
    assert [r for r in caplog.records if r.exc_info] == []


def test_a_send_on_a_failed_link_reports_failure_with_a_warning(target, caplog):
    """A send the link refuses returns False, ends the session, and logs a warning.

    Why: a failed link is not a fault of the board, but it was logged as an
    error. How the regression manifests: the OSError escapes, send returns
    True, the manager still reads as connected, or an error is logged.
    """
    error = BluetoothError("Transport endpoint is not connected")
    manager = _relay_to(target)
    assert manager.connect() is True
    target.socket.send_error = error

    assert manager.send_to_target(FIRST_DATA) is False
    assert manager.connected is False
    assert _levels(caplog, str(error)) == ["WARNING"]


def test_a_defect_sending_is_raised(target):
    """A send that fails with anything but a link failure raises.

    Why: the handler caught every exception and reported a failed send, so a
    defect (such as data of the wrong type) read like a dropped link. How the
    regression manifests: send_to_target returns False instead of raising.
    """
    manager = _relay_to(target)
    assert manager.connect() is True
    target.socket.send_error = TypeError("a bytes-like object is required")

    with pytest.raises(TypeError):
        manager.send_to_target(FIRST_DATA)
