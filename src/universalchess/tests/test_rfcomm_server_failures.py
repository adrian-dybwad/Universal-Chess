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

    def start(reads, *, connect_error=None, data_error=None, disconnect_error=None):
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
        )
        servers.append(server)
        server.start()
        assert session.connected.wait(EVENT_WAIT_SECONDS)
        return server, client, session

    yield start
    for server in servers:
        server.stop()


_real_sleep = time.sleep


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
