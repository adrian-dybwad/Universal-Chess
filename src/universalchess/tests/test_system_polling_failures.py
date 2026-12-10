# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the system polling threads report failures.

The battery and network loops are thread boundaries: a defect in one poll is
logged with its traceback and the loop keeps running. Expected conditions are
answered below them -- a silent board by ``request_response`` returning None, a
missing tool by the radio probes -- so nothing else is caught.
"""

import subprocess
import time
from types import SimpleNamespace

import pytest

from universalchess.board.wireless_capability import WirelessCapability
from universalchess.services import system as system_service
from universalchess.state import get_system
from universalchess.state.system import BT_DISABLED, BT_DISCONNECTED, WIFI_DISCONNECTED
from universalchess.tests.log_records import records_carrying
from universalchess.utils.holders import Cell

WAIT_SECONDS = 2.0
POLL_SECONDS = 0.01


def _wait_for(condition) -> bool:
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(POLL_SECONDS)
    return condition()


def _capability(*, has_wifi: bool, has_bluetooth: bool) -> WirelessCapability:
    return WirelessCapability(has_wifi=has_wifi, has_bluetooth=has_bluetooth, pi_model="test")


@pytest.fixture
def state():
    """The process-wide SystemState, reset around the test so no verdict leaks."""
    current = get_system()
    current.set_wifi(WIFI_DISCONNECTED, 0, None)
    current.set_bluetooth(BT_DISCONNECTED, None, None)
    yield current
    current.set_wifi(WIFI_DISCONNECTED, 0, None)
    current.set_bluetooth(BT_DISCONNECTED, None, None)


@pytest.fixture
def run_service():
    """Start a polling service for ``capability`` and stop it after the test."""
    started = []

    def run(capability: WirelessCapability) -> system_service.SystemPollingService:
        service = system_service.SystemPollingService(capability=capability)
        started.append(service)
        service.start()
        return service

    yield run
    for service in started:
        service.stop()


class _DefectiveController:
    """A controller whose battery request fails with ``error``."""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    def request_response(self, _command_name):
        raise self._error


@pytest.mark.usefixtures("state")
def test_a_defect_reading_the_battery_is_logged_with_its_traceback(
    monkeypatch, caplog, run_service
):
    """A defect in a battery poll is logged with its traceback.

    Why: the poll and its loop each caught every exception and logged one
    debug line, so a defect left the battery level frozen with nothing in the
    board's log. How the regression manifests: no record carries the error.
    """
    error = TypeError("battery defect")
    monkeypatch.setattr("universalchess.board.board._controller", Cell(_DefectiveController(error)))

    run_service(_capability(has_wifi=False, has_bluetooth=False))

    assert _wait_for(lambda: records_carrying(caplog, error))
    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]


def _fail_wifi_check(monkeypatch, error):
    def fail():
        raise error

    monkeypatch.setattr(system_service.wifi_radio, "wifi_enabled", fail)


def _fail_bluetoothctl(monkeypatch, error):
    def fail(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(system_service.wifi_radio, "bluetooth_enabled", lambda: True)
    monkeypatch.setattr(system_service.subprocess, "run", fail)


NETWORK_DEFECTS = [
    SimpleNamespace(
        capability=_capability(has_wifi=True, has_bluetooth=False), fail=_fail_wifi_check
    ),
    SimpleNamespace(
        capability=_capability(has_wifi=False, has_bluetooth=True), fail=_fail_bluetoothctl
    ),
]


@pytest.mark.usefixtures("state")
@pytest.mark.parametrize("case", NETWORK_DEFECTS, ids=["wifi", "bluetooth"])
def test_a_defect_polling_the_radios_is_logged_with_its_traceback(
    monkeypatch, caplog, run_service, case
):
    """A defect in a network poll is logged with its traceback.

    Why: the loop caught every exception and logged one debug line, and the
    Bluetooth probe swallowed its own. How the regression manifests: no
    record carries the error.
    """
    error = TypeError("radio defect")
    case.fail(monkeypatch, error)

    run_service(case.capability)

    assert _wait_for(lambda: records_carrying(caplog, error))
    assert [r.levelname for r in records_carrying(caplog, error)] == ["ERROR"]


def test_a_blocked_bluetooth_radio_is_shown_disabled(monkeypatch, state, run_service):
    """The status bar's Bluetooth state comes from the shared radio check.

    Why: the service ran its own bare `rfkill`, which Armbian keeps outside
    the service's PATH, and called the radio enabled when it could not run.
    How the regression manifests: the state stays disconnected for a blocked
    radio.
    """
    monkeypatch.setattr(system_service.wifi_radio, "bluetooth_enabled", lambda: False)

    run_service(_capability(has_wifi=False, has_bluetooth=True))

    assert _wait_for(lambda: state.bt_state == BT_DISABLED)


EXPECTED_PROBE_FAILURES = [
    FileNotFoundError("bluetoothctl"),
    subprocess.TimeoutExpired(["bluetoothctl"], 5),
]


@pytest.mark.parametrize("error", EXPECTED_PROBE_FAILURES, ids=["missing", "timed-out"])
def test_a_bluetoothctl_that_cannot_answer_reports_no_connection(
    monkeypatch, caplog, state, run_service, error
):
    """A missing or hung bluetoothctl reports no connected device and logs no error.

    Why: narrowing the probe's catch must keep these expected failures out of
    the loop's defect log. How the regression manifests: an ERROR record, a
    state other than disconnected, or a command besides bluetoothctl spawned,
    as the service's own bare rfkill check was.
    """

    probed = []

    def fail(argv, **_kwargs):
        probed.append(argv)
        raise error

    monkeypatch.setattr(system_service.wifi_radio, "bluetooth_enabled", lambda: True)
    monkeypatch.setattr(system_service.subprocess, "run", fail)
    state.set_bluetooth(BT_DISABLED, None, None)

    run_service(_capability(has_wifi=False, has_bluetooth=True))

    assert _wait_for(lambda: state.bt_state == BT_DISCONNECTED)
    assert probed == [["bluetoothctl", "devices", "Connected"]]
    assert [r for r in caplog.records if r.levelname == "ERROR"] == []
