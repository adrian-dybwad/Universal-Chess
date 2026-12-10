# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Millennium simulator handles failing Bluetooth calls and defects.

The simulator is a standalone developer tool that serves BLE and RFCOMM like a
real Millennium board. BlueZ refusing a setting, ``btmgmt`` being missing or
slow, and a client link dropping are expected conditions and logged as
warnings; a defect is logged with its traceback, or raised from ``main``.

D-Bus, GLib, PyBluez and psutil are faked in ``sys.modules`` because the
simulator imports them at load; the simulator itself is loaded from its file
under a private name so the fakes never leak into another test.
"""

import subprocess
import sys
import threading
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from universalchess.tests.bluez_fakes import (
    BlueZ,
    DBusError,
    MainLoop,
    SimulatorDefectError,
    dbus_modules,
    load_simulator,
    records_at,
)
from universalchess.tests.log_records import records_carrying

SIMULATOR_PATH = Path(__file__).resolve().parents[1] / "simulators" / "millennium.py"
RFCOMM_CHANNEL = 1
EVENT_WAIT_SECONDS = 5.0
ACCEPT_TIMEOUT_SECONDS = 0.05
BTMGMT_COMMAND_COUNT = 3
# Alias, Powered, Discoverable, DiscoverableTimeout, Pairable, Address,
# RegisterAgent and RequestDefaultAgent.
ADAPTER_SETTING_COUNT = 8
VERSION_REQUEST = b"V\x00"
VERSION_TEXT = "v3130"


class BluetoothError(OSError):
    """PyBluez's error for a failed Bluetooth socket call."""


class AcceptTimeoutError(BluetoothError):
    """The listening socket's accept timeout, which PyBluez raises as a BluetoothError."""

    def __init__(self):
        super().__init__("timed out")


class _ClientSocket:
    """A client link that returns ``reads`` in turn, then stays open until closed.

    A read of ``b""`` is the client going away, as on a real link.
    """

    def __init__(self, reads):
        self._reads = list(reads)
        self.closed = threading.Event()
        self.send_error: BaseException | None = None
        self.sent = []

    def settimeout(self, _seconds):
        pass

    def recv(self, _size):
        if not self._reads:
            self.closed.wait(EVENT_WAIT_SECONDS)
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
        self.closed.set()


class _ServerSocket:
    """A listening socket that hands out ``accepts`` in turn, then times out."""

    def __init__(self):
        self.accepts = []
        self.bind_error: BaseException | None = None

    def bind(self, _address):
        if self.bind_error is not None:
            raise self.bind_error

    def listen(self, _backlog):
        pass

    def settimeout(self, _seconds):
        pass

    def getsockname(self):
        return ("", RFCOMM_CHANNEL)

    def accept(self):
        if self.accepts:
            accepted = self.accepts.pop(0)
            if isinstance(accepted, BaseException):
                raise accepted
            return accepted
        time.sleep(ACCEPT_TIMEOUT_SECONDS)
        raise AcceptTimeoutError

    def close(self):
        pass


class _Fakes:
    """Stand-ins for the libraries the simulator talks to, and the loaded simulator."""

    def __init__(self):
        self.bluez = BlueZ()
        self.mainloop = MainLoop()
        self.server_socket = _ServerSocket()
        self.advertise_error: BaseException | None = None
        self.simulator: ModuleType | None = None

    def _advertise_service(self, *_args, **_kwargs):
        if self.advertise_error is not None:
            raise self.advertise_error

    def modules(self) -> dict[str, ModuleType]:
        bluetooth = ModuleType("bluetooth")
        bluetooth.BluetoothSocket = lambda _protocol: self.server_socket
        bluetooth.BluetoothError = BluetoothError
        bluetooth.RFCOMM = 3
        bluetooth.SERIAL_PORT_CLASS = "1101"
        bluetooth.SERIAL_PORT_PROFILE = ("1101", 0x0100)
        bluetooth.advertise_service = self._advertise_service

        psutil = ModuleType("psutil")
        psutil.process_iter = lambda **_kwargs: []
        psutil.Error = Exception

        return dbus_modules(self.bluez, self.mainloop) | {
            "bluetooth": bluetooth,
            "psutil": psutil,
        }


@pytest.fixture
def fakes(monkeypatch):
    built = _Fakes()
    built.simulator = load_simulator(monkeypatch, SIMULATOR_PATH, built.modules())
    return built


@pytest.fixture
def server(fakes):
    built = fakes.simulator.RFCOMMServer(channel=RFCOMM_CHANNEL)
    yield built
    built.stop()


def _eventually(condition):
    deadline = time.monotonic() + EVENT_WAIT_SECONDS
    while not condition():
        assert time.monotonic() < deadline, "condition not met in time"
        time.sleep(0.01)


def _with_checksum(text):
    checksum = 0
    for char in text:
        checksum ^= ord(char)
    return (text + f"{checksum:02x}").encode("ascii")


def _serve(fakes, server, client):
    fakes.server_socket.accepts.append((client, ("AA:BB:CC:DD:EE:FF", RFCOMM_CHANNEL)))
    assert server.start() is True
    _eventually(client.closed.is_set)
    _eventually(lambda: client not in server.clients)


@pytest.mark.parametrize(
    ("error", "warning_count"),
    [
        pytest.param(FileNotFoundError(2, "No such file"), 1, id="btmgmt-missing"),
        pytest.param(
            subprocess.TimeoutExpired("btmgmt", 5), BTMGMT_COMMAND_COUNT, id="btmgmt-timeout"
        ),
        pytest.param(
            PermissionError(13, "Permission denied"), BTMGMT_COMMAND_COUNT, id="btmgmt-refused"
        ),
    ],
)
def test_a_btmgmt_that_cannot_run_is_a_warning(fakes, monkeypatch, caplog, error, warning_count):
    """``btmgmt`` that is missing, slow or refused is a warning per command tried.

    Why: each was logged as an error, and any other OSError fell into a catch of
    every exception. How the regression manifests: an error is logged, or the
    number of warnings differs (a missing ``btmgmt`` stops after the first).
    """

    def fail(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(
        fakes.simulator,
        "subprocess",
        SimpleNamespace(run=fail, TimeoutExpired=subprocess.TimeoutExpired),
    )

    fakes.simulator.configure_adapter_security()

    assert len(records_at(caplog, "WARNING")) == warning_count
    assert records_at(caplog, "ERROR") == []


def test_an_rfcomm_server_that_cannot_bind_reports_failure_without_a_traceback(
    fakes, server, caplog, capsys
):
    """A channel that cannot be bound fails the start with one error line.

    Why: the start caught every exception and printed the traceback on stderr.
    How the regression manifests: a traceback is printed, the start reports
    success, or the error is logged other than once.
    """
    error = BluetoothError("(98, 'Address already in use')")
    fakes.server_socket.bind_error = error

    assert server.start() is False

    errors = records_at(caplog, "ERROR")
    assert len(errors) == 1
    assert str(error) in errors[0].getMessage()
    assert "Traceback" not in capsys.readouterr().err


def test_an_rfcomm_service_that_cannot_be_advertised_is_a_warning(fakes, server, caplog):
    """A failed SDP advertisement leaves the server running, with a warning.

    Why: it was logged as an error worded as a warning. How the regression
    manifests: the start fails, or an error is logged.
    """
    error = BluetoothError("(13, 'Permission denied')")
    fakes.advertise_error = error

    assert server.start() is True

    warnings = records_at(caplog, "WARNING")
    assert len(warnings) == 1
    assert str(error) in warnings[0].getMessage()
    assert records_at(caplog, "ERROR") == []


def test_a_client_answered_successfully_logs_no_error(fakes, server, caplog):
    """A version request is answered, and nothing is logged as an error.

    Why: each response sent was logged at error level. How the regression
    manifests: an error record for the transmission, or a missing answer.
    """
    client = _ClientSocket([VERSION_REQUEST, b""])

    _serve(fakes, server, client)

    assert client.sent == [_with_checksum(VERSION_TEXT)]
    assert records_at(caplog, "ERROR") == []


def test_a_client_whose_link_fails_is_a_warning(fakes, server, caplog):
    """A client link that drops is closed and released, with a warning.

    Why: it was logged as an error. How the regression manifests: an error is
    logged, the warning lacks the cause, or the client is not released.
    """
    error = BluetoothError("(104, 'Connection reset by peer')")
    client = _ClientSocket([error])

    _serve(fakes, server, client)

    warnings = records_at(caplog, "WARNING")
    assert len(warnings) == 1
    assert str(error) in warnings[0].getMessage()
    assert records_at(caplog, "ERROR") == []


def test_a_defect_serving_a_client_is_logged_with_its_traceback(fakes, server, caplog):
    """A defect while serving a client is logged once with its traceback.

    Why: it was logged as one line without the traceback. How the regression
    manifests: no record carries the exception, or the client is not released.
    """
    error = SimulatorDefectError("defect sending the answer")
    client = _ClientSocket([VERSION_REQUEST])
    client.send_error = error

    _serve(fakes, server, client)

    assert len(records_carrying(caplog, error)) == 1


def test_a_failed_accept_is_a_warning_and_the_server_goes_on(fakes, server, caplog):
    """A failed accept is a warning, and the next client is still served.

    Why: it was logged as an error. How the regression manifests: an error is
    logged, or the following client gets no answer.
    """
    error = BluetoothError("(77, 'File descriptor in bad state')")
    fakes.server_socket.accepts.append(error)
    client = _ClientSocket([VERSION_REQUEST, b""])

    _serve(fakes, server, client)

    assert client.sent == [_with_checksum(VERSION_TEXT)]
    warnings = records_at(caplog, "WARNING")
    assert len(warnings) == 1
    assert str(error) in warnings[0].getMessage()
    assert records_at(caplog, "ERROR") == []


def test_a_defect_accepting_is_logged_with_its_traceback_and_the_server_goes_on(
    fakes, server, caplog
):
    """A defect in the accept loop is logged with its traceback; serving continues.

    Why: it was logged as one line without the traceback. How the regression
    manifests: no record carries the exception, or the next client is not served.
    """
    error = SimulatorDefectError("defect accepting")
    fakes.server_socket.accepts.append(error)
    client = _ClientSocket([VERSION_REQUEST, b""])

    _serve(fakes, server, client)

    assert client.sent == [_with_checksum(VERSION_TEXT)]
    assert len(records_carrying(caplog, error)) == 1


def test_a_defect_handling_a_ble_write_is_logged_with_its_traceback(fakes, caplog):
    """A defect handling an app's BLE write is logged once with its traceback.

    Why: it was logged as one line, with the traceback at info level. How the
    regression manifests: no record carries the exception, or it escapes to
    BlueZ.
    """
    error = SimulatorDefectError("defect decoding the write")

    class _UndecodableByte:
        def __int__(self):
            raise error

    characteristic = fakes.simulator.RXCharacteristic(None, 0, SimpleNamespace(path="/service0"))

    characteristic.WriteValue([_UndecodableByte()], {})

    assert len(records_carrying(caplog, error)) == 1


def _run_main(fakes, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["millennium.py", "--no-ble", "--no-rfcomm"])
    monkeypatch.setattr(
        fakes.simulator,
        "subprocess",
        SimpleNamespace(
            run=lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
            TimeoutExpired=subprocess.TimeoutExpired,
        ),
    )
    fakes.simulator.main()


@pytest.mark.parametrize(
    ("refusal", "warning_count"),
    [
        pytest.param(None, 0, id="adapter-accepts"),
        pytest.param(
            DBusError("org.bluez.Error.Failed"), ADAPTER_SETTING_COUNT, id="adapter-refuses"
        ),
    ],
)
def test_adapter_settings_bluez_refuses_are_warnings(
    fakes, monkeypatch, caplog, refusal, warning_count
):
    """Each adapter or agent setting BlueZ refuses is a warning; none is an error.

    Why: each refusal was logged as an error, and so was the success of
    setting the discoverable timeout. How the regression manifests: an error
    record, or a warning count that differs from the settings refused.
    """
    fakes.bluez.refusal = refusal

    _run_main(fakes, monkeypatch)

    assert len(records_at(caplog, "WARNING")) == warning_count
    assert records_at(caplog, "ERROR") == []


def test_a_defect_in_the_main_loop_is_raised(fakes, monkeypatch):
    """A defect raised by the main loop ends the simulator with that error.

    Why: ``main`` caught every exception from the loop, logged one line and the
    traceback at info level, and exited as if it had stopped normally. How the
    regression manifests: ``main`` returns instead of raising.
    """
    fakes.mainloop.error = SimulatorDefectError("defect in a GLib callback")

    with pytest.raises(SimulatorDefectError):
        _run_main(fakes, monkeypatch)
