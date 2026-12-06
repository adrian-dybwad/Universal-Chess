"""How an outbound emulator message survives a failing BLE transport.

``sendMessage`` is the single outbound path for every emulator. A D-Bus error
while emitting the BLE notification is a transport failure -- the client went
away mid-send -- and the RFCOMM copy must still go out. A defect in the code is
not a transport failure.
"""

import importlib
import logging
from types import SimpleNamespace

import pytest

from universalchess.app import board_app

PAYLOAD = b"\x01\x02\x03"

# The module object sendMessage imports from. ``import dbus.exceptions`` would
# reach it through the parent package, which off a Pi is a MagicMock whose
# ``exceptions`` attribute is a different object from this sys.modules entry.
DBUS_EXCEPTIONS = importlib.import_module("dbus.exceptions")


class TransportDefectError(TypeError):
    """Stands in for a programming error on the BLE send path."""


def _dbus_exception_class(monkeypatch):
    """The real DBusException, or an exception class on conftest's dbus stub.

    Off a Pi, conftest stubs ``dbus.exceptions`` with a MagicMock, whose
    attributes are not exception classes and so cannot be raised or caught.
    """
    if not isinstance(DBUS_EXCEPTIONS.DBusException, type):
        monkeypatch.setattr(
            DBUS_EXCEPTIONS, "DBusException", type("DBusException", (Exception,), {})
        )
    return DBUS_EXCEPTIONS.DBusException


class _Rfcomm:
    connected = True

    def __init__(self):
        self.sent = []

    def send(self, data):
        self.sent.append(data)
        return True


@pytest.fixture
def transports(monkeypatch):
    """A connected BLE manager whose send raises ``ble.error``, and a recording RFCOMM server."""
    ble = SimpleNamespace(connected=True, client_type="pegasus", error=None)

    def send_notification(_data):
        raise ble.error

    ble.send_notification = send_notification
    rfcomm = _Rfcomm()
    monkeypatch.setattr(board_app, "ble_manager", ble)
    monkeypatch.setattr(board_app, "rfcomm_server", rfcomm)
    monkeypatch.setattr(board_app, "relay_mode", False)
    return ble, rfcomm


def test_a_dbus_failure_is_logged_and_rfcomm_still_sends(transports, monkeypatch, caplog):
    """A D-Bus error on the BLE notification is one warning, not an exception.

    Why: guards the narrowed handler -- the client dropping mid-send is the
    failure this path exists for, an outside condition rather than an error.
    How the regression manifests: the exception escapes sendMessage and the
    RFCOMM copy is never sent, or the record is logged at ERROR.
    """
    ble, rfcomm = transports
    ble.error = _dbus_exception_class(monkeypatch)("org.bluez.Error.NotConnected")

    board_app.sendMessage(PAYLOAD)

    assert rfcomm.sent == [PAYLOAD]
    sends = [r for r in caplog.records if "Error sending via BLE" in r.getMessage()]
    assert [r.levelno for r in sends] == [logging.WARNING]


def test_a_defect_on_the_ble_path_is_not_logged_as_a_send_failure(transports, monkeypatch):
    """Anything other than a D-Bus error propagates.

    Why: the handler caught every exception as "Error sending via BLE", so a
    bug in the notification code read as a flaky connection. How the
    regression manifests: sendMessage returns normally.
    """
    ble, _rfcomm = transports
    _dbus_exception_class(monkeypatch)
    ble.error = TransportDefectError()

    with pytest.raises(TransportDefectError):
        board_app.sendMessage(PAYLOAD)
