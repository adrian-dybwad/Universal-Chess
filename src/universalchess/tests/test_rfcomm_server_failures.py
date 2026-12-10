# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the RFCOMM server handles a failing client link and failing callbacks.

The server owns the Bluetooth sockets and calls back into the application for
a connection, each block of data, and a disconnection. A client link that
fails is an expected condition; a defect in a callback is logged with its
traceback, and the server goes on serving the client.

PyBluez and psutil are replaced in ``sys.modules`` with fakes: the server
imports both inside its accept thread, and the fake psutil keeps the test from
killing a real process named ``rfcomm``.
"""

import sys
import threading
import time
from dataclasses import dataclass, field
from types import ModuleType, SimpleNamespace

import pytest

from universalchess.managers.rfcomm_server import RfcommServer
from universalchess.tests.log_records import records_carrying

EVENT_WAIT_SECONDS = 5.0
# How long a disconnection that should not be reported is given to appear.
DISCONNECT_SETTLE_SECONDS = 0.5
ACCEPT_TIMEOUT_SECONDS = 0.05
FIRST_DATA = b"\x21\x00"
SECOND_DATA = b"\x29\x00"


class BluetoothError(OSError):
    """PyBluez's error for a failed Bluetooth socket call."""


class AcceptTimeoutError(BluetoothError):
    """The listening socket's accept timeout, which PyBluez raises as a BluetoothError."""

    def __init__(self):
        super().__init__("timed out")


class CallbackDefectError(Exception):
    """A defect in an application callback."""


class _ClientSocket:
    """A client link that returns ``reads`` in turn, then stays open until closed.

    A read of ``b""`` is the client going away, as on a real link.
    """

    def __init__(self, reads):
        self._reads = list(reads)
        self._closed = threading.Event()
        self.send_error: BaseException | None = None
        self.close_error: BaseException | None = None
        self.sent = []

    def recv(self, _size):
        if not self._reads:
            self._closed.wait(EVENT_WAIT_SECONDS)
            return b""
        read = self._reads.pop(0)
        if isinstance(read, BaseException):
            raise read
        return read

    def send(self, data):
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(data)

    def close(self):
        self._closed.set()
        if self.close_error is not None:
            raise self.close_error


class _ServerSocket:
    """A listening socket that accepts ``client`` once, then only times out."""

    def __init__(self, client):
        self._client = client

    def bind(self, _address):
        pass

    def settimeout(self, _seconds):
        pass

    def listen(self, _backlog):
        pass

    def getsockname(self):
        return ("", 1)

    def accept(self):
        if self._client is not None:
            client, self._client = self._client, None
            return client, ("00:11:22:33:44:55", 1)
        time.sleep(ACCEPT_TIMEOUT_SECONDS)
        raise AcceptTimeoutError

    def close(self):
        pass


def _bluetooth_module(server_socket):
    module = ModuleType("bluetooth")
    module.BluetoothError = BluetoothError
    module.RFCOMM = 3
    module.PORT_ANY = 0
    module.SERIAL_PORT_CLASS = "1101"
    module.SERIAL_PORT_PROFILE = ("1101", 0x0100)
    module.BluetoothSocket = lambda _protocol: server_socket
    module.advertise_service = lambda *_args, **_kwargs: None
    return module


@dataclass
class _Session:
    """What the application saw of one client session."""

    data: list = field(default_factory=list)
    connected: threading.Event = field(default_factory=threading.Event)
    disconnected: threading.Event = field(default_factory=threading.Event)
    received_all: threading.Event = field(default_factory=threading.Event)
    expected_data: int = 0


@pytest.fixture
def serve(monkeypatch):
    """Start a server whose one client sends ``reads``; callbacks may raise."""
    servers = []

    def start(
        reads, *, connect_error=None, data_error=None, disconnect_error=None, rfcomm_manager=None
    ):
        session = _Session(expected_data=sum(isinstance(r, bytes) and r != b"" for r in reads))
        client = _ClientSocket(reads)
        monkeypatch.setitem(sys.modules, "bluetooth", _bluetooth_module(_ServerSocket(client)))
        monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(process_iter=lambda **_: []))
        monkeypatch.setattr("universalchess.managers.rfcomm_server.time.sleep", _short_sleep)

        def on_connected():
            session.connected.set()
            if connect_error is not None:
                raise connect_error

        def on_data(data):
            session.data.append(data)
            if len(session.data) == session.expected_data:
                session.received_all.set()
            if data_error is not None:
                raise data_error

        def on_disconnected():
            session.disconnected.set()
            if disconnect_error is not None:
                raise disconnect_error

        server = RfcommServer(
            device_name="UC TEST",
            on_connected=on_connected,
            on_disconnected=on_disconnected,
            on_data_received=on_data,
            rfcomm_manager=rfcomm_manager,
        )
        servers.append(server)
        server.start()
        assert session.connected.wait(EVENT_WAIT_SECONDS)
        return server, client, session

    yield start
    for server in servers:
        server.stop()


_real_sleep = time.sleep


def _eventually(predicate) -> bool:
    """Poll ``predicate``: a callback's failure is logged just after it signals the test."""
    deadline = time.monotonic() + EVENT_WAIT_SECONDS
    while not predicate():
        if time.monotonic() > deadline:
            return False
        _real_sleep(ACCEPT_TIMEOUT_SECONDS)
    return True


def _short_sleep(seconds):
    """Keep the server's settle and poll waits short; the fake sockets need none."""
    _real_sleep(min(seconds, ACCEPT_TIMEOUT_SECONDS))


@pytest.mark.parametrize(
    "goes_away",
    [
        pytest.param(b"", id="closes-the-link"),
        pytest.param(BluetoothError("Connection reset by peer"), id="link-fails"),
    ],
)
def test_a_client_that_goes_away_is_reported_disconnected(serve, goes_away):
    """A client that closes its link, or whose link fails, ends the session for the app.

    Why: the reader cleared the connected flag before its exit read it to
    decide whether to report the disconnection, so the application was never
    told; the board stayed in remote mode and pieces moved on it did nothing.
    How the regression manifests: on_disconnected is not called.
    """
    server, _client, session = serve([FIRST_DATA, goes_away])

    assert session.disconnected.wait(EVENT_WAIT_SECONDS)
    assert session.data == [FIRST_DATA]
    assert server.connected is False


def test_stopping_the_server_does_not_report_a_disconnection(serve):
    """Stopping the server ends the session without calling on_disconnected.

    Why: stop() runs at shutdown, when the application is tearing the game
    down itself. How the regression manifests: on_disconnected is called.
    """
    server, _client, session = serve([FIRST_DATA])
    assert session.received_all.wait(EVENT_WAIT_SECONDS)

    server.stop()

    assert not session.disconnected.wait(DISCONNECT_SETTLE_SECONDS)


def test_a_failing_data_callback_is_logged_and_the_next_data_still_delivered(serve, caplog):
    """A data callback that raises is logged with its traceback for each block, and reading goes on.

    Why: the reader logged one error line without the traceback. How the
    regression manifests: the second block is not delivered, or a record
    does not carry the exception.
    """
    error = CallbackDefectError("defect parsing app data")
    _server, _client, session = serve([FIRST_DATA, SECOND_DATA, b""], data_error=error)

    assert session.received_all.wait(EVENT_WAIT_SECONDS)
    assert session.disconnected.wait(EVENT_WAIT_SECONDS)
    assert session.data == [FIRST_DATA, SECOND_DATA]
    assert len(records_carrying(caplog, error)) == len(session.data)


@pytest.mark.parametrize("callback", ["connect_error", "disconnect_error"])
def test_a_failing_connection_callback_is_logged_with_its_traceback(serve, caplog, callback):
    """A connect or disconnect callback that raises is logged once with its traceback.

    Why: both were one error line without the traceback. How the regression
    manifests: the data is not delivered, the session does not end, or no
    record carries the exception.
    """
    error = CallbackDefectError(f"defect in {callback}")
    _server, _client, session = serve([FIRST_DATA, b""], **{callback: error})

    assert session.received_all.wait(EVENT_WAIT_SECONDS)
    assert session.disconnected.wait(EVENT_WAIT_SECONDS)
    assert _eventually(lambda: records_carrying(caplog, error))
    assert len(records_carrying(caplog, error)) == 1


def test_a_client_link_that_fails_ends_the_session_with_a_warning(serve, caplog):
    """A link that fails mid-read ends the session, logged as a warning.

    Why: a phone that walks out of range is not a fault of the board, but it
    was logged as an error. How the regression manifests: the session does
    not end, or an error is logged.
    """
    _server, _client, session = serve([FIRST_DATA, BluetoothError("Connection reset by peer")])

    assert session.disconnected.wait(EVENT_WAIT_SECONDS)
    assert session.data == [FIRST_DATA]
    assert any(
        r.levelname == "WARNING" and "Connection reset by peer" in r.getMessage()
        for r in caplog.records
    )
    assert [r for r in caplog.records if r.levelname == "ERROR"] == []


def test_a_send_on_a_failed_link_reports_failure_with_a_warning(serve, caplog):
    """A send the link refuses returns False and logs a warning.

    Why: the caller already reports the failed send as an error, so the
    server's own line is a warning. How the regression manifests: the OSError
    escapes, send returns True, or an error is logged.
    """
    server, client, session = serve([FIRST_DATA])
    assert session.received_all.wait(EVENT_WAIT_SECONDS)
    client.send_error = BluetoothError("Transport endpoint is not connected")

    assert server.send(SECOND_DATA) is False
    assert any(r.levelname == "WARNING" for r in caplog.records)
    assert [r for r in caplog.records if r.levelname == "ERROR"] == []


def test_a_defect_sending_is_raised(serve):
    """A send that fails with anything but a link failure raises.

    Why: the handler caught every exception and reported a failed send, so a
    defect (such as data of the wrong type) read like a dropped link. How the
    regression manifests: send returns False instead of raising.
    """
    server, client, session = serve([FIRST_DATA])
    assert session.received_all.wait(EVENT_WAIT_SECONDS)
    client.send_error = TypeError("a bytes-like object is required")

    with pytest.raises(TypeError):
        server.send(SECOND_DATA)


def test_a_client_socket_that_fails_to_close_still_stops_the_server(serve, caplog):
    """A client socket whose close fails is a warning, and the server still stops.

    Why: the close was logged as an error, though a link that already failed
    routinely fails to close. How the regression manifests: stop raises, the
    server is still running, or an error is logged.
    """
    server, client, session = serve([FIRST_DATA])
    assert session.received_all.wait(EVENT_WAIT_SECONDS)
    client.close_error = BluetoothError("Bad file descriptor")

    server.stop()

    assert server.connected is False
    assert server.client_socket is None
    assert any(
        r.levelname == "WARNING" and "Bad file descriptor" in r.getMessage() for r in caplog.records
    )
    assert [r for r in caplog.records if r.levelname == "ERROR"] == []


class _PairingManager:
    """An RfcommManager whose adapter preparation fails with ``error``."""

    def __init__(self, error):
        self._error = error
        self.pairing_started = False

    def enable_bluetooth(self):
        raise self._error

    def set_device_name(self, _name):
        raise self._error

    def start_pairing_thread(self):
        self.pairing_started = True

    def stop_pairing_thread(self):
        pass


def test_a_client_is_served_when_the_adapter_cannot_be_prepared(serve, caplog):
    """A ``bluetoothctl`` that cannot run leaves the server accepting clients.

    Why: the manager raises when it cannot power the adapter or set its name,
    and the server let that end its setup thread: it reported itself running
    but never opened its socket, so a phone already paired could not connect.

    How a regression manifests: the client is never connected (the fixture's
    wait fails), pairing is not started, or the failure is not named in a
    warning.
    """
    error = FileNotFoundError(2, "No such file or directory")
    manager = _PairingManager(error)

    _server, _client, session = serve([FIRST_DATA], rfcomm_manager=manager)

    assert session.received_all.wait(EVENT_WAIT_SECONDS)
    assert manager.pairing_started is True
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert [str(error) in r.getMessage() for r in warnings] == [True]
