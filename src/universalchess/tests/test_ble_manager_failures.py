# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the board's BLE manager handles failing BlueZ calls and defects in its callbacks.

A chess app's write reaches the emulator through the manager's GATT
characteristics, and a pairing passkey reaches the display through its agent.
A defect in either callback is logged with its traceback, so it can be found.
BlueZ refusing to drop an advertisement while the manager stops is expected
(the adapter may be going away) and is a warning.

A reply to an app fails silently when the manager believes the app is not
subscribed. BlueZ keeps a bonded phone's subscriptions across reconnects, so
whether a characteristic is notifying is BlueZ's to say, through StartNotify
and StopNotify, and a reply that cannot be sent is a warning.

The manager is loaded over the fakes in ``bluez_fakes`` and started there, and
the tests reach its characteristics and agent the way BlueZ does: by the
object paths exported on the bus and registered with BlueZ.
"""

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import pytest

from universalchess.managers.ble import CHESSNUT_UUIDS, MILLENNIUM_UUIDS, NORDIC_UUIDS
from universalchess.managers.bluetooth_status_state import BluetoothStatusState
from universalchess.tests.bluez_fakes import (
    BlueZ,
    DBusError,
    MainLoop,
    SimulatorDefectError,
    dbus_modules,
    load_from_file,
    records_at,
)
from universalchess.tests.log_records import records_carrying

BLE_PATH = Path(__file__).resolve().parents[1] / "managers" / "ble.py"
DEVICE_PATH = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF"
DEVICE_ADDRESS = "AA:BB:CC:DD:EE:FF"
PASSKEY = 123456


class _AdapterHelper:
    """The ``bt-admin configure`` process, which succeeds at once."""

    pid = 1
    returncode = 0

    @staticmethod
    def communicate(timeout=None):
        del timeout
        return "", ""


@pytest.fixture
def bluez():
    return BlueZ()


@pytest.fixture
def bus_modules(bluez):
    return dbus_modules(bluez, MainLoop())


@pytest.fixture
def ble(monkeypatch, bus_modules):
    """The BLE manager module over the fakes, with the adapter helper succeeding."""
    loaded = load_from_file(monkeypatch, BLE_PATH, bus_modules)
    _run_adapter_helper_as(monkeypatch, loaded, lambda *_args, **_kwargs: _AdapterHelper())
    return loaded


def _run_adapter_helper_as(monkeypatch, ble, popen):
    monkeypatch.setattr(
        ble,
        "subprocess",
        SimpleNamespace(
            Popen=popen,
            PIPE=subprocess.PIPE,
            TimeoutExpired=subprocess.TimeoutExpired,
            CompletedProcess=subprocess.CompletedProcess,
        ),
    )


@pytest.fixture
def start_manager(ble):
    """Start a BleManager with the given callbacks; each is stopped afterwards."""
    started = []

    def start(status_state=None, **callbacks):
        manager = ble.BleManager(
            device_name="TEST BOARD",
            status_state=status_state or _status_state(),
            **callbacks,
        )
        started.append(manager)
        assert manager.start(MainLoop()) is True
        return manager

    yield start
    for manager in started:
        manager.stop()


def _status_state():
    return BluetoothStatusState(broadcast=lambda *_args: None)


def _exported(bus_modules, path):
    return bus_modules["dbus"].SystemBus().exported[path]


def _characteristic(bus_modules, uuid):
    """The GATT characteristic a client finds by ``uuid``."""
    (characteristic,) = [
        exported
        for exported in bus_modules["dbus"].SystemBus().exported.values()
        if getattr(exported, "uuid", None) == uuid
    ]
    return characteristic


def _raising(error):
    def callback(*_args, **_kwargs):
        raise error

    return callback


@pytest.mark.parametrize(
    "uuid",
    [
        pytest.param(MILLENNIUM_UUIDS["rx"], id="millennium"),
        pytest.param(NORDIC_UUIDS["rx"], id="pegasus"),
        pytest.param(CHESSNUT_UUIDS["op_tx"], id="chessnut"),
    ],
)
def test_a_defect_handling_an_app_write_is_logged_with_its_traceback(
    bus_modules, start_manager, caplog, uuid
):
    """A defect in the emulator handling an app's write is logged with its traceback.

    Why: the write characteristics caught every exception and logged one line,
    and the emulators raise a handler's failure to the transport that delivered
    it, so the defect could not be found from the log.

    How a regression manifests: no record carries the error, or the error
    escapes to BlueZ.
    """
    error = SimulatorDefectError("emulator defect")
    start_manager(on_data_received=_raising(error))
    characteristic = _characteristic(bus_modules, uuid)

    characteristic.WriteValue([0x56], {})

    assert len(records_carrying(caplog, error)) == 1


@pytest.mark.parametrize(
    "pairing_event",
    [
        pytest.param(lambda agent: agent.DisplayPasskey(DEVICE_PATH, PASSKEY, 0), id="passkey"),
        pytest.param(lambda agent: agent.DisplayPinCode(DEVICE_PATH, "0000"), id="pin-code"),
        pytest.param(lambda agent: agent.Release(), id="clear"),
    ],
)
def test_a_defect_displaying_a_pairing_code_is_logged_with_its_traceback(
    bluez, bus_modules, start_manager, caplog, pairing_event
):
    """A defect in the display callback is logged with its traceback, and pairing goes on.

    Why: the agent caught every exception from the display and logged one
    line, so the defect could not be found from the log.

    How a regression manifests: no record carries the error, or the error
    escapes to BlueZ and fails the pairing.
    """
    error = SimulatorDefectError("display defect")
    start_manager(on_display_passkey=_raising(error))
    (agent_path,) = bluez.agent_paths

    pairing_event(_exported(bus_modules, agent_path))

    assert len(records_carrying(caplog, error)) == 1


def test_advertisements_bluez_will_not_drop_on_stop_are_warnings(bluez, start_manager, caplog):
    """An advertisement BlueZ refuses to unregister while stopping is a warning.

    Why: each was logged as an error, though the adapter going away first is
    an ordinary way to stop.

    How a regression manifests: an error record, or a warning count that
    differs from the advertisements registered.
    """
    manager = start_manager()
    bluez.refusal = DBusError("org.bluez.Error.DoesNotExist")
    caplog.clear()

    manager.stop()

    assert len(records_at(caplog, "WARNING")) == len(bluez.advertisement_paths)
    assert records_at(caplog, "ERROR") == []


def _subscribe_with(bus_modules, add_signal_receiver):
    bus_modules["dbus"].SystemBus().add_signal_receiver = add_signal_receiver


def test_a_refused_status_subscription_is_a_warning_and_ble_still_starts(
    bus_modules, start_manager, caplog
):
    """BlueZ refusing a status signal subscription leaves BLE running, with a warning.

    Why: live status tracking is optional once BLE is up; the bus refusing a
    match rule is an expected condition.

    How a regression manifests: start() failing (the fixture asserts it
    returns True), or the refusal logged as anything but one warning.
    """
    refusal = DBusError("org.freedesktop.DBus.Error.LimitsExceeded")
    _subscribe_with(bus_modules, _raising(refusal))

    start_manager()

    assert len(records_at(caplog, "WARNING")) == 1
    assert records_carrying(caplog, refusal) == []


def test_a_defect_subscribing_to_status_signals_is_logged_and_ble_still_starts(
    bus_modules, start_manager, caplog
):
    """A defect subscribing to status signals is logged with its traceback; BLE stays up.

    Why: the subscription caught every exception as one warning line, so a
    defect in it read as the bus refusing a match rule.

    How a regression manifests: no record carries the error, or start() fails.
    """
    error = SimulatorDefectError("subscription defect")
    _subscribe_with(bus_modules, _raising(error))

    start_manager()

    assert len(records_carrying(caplog, error)) == 1


def _start_with_properties_receiver(bus_modules, start_manager, status_state):
    """Start a manager, returning it and its PropertiesChanged receiver."""
    receivers = {}

    def subscribe(callback, **match):
        receivers[match["signal_name"]] = callback

    _subscribe_with(bus_modules, subscribe)
    manager = start_manager(status_state=status_state)
    return manager, receivers["PropertiesChanged"]


def _device_connected_signal(bus_modules, start_manager, status_state):
    """Start a manager, returning its PropertiesChanged receiver."""
    return _start_with_properties_receiver(bus_modules, start_manager, status_state)[1]


def test_a_connected_device_whose_name_cannot_be_read_is_listed_by_its_address(
    bluez, bus_modules, start_manager
):
    """A device whose Name read BlueZ refuses is listed under its address.

    Why: the device object can be gone by the time its name is read.

    How a regression manifests: the signal raising, or the device missing
    from the status or listed without a label.
    """
    status_state = _status_state()
    on_properties_changed = _device_connected_signal(bus_modules, start_manager, status_state)
    bluez.refusal = DBusError("org.freedesktop.DBus.Error.UnknownObject")

    on_properties_changed("org.bluez.Device1", {"Connected": True}, [], path=DEVICE_PATH)

    assert status_state.to_dict()["devices"] == [
        {"address": DEVICE_ADDRESS, "name": DEVICE_ADDRESS}
    ]


def test_a_defect_reading_a_connected_devices_name_raises(bluez, bus_modules, start_manager):
    """A defect reading a device's name raises instead of listing it by address.

    Why: every exception was read as "the device is gone".

    How a regression manifests: no exception, the device listed by address.
    """
    on_properties_changed = _device_connected_signal(bus_modules, start_manager, _status_state())
    bluez.Get = _raising(SimulatorDefectError("name defect"))

    with pytest.raises(SimulatorDefectError):
        on_properties_changed("org.bluez.Device1", {"Connected": True}, [], path=DEVICE_PATH)


class _ReleaseFailingStatus(BluetoothStatusState):
    """A status whose advert-release bookkeeping has a defect."""

    def __init__(self, error):
        super().__init__(broadcast=lambda *_args: None)
        self._release_error = error

    def advertisement_released(self):
        raise self._release_error


def test_an_advert_release_is_recorded_in_the_managers_status(bluez, bus_modules, start_manager):
    """BlueZ releasing an advert lowers the registered count in the manager's status.

    Why: the advert recorded its release in the process-wide status, not the
    one the manager was given.

    How a regression manifests: the manager's registered count unchanged.
    """
    status_state = _status_state()
    start_manager(status_state=status_state)
    registered = status_state.to_dict()["advertising"]["registered"]

    _exported(bus_modules, bluez.advertisement_paths[0]).Release()

    assert status_state.to_dict()["advertising"]["registered"] == registered - 1


def test_a_defect_recording_an_advert_release_is_logged_with_its_traceback(
    bluez, bus_modules, start_manager, caplog
):
    """A defect recording a release is logged with its traceback, not returned to BlueZ.

    Why: it was logged at debug, so the defect could not be found.

    How a regression manifests: no record carries the error, or it escapes
    to BlueZ.
    """
    error = SimulatorDefectError("release defect")
    start_manager(status_state=_ReleaseFailingStatus(error))

    _exported(bus_modules, bluez.advertisement_paths[0]).Release()

    assert len(records_carrying(caplog, error)) == 1


def test_an_adapter_helper_that_cannot_run_is_a_warning(ble, monkeypatch, caplog):
    """A ``bt-admin`` helper that cannot be started is a warning.

    Why: the handler that caught every exception was narrowed to the errors
    starting a process raises; this guards that narrowing.

    How a regression manifests: configuring the adapter raises, or no warning
    names the error.
    """
    error = PermissionError(13, "Permission denied")
    _run_adapter_helper_as(monkeypatch, ble, _raising(error))

    ble.BleManager(device_name="TEST BOARD").configure_adapter_security()

    warnings = records_at(caplog, "WARNING")
    assert len(warnings) == 1
    assert str(error) in warnings[0].getMessage()


class _App(NamedTuple):
    """An emulated board's characteristics: the one the app subscribes to, and the one it writes."""

    notify_uuid: str
    write_uuid: str


APPS = {
    "millennium": _App(MILLENNIUM_UUIDS["tx"], MILLENNIUM_UUIDS["rx"]),
    "pegasus": _App(NORDIC_UUIDS["tx"], NORDIC_UUIDS["rx"]),
    "chessnut": _App(CHESSNUT_UUIDS["op_rx"], CHESSNUT_UUIDS["op_tx"]),
}
# The Millennium version request, and the board's answer to it.
APP_REQUEST = [0xD6]
BOARD_REPLY = bytes([0x76, 0x31, 0x32, 0x33, 0x34, 0x37, 0x32])


class _Phone:
    """One bonded phone, connecting and dropping as BlueZ reports it."""

    def __init__(self, on_properties_changed):
        self._on_properties_changed = on_properties_changed

    def connects(self):
        self._on_properties_changed("org.bluez.Device1", {"Connected": True}, [], path=DEVICE_PATH)

    def drops(self):
        self._on_properties_changed("org.bluez.Device1", {"Connected": False}, [], path=DEVICE_PATH)


def _notifications(bus_modules, characteristic):
    """The values ``characteristic`` sent to the app, in order."""
    return [
        args[1]["Value"]
        for emitter, name, args in bus_modules["dbus"].SystemBus().signals
        if emitter is characteristic and name == "PropertiesChanged"
    ]


@pytest.mark.parametrize(
    ("returning", "between"),
    [
        pytest.param("millennium", "pegasus", id="millennium-after-pegasus"),
        pytest.param("millennium", "chessnut", id="millennium-after-chessnut"),
        pytest.param("pegasus", "millennium", id="pegasus-after-millennium"),
        pytest.param("pegasus", "chessnut", id="pegasus-after-chessnut"),
    ],
)
def test_an_app_back_on_a_kept_subscription_receives_the_boards_replies(
    bus_modules, start_manager, returning, between
):
    """An app that reconnects without a new StartNotify still receives the board's replies.

    Why: a bonded phone dropped without StopNotify, and when it came back BlueZ
    restored the subscription without StartNotify. The manager had meanwhile
    cleared the returning app's notifying flag when the other app connected, so
    every reply was dropped: HIARCS asked for the version five times a second
    for two minutes, and the DGT app stalled after the serial number.

    The drops are what BlueZ reported on the board (Device1 Connected false, no
    StopNotify); the precondition asserts below confirm each one ended the session.

    How a regression manifests: the returning app's characteristic sends nothing.
    """
    manager, on_properties_changed = _start_with_properties_receiver(
        bus_modules, start_manager, _status_state()
    )
    phone = _Phone(on_properties_changed)
    returning_notify = _characteristic(bus_modules, APPS[returning].notify_uuid)

    phone.connects()
    returning_notify.StartNotify()
    phone.drops()
    assert not manager.connected
    phone.connects()
    _characteristic(bus_modules, APPS[between].notify_uuid).StartNotify()
    phone.drops()
    assert not manager.connected
    phone.connects()
    _characteristic(bus_modules, APPS[returning].write_uuid).WriteValue(APP_REQUEST, {})

    manager.send_notification(BOARD_REPLY)

    assert manager.client_type == returning
    assert _notifications(bus_modules, returning_notify) == [list(BOARD_REPLY)]


@pytest.mark.parametrize("app", ["millennium", "pegasus", "chessnut"])
def test_a_reply_to_an_app_that_never_subscribed_is_a_warning(
    bus_modules, start_manager, caplog, app
):
    """A reply the manager drops because the app is not subscribed is one warning naming the app.

    Why: the drop was silent, after the application had logged the reply as
    sent, so a board whose replies never reached the app read as healthy.

    How a regression manifests: no warning, or a notification sent anyway.
    """
    manager = start_manager()
    _characteristic(bus_modules, APPS[app].write_uuid).WriteValue(APP_REQUEST, {})
    caplog.clear()

    manager.send_notification(BOARD_REPLY)

    warnings = records_at(caplog, "WARNING")
    assert len(warnings) == 1
    assert app in warnings[0].getMessage().lower()
    assert _notifications(bus_modules, _characteristic(bus_modules, APPS[app].notify_uuid)) == []


def test_an_unsubscribe_from_an_app_not_in_session_leaves_the_session(bus_modules, start_manager):
    """StopNotify on the other board's characteristic does not end the connected app's session.

    Why: notifying now follows BlueZ alone, so a characteristic left notifying
    by an earlier app (HIARCS, dropped without StopNotify) stays so while the
    DGT app is connected. BlueZ unsubscribing it must not disconnect DGT. This
    guards the client check in StopNotify that keeping BlueZ's state requires;
    before that change the flag was cleared on the next connect, which hid it.

    How a regression manifests: the manager reports disconnected, or a
    different client.
    """
    manager, on_properties_changed = _start_with_properties_receiver(
        bus_modules, start_manager, _status_state()
    )
    phone = _Phone(on_properties_changed)
    millennium_notify = _characteristic(bus_modules, APPS["millennium"].notify_uuid)
    phone.connects()
    millennium_notify.StartNotify()
    phone.drops()
    phone.connects()
    _characteristic(bus_modules, APPS["pegasus"].notify_uuid).StartNotify()

    millennium_notify.StopNotify()

    assert manager.connected
    assert manager.client_type == "pegasus"
