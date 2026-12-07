"""Tests for how the Pi-side VM serial relay server stops.

The server relays the board's ``/dev/ttyS0`` to a VM over TCP. Its signal
handler is the only way it is stopped, and it may arrive while the main thread
is blocked in ``accept``, where no loop flag is ever checked.
"""

import importlib.util
import signal
import sys
import types
from pathlib import Path

import pytest

import universalchess

REPO_ROOT = Path(universalchess.__file__).resolve().parent.parent.parent
SERVER = REPO_ROOT / "scripts" / "vm-setup" / "serial_relay_server.py"
TEST_BIND_ADDRESS = "192.0.2.1"


class _FakeConnection:
    """Records whether it was closed."""

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def server(monkeypatch):
    """Load the server with pyserial stubbed and a fixed bind address, so no route is probed."""
    monkeypatch.setitem(sys.modules, "serial", types.ModuleType("serial"))
    monkeypatch.setenv("RELAY_BIND_ADDRESS", TEST_BIND_ADDRESS)
    spec = importlib.util.spec_from_file_location("vm_serial_relay_server", SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_signal_handler_closes_the_connections_and_exits(server):
    """A signal closes the client socket and the serial port, then exits.

    Why this test exists: the handler must end the process even when the main
    thread is blocked in ``accept``, and must release ``/dev/ttyS0`` so the
    board software can open it again.

    How a regression manifests: no SystemExit (the server hangs in ``accept``),
    a connection left open, or ``running`` still True for the relay threads.
    """
    relay = server.RelayServer()
    client_socket = _FakeConnection()
    serial_conn = _FakeConnection()
    relay.client_socket = client_socket
    relay.serial_conn = serial_conn

    with pytest.raises(SystemExit) as exit_info:
        relay.handle_signal(signal.SIGTERM, None)

    assert exit_info.value.code == 0
    assert client_socket.closed is True
    assert serial_conn.closed is True
    assert relay.running is False
