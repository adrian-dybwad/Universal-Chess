# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for how the Centaur serial dev proxy ends when a relay or its start fails.

The proxy relays bytes between a PTY (which the Centaur software opens as
``/dev/ttyS0``) and the real UART on two threads. A relay that stopped on its
own used to leave the proxy running with one direction dead, and a failed start
was printed and exited 0.
"""

import errno
import types

import pytest

from universalchess.tests.centaur_proxy_fixture import load_proxy

DEVICE_GONE = OSError(errno.ENXIO, "No such device or address")
MASTER_FD = 7
PERMISSIONS = object()


@pytest.fixture
def proxy(monkeypatch):
    """Return ``(module, SerialProxy)`` with the relay's pause skipped."""
    module = load_proxy(monkeypatch)
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    serial_proxy = module.SerialProxy()
    serial_proxy.master_fd = MASTER_FD
    return module, serial_proxy


def _raising(exc):
    def fail(*_args):
        raise exc

    return fail


def _lose_device_to_client(module, serial_proxy, monkeypatch, exc):
    serial_proxy.real_ser = types.SimpleNamespace(read=_raising(exc))
    monkeypatch.setattr(module.os, "write", lambda *_args: None)
    serial_proxy.relay_real_to_pty()


def _lose_device_to_board(module, serial_proxy, monkeypatch, exc):
    serial_proxy.real_ser = types.SimpleNamespace(write=lambda _d: None, flush=lambda: None)
    monkeypatch.setattr(module.os, "read", _raising(exc))
    serial_proxy.relay_pty_to_real()


RELAYS = [
    pytest.param(_lose_device_to_client, id="real-to-client"),
    pytest.param(_lose_device_to_board, id="client-to-real"),
]


@pytest.mark.parametrize("relay", RELAYS)
def test_a_relay_that_loses_its_device_stops_the_proxy(proxy, monkeypatch, capsys, relay):
    """A relay ending on an I/O error reports it and stops the whole proxy.

    Why: the relay thread printed the error and exited while the main loop kept
    the proxy "running", so one direction of traffic was dead with no sign of it
    beyond one line. How the regression manifests: ``keep_running`` is still
    True after the relay returns, or the error is not reported.
    """
    module, serial_proxy = proxy

    relay(module, serial_proxy, monkeypatch, DEVICE_GONE)

    assert serial_proxy.keep_running is False
    assert "No such device or address" in capsys.readouterr().err


@pytest.mark.parametrize("relay", RELAYS)
def test_an_unexpected_relay_error_propagates_and_stops_the_proxy(proxy, monkeypatch, relay):
    """A relay error that is not I/O raises with its traceback and stops the proxy.

    Why: a broad ``except Exception`` reduced programming errors to one printed
    line. How the regression manifests: the TypeError is swallowed, or the
    proxy keeps running after the thread dies.
    """
    module, serial_proxy = proxy

    with pytest.raises(TypeError, match="unexpected"):
        relay(module, serial_proxy, monkeypatch, TypeError("unexpected"))

    assert serial_proxy.keep_running is False


def test_a_failed_start_raises_after_putting_the_device_back(proxy, monkeypatch):
    """A start that fails after the UART is taken raises once cleanup has run.

    Why: ``run`` printed the error and returned, so a proxy that never started
    exited 0. How the regression manifests: ``run`` returns normally, or the
    device is not restored (no ``cleanup``).
    """
    module, serial_proxy = proxy
    cleanups = []
    monkeypatch.setattr(module.os.path, "exists", lambda _path: True)
    monkeypatch.setattr(module, "take_device", lambda _path: PERMISSIONS)
    monkeypatch.setattr(module.pty, "openpty", _raising(DEVICE_GONE))
    monkeypatch.setattr(serial_proxy, "cleanup", lambda: cleanups.append(True))

    with pytest.raises(OSError, match="No such device"):
        serial_proxy.run()

    assert cleanups == [True]
