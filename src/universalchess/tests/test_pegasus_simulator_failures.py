# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""How the Pegasus simulator handles failing Bluetooth calls and defects.

The simulator is a standalone developer tool that serves the Nordic UART
Service over BLE like a real DGT Pegasus. BlueZ refusing a setting and
``btmgmt`` being missing or slow are expected conditions and logged as
warnings; a defect is logged with its traceback, or raised from ``main``.

D-Bus and GLib are faked in ``sys.modules`` because the simulator imports them
at load (see ``bluez_fakes``).
"""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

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

SIMULATOR_PATH = Path(__file__).resolve().parents[1] / "simulators" / "pegasus.py"
BTMGMT_COMMAND_COUNT = 3
# Alias, Powered, Discoverable, DiscoverableTimeout, Pairable, Address,
# RegisterAgent and RequestDefaultAgent.
ADAPTER_SETTING_COUNT = 8


@pytest.fixture
def bluez():
    return BlueZ()


@pytest.fixture
def mainloop():
    return MainLoop()


@pytest.fixture
def simulator(monkeypatch, bluez, mainloop):
    """The Pegasus simulator over the fakes, with no waiting and btmgmt succeeding."""
    loaded = load_simulator(monkeypatch, SIMULATOR_PATH, dbus_modules(bluez, mainloop))
    monkeypatch.setattr(loaded, "time", SimpleNamespace(sleep=lambda _seconds: None))
    _run_btmgmt_as(
        monkeypatch,
        loaded,
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    return loaded


def _run_btmgmt_as(monkeypatch, simulator, run):
    monkeypatch.setattr(
        simulator,
        "subprocess",
        SimpleNamespace(run=run, TimeoutExpired=subprocess.TimeoutExpired),
    )


@pytest.fixture
def run_main(simulator, monkeypatch):
    """Run the simulator's ``main`` with no command-line arguments."""
    monkeypatch.setattr(sys, "argv", ["pegasus.py"])
    return simulator.main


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
def test_a_btmgmt_that_cannot_run_is_a_warning(
    simulator, monkeypatch, caplog, error, warning_count
):
    """``btmgmt`` that is missing, slow or refused is a warning per command tried.

    Why: each was logged as an error, and any other OSError fell into a catch of
    every exception. How the regression manifests: an error is logged, or the
    number of warnings differs (a missing ``btmgmt`` stops after the first).
    """

    def fail(*_args, **_kwargs):
        raise error

    _run_btmgmt_as(monkeypatch, simulator, fail)

    simulator.configure_adapter_security()

    assert len(records_at(caplog, "WARNING")) == warning_count
    assert records_at(caplog, "ERROR") == []


def test_a_defect_handling_a_ble_write_is_logged_with_its_traceback(simulator, caplog):
    """A defect handling an app's BLE write is logged once with its traceback.

    Why: it was logged as one line, with the traceback at info level. How the
    regression manifests: no record carries the exception, or it escapes to
    BlueZ.
    """
    error = SimulatorDefectError("defect decoding the write")

    class _UndecodableByte:
        def __int__(self):
            raise error

    characteristic = simulator.NordicRXCharacteristic(
        None, 1, SimpleNamespace(path="/service0"), simulator.DEFAULT_SERIAL_NUMBER
    )

    characteristic.WriteValue([_UndecodableByte()], {})

    assert len(records_carrying(caplog, error)) == 1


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
    run_main, bluez, caplog, refusal, warning_count
):
    """Each adapter or agent setting BlueZ refuses is a warning; none is an error.

    Why: each refusal was logged as an error, and so was the success of
    setting the discoverable timeout. How the regression manifests: an error
    record, or a warning count that differs from the settings refused.
    """
    bluez.refusal = refusal

    run_main()

    assert len(records_at(caplog, "WARNING")) == warning_count
    assert records_at(caplog, "ERROR") == []


def test_a_defect_in_the_main_loop_is_raised(run_main, mainloop):
    """A defect raised by the main loop ends the simulator with that error.

    Why: ``main`` caught every exception from the loop, logged one line and the
    traceback at info level, and exited as if it had stopped normally. How the
    regression manifests: ``main`` returns instead of raising.
    """
    mainloop.error = SimulatorDefectError("defect in a GLib callback")

    with pytest.raises(SimulatorDefectError):
        run_main()
