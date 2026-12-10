# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the Millennium RFCOMM sniffer in tools/dev-tools.

The sniffer connects to a board over RFCOMM and records how it answers four
protocol commands. The socket is replaced with a fake, so no Bluetooth adapter
is needed (macOS has no ``AF_BLUETOOTH`` at all).
"""

import importlib.util
from pathlib import Path

import pytest

TOOL_PATH = (
    Path(__file__).resolve().parents[3]
    / "tools"
    / "dev-tools"
    / "sniffers"
    / "millennium_rfcomm.py"
)
ADDRESS = "00:11:22:33:44:55"
CHANNEL = 3
REPLY = b"MILLENNIUM"


class FakeSocket:
    """An RFCOMM socket whose replies, or failures, are queued per ``recv``."""

    def __init__(self, replies, connect_error=None):
        """Queue one reply or exception per recv; optionally fail connect."""
        self.replies = list(replies)
        self.connect_error = connect_error
        self.sent = []
        self.closed = False

    def settimeout(self, _seconds):
        """Accept a timeout."""

    def connect(self, _address):
        """Connect, or raise the configured error."""
        if self.connect_error is not None:
            raise self.connect_error

    def send(self, data):
        """Record what was sent."""
        self.sent.append(data)

    def recv(self, _size):
        """Return or raise the next queued reply."""
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def close(self):
        """Record that the socket was closed."""
        self.closed = True

    def __enter__(self):
        """Use the socket as a context manager, as the real one allows."""
        return self

    def __exit__(self, *_exc):
        """Close on leaving the block."""
        self.close()


@pytest.fixture
def sniffer(monkeypatch):
    """Load the sniffer with Bluetooth socket constants and no pauses."""
    spec = importlib.util.spec_from_file_location("millennium_rfcomm_under_test", TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in ("AF_BLUETOOTH", "BTPROTO_RFCOMM"):
        monkeypatch.setattr(module.socket, name, 0, raising=False)
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    return module


def _use(monkeypatch, module, fake):
    monkeypatch.setattr(module.socket, "socket", lambda *_args: fake)


def test_a_command_that_times_out_is_recorded_and_the_next_one_still_runs(sniffer, monkeypatch):
    """A timed-out reply is recorded against its command; the other three are still sent.

    Why: guards the per-command recording that the shared query helper replaced.
    How the regression manifests: a missing "M command timeout", fewer than four
    commands sent, or a later response not recorded.
    """
    fake = FakeSocket([TimeoutError(), REPLY, REPLY, REPLY])
    _use(monkeypatch, sniffer, fake)

    analysis = sniffer.connect_and_test(ADDRESS, CHANNEL)

    assert analysis.connected is True
    assert analysis.channel_used == CHANNEL
    assert analysis.protocol_errors == ["M command timeout"]
    assert analysis.version_response is None
    assert (analysis.board_response, analysis.version_v_response, analysis.identity_response) == (
        REPLY,
        REPLY,
        REPLY,
    )
    assert fake.sent == [
        sniffer.CMD_GET_VERSION,
        sniffer.CMD_GET_BOARD,
        sniffer.CMD_GET_VERSION_V,
        sniffer.CMD_GET_IDENTITY,
    ]
    assert fake.closed is True


def test_the_socket_is_closed_when_the_connection_is_refused(sniffer, monkeypatch):
    """A refused connection is recorded and its socket is closed.

    Why: the socket was closed only after all four commands, so every failed
    connection leaked one. How the regression manifests: ``closed`` stays False.
    """
    fake = FakeSocket([], connect_error=ConnectionRefusedError())
    _use(monkeypatch, sniffer, fake)

    analysis = sniffer.connect_and_test(ADDRESS, CHANNEL)

    assert analysis.connected is False
    assert analysis.connection_error == "Connection refused"
    assert fake.closed is True


def test_an_error_that_is_not_socket_io_propagates(sniffer, monkeypatch):
    """A programming error raises instead of being filed as a protocol error.

    Why: ``except Exception`` filed any error under the command being sent, so
    a defect in the sniffer read as a fault in the board. How the regression
    manifests: no TypeError; the message lands in ``protocol_errors``.
    """
    fake = FakeSocket([TypeError("bad buffer")])
    _use(monkeypatch, sniffer, fake)

    with pytest.raises(TypeError, match="bad buffer"):
        sniffer.connect_and_test(ADDRESS, CHANNEL)
