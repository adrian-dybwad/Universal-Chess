#!/usr/bin/env python3
# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for the UI-agnostic Bluetooth web helpers (connectivity.bluetooth).

These helpers wrap bt-admin (radio toggle) and BluezPairingManager (adapter
identity, paired-device management) for the web app and the board. Why these
matter:
  * get_status must not raise when BlueZ is unreachable; the card still needs to
    show the radio state. A defect, by contrast, must raise rather than be
    reported as an unreachable BlueZ.
  * scan/manage must delegate to the manager and degrade on an unreachable
    BlueZ.
The radio check is connectivity.radio's, tested in test_radio_status_fallback;
the manager's own D-Bus orchestration is tested in test_bluez_*.
"""

import subprocess  # nosec B404 - only its exception types are used
import unittest
from unittest.mock import MagicMock, patch

import pytest

from universalchess.connectivity import bluetooth as bt
from universalchess.managers.bluez_pairing import BluezUnavailableError

UNREACHABLE = BluezUnavailableError("org.freedesktop.DBus.Error.ServiceUnknown")


class _DefectError(Exception):
    """A defect in code the helper calls, which must not be reported as a BlueZ outage."""


def _proc(returncode=0, stdout="", stderr=""):
    p = MagicMock()
    p.returncode = returncode
    p.stdout = stdout
    p.stderr = stderr
    return p


class TestSetEnabled(unittest.TestCase):
    @patch("universalchess.connectivity.bluetooth.subprocess.run")
    def test_enable_invokes_bt_admin_enable_passwordless(self, mock_run):
        """Enabling the radio routes through `sudo -n bt-admin enable`.

        Why: the web must use the same pinned helper the board uses (one
        privileged path, one NOPASSWD grant) and `-n` so a missing grant fails
        fast instead of hanging on a password prompt. Failure manifestation: a
        regression back to `sudo rfkill unblock` (no helper, no -n) would either
        need a second sudoers grant or block the request waiting for a password.
        """
        mock_run.return_value = _proc(returncode=0)
        assert bt.set_enabled(True, MagicMock()) is True
        argv = mock_run.call_args[0][0]
        assert argv == ["sudo", "-n", bt.BT_ADMIN, "enable"]

    @patch("universalchess.connectivity.bluetooth.subprocess.run")
    def test_disable_invokes_bt_admin_disable(self, mock_run):
        """Disabling routes through `sudo -n bt-admin disable`."""
        mock_run.return_value = _proc(returncode=0)
        assert bt.set_enabled(False, MagicMock()) is True
        assert mock_run.call_args[0][0] == ["sudo", "-n", bt.BT_ADMIN, "disable"]

    @patch("universalchess.connectivity.bluetooth.subprocess.run")
    def test_nonzero_exit_reports_failure(self, mock_run):
        """A non-zero helper exit (e.g. missing sudo grant) returns False.

        Failure manifestation: returning True on a failed toggle would tell the
        UI the radio changed state when it did not.
        """
        mock_run.return_value = _proc(returncode=1, stderr="sudo: a password is required")
        assert bt.set_enabled(True, MagicMock()) is False


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(OSError("sudo: not found"), id="not-runnable"),
        pytest.param(subprocess.TimeoutExpired(["sudo"], 5), id="timed-out"),
    ],
)
def test_a_toggle_that_cannot_run_reports_failure_with_a_warning(error):
    # Why: the board menu's toggle and the web endpoint report a toggle that
    # did not happen; a helper that cannot be spawned or hangs is such a case,
    # an expected condition logged without a traceback. Manifests as either
    # caller raising, or the failure logged at error level (TRY400).
    log = MagicMock()
    with patch.object(bt.subprocess, "run", side_effect=error) as run:
        assert bt.set_enabled(False, log) is False

    run.assert_called_once()
    log.warning.assert_called_once()
    log.error.assert_not_called()


def test_a_defect_in_the_toggle_raises():
    # Why: only failures to run the helper are reported as a failed toggle.
    # Manifests as a defect here (ValueError is what subprocess raises for
    # invalid arguments) shown as "could not toggle" with nothing to debug.
    with (
        patch.object(bt.subprocess, "run", side_effect=ValueError("bad argument")),
        pytest.raises(ValueError, match="bad argument"),
    ):
        bt.set_enabled(True, MagicMock())


class TestGetAdapterIdentity(unittest.TestCase):
    def test_reads_the_name_and_address_from_bluez(self):
        """The identity is the manager's adapter name and address.

        Failure manifestation: the board readout and web card show no MAC.
        """
        manager = MagicMock()
        manager.get_adapter_info.return_value = {"name": "DGT PEGASUS", "address": "AA:BB"}
        assert bt.get_adapter_identity(manager, MagicMock()) == {
            "name": "DGT PEGASUS",
            "address": "AA:BB",
        }

    def test_unreachable_bluez_yields_empty_fields_with_a_warning(self):
        """An unreachable BlueZ yields empty strings, so the readout shows the rest.

        Failure manifestation: the board's Bluetooth screen fails to open when
        bluetoothd is stopped.
        """
        manager = MagicMock()
        manager.get_adapter_info.side_effect = UNREACHABLE
        log = MagicMock()
        assert bt.get_adapter_identity(manager, log) == {"name": "", "address": ""}
        log.warning.assert_called_once()

    def test_a_defect_reading_the_adapter_raises(self):
        """A defect is raised, not shown as a missing MAC.

        Failure manifestation: a bug in the manager reads as "no adapter" with
        only a warning to find it by.
        """
        manager = MagicMock()
        manager.get_adapter_info.side_effect = _DefectError("bug")
        with pytest.raises(_DefectError):
            bt.get_adapter_identity(manager, MagicMock())


class TestGetStatus(unittest.TestCase):
    @patch("universalchess.connectivity.bluetooth.bluetooth_enabled", return_value=True)
    def test_status_includes_paired_when_enabled(self, _enabled):
        """When enabled, status includes the manager's paired-device list.

        Failure manifestation: dropping the paired list would leave the manage
        UI empty even with bonded devices.
        """
        manager = MagicMock()
        manager.list_paired_devices.return_value = [
            {"address": "AA:BB:CC:DD:EE:FF", "name": "KB", "connected": True}
        ]
        status = bt.get_status(manager=manager, log=MagicMock())
        assert status["enabled"] is True
        assert status["paired"] == [
            {"address": "AA:BB:CC:DD:EE:FF", "name": "KB", "connected": True}
        ]

    @patch("universalchess.connectivity.bluetooth.bluetooth_enabled", return_value=True)
    def test_status_survives_dbus_error(self, _enabled):
        """A D-Bus failure listing paired devices yields an empty list, not a raise.

        Failure manifestation: the status endpoint must still return the radio
        state when BlueZ is unreachable rather than 500.
        """
        manager = MagicMock()
        manager.list_paired_devices.side_effect = UNREACHABLE
        status = bt.get_status(manager=manager, log=MagicMock())
        # The locally-read radio state survives; the paired list degrades to empty
        # instead of raising. The advertising/link blocks come from the board's
        # broadcast cache (absent here), so adv_state falls back to 'unknown'
        # rather than a false failure.
        assert status["enabled"] is True
        assert status["paired"] == []
        assert status["adv_state"] == "unknown"

    @patch("universalchess.connectivity.bluetooth.bluetooth_enabled", return_value=True)
    def test_a_defect_listing_paired_devices_raises(self, _enabled):
        """A defect is raised, not shown as an empty paired list.

        Failure manifestation: a bug in the manager reads as "no paired
        devices" with only a warning to find it by.
        """
        manager = MagicMock()
        manager.list_paired_devices.side_effect = _DefectError("bug")
        with pytest.raises(_DefectError):
            bt.get_status(manager=manager, log=MagicMock())

    @patch("universalchess.connectivity.bluetooth.bluetooth_enabled", return_value=False)
    def test_status_skips_listing_when_disabled(self, _enabled):
        """When the radio is off, paired devices are not queried.

        Failure manifestation: querying BlueZ with the radio off wastes a D-Bus
        round-trip and can error; the list should simply be empty.
        """
        manager = MagicMock()
        status = bt.get_status(manager=manager, log=MagicMock())
        # Radio off: paired list stays empty and BlueZ is not queried. The
        # advertising/link blocks still come from the (absent) board cache, so
        # they read as 'unknown'/disconnected rather than being omitted.
        assert status["enabled"] is False
        assert status["paired"] == []
        assert status["link"]["connected"] is False
        manager.list_paired_devices.assert_not_called()


class TestManageDelegation(unittest.TestCase):
    def test_actions_delegate_to_manager(self):
        """connect/disconnect/forget delegate to the matching manager method.

        Failure manifestation: a mis-wired action (e.g. forget calling connect)
        would silently perform the wrong operation on the device.
        """
        manager = MagicMock()
        manager.connect_device.return_value = True
        manager.disconnect_device.return_value = True
        manager.forget_device.return_value = True

        assert bt.connect_device("AA:BB:CC:DD:EE:FF", manager=manager) is True
        assert bt.disconnect_device("AA:BB:CC:DD:EE:FF", manager=manager) is True
        assert bt.forget_device("AA:BB:CC:DD:EE:FF", manager=manager) is True
        manager.connect_device.assert_called_once_with("AA:BB:CC:DD:EE:FF")
        manager.disconnect_device.assert_called_once_with("AA:BB:CC:DD:EE:FF")
        manager.forget_device.assert_called_once_with("AA:BB:CC:DD:EE:FF")

    def test_connect_status_preserves_auth_failure(self):
        """Web Bluetooth wrapper exposes auth_failed instead of collapsing it.

        Failure manifestation: the web endpoint would show a generic connect
        failure and never offer to remove a stale saved pairing.
        """
        manager = MagicMock()
        manager.connect_device_status.return_value = "auth_failed"

        assert bt.connect_device_status("AA:BB:CC:DD:EE:FF", manager=manager) == "auth_failed"

        manager.connect_device_status.assert_called_once_with("AA:BB:CC:DD:EE:FF")

    def test_scan_degrades_to_empty_on_error(self):
        """A discovery failure yields an empty list, not a raise.

        Failure manifestation: a transient D-Bus error during scan would 500 the
        scan endpoint instead of returning "no devices found".
        """
        manager = MagicMock()
        manager.discover_keyboards.side_effect = UNREACHABLE
        log = MagicMock()
        assert bt.scan_keyboards(manager=manager, log=log) == []
        log.warning.assert_called_once()

    def test_a_defect_in_the_scan_raises(self):
        """A defect is raised, not shown as "no devices found".

        Failure manifestation: a bug in discovery reads as an empty room with
        only a warning to find it by.
        """
        manager = MagicMock()
        manager.discover_keyboards.side_effect = _DefectError("bug")
        with pytest.raises(_DefectError):
            bt.scan_keyboards(manager=manager, log=MagicMock())

    def test_scan_uses_committed_manager_timeout_by_default(self):
        """Web scan keeps the manager's 12-second keyboard discovery window.

        Failure manifestation: shortening the web wrapper timeout makes
        intermittently discoverable keyboards vanish from the web UI even though
        the committed board/menu discovery path can still find them.
        """
        manager = MagicMock()
        manager.discover_keyboards.return_value = []

        assert bt.scan_keyboards(manager=manager, log=MagicMock()) == []

        manager.discover_keyboards.assert_called_once_with(timeout=12)


if __name__ == "__main__":
    unittest.main()
