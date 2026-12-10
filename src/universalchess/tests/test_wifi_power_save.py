# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Tests for switching Wi-Fi power saving with the power source.

With Wi-Fi power management on, the board's radio dozes between packets. On a
board measured with it on, 5.4% of TCP segments were resends and 661 resends
waited out a full timeout, so API calls that the app answers in milliseconds
took up to 13.8 s in the browser. Turning it off brought resends to 2 in 6,696.
Power saving matters only on battery, so the main app turns it off while the
charger is connected and back on when it is not, and leaves the driver's
setting alone while the power source is still unknown.
"""

import threading
from unittest.mock import MagicMock, patch

import pytest

from universalchess.connectivity import radio
from universalchess.services import wifi_power_save
from universalchess.services.wifi_power_save import (
    WifiPowerSaveController,
    desired_power_save,
    set_wifi_power_save,
)
from universalchess.state.system import (
    POWER_BATTERY,
    POWER_CHARGER,
    POWER_UNKNOWN,
    SystemState,
)

BATTERY_LEVEL = 15
RECHECK_SECONDS = 0.01
WAIT_FOR_THREAD_SECONDS = 2

IWCONFIG_ON = 'wlan0     IEEE 802.11  ESSID:"Home"\n          Power Management:on\n'
IWCONFIG_OFF = 'wlan0     IEEE 802.11  ESSID:"Home"\n          Power Management:off\n'
IW_ON = "Power save: on\n"
IW_OFF = "Power save: off\n"


class TestParsePowerSave:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            # Why: Raspberry Pi OS reports through iwconfig; iw is Armbian's.
            # Regression: a reading flipped, so the controller re-applies the
            # setting every check or never corrects a driver reset.
            (IWCONFIG_ON, True),
            (IWCONFIG_OFF, False),
            (IW_ON, True),
            (IW_OFF, False),
            # Why: no tool, or no wireless interface, gives no reading, and the
            # controller must not treat silence as either state. Regression:
            # False, which would hide that power saving was never read.
            ("", None),
            ("wlan0     no wireless extensions.\n", None),
        ],
    )
    def test_reads_the_power_management_line(self, text, expected):
        """Only an explicit on or off line is a reading; see the cases."""
        assert radio.parse_power_save(text) is expected


class TestDesiredPowerSave:
    @pytest.mark.parametrize(
        ("power_source", "expected"),
        [
            # Why: on the charger, power saving buys nothing and costs resends.
            (POWER_CHARGER, False),
            # Why: on battery the radio's doze is what saves the battery.
            (POWER_BATTERY, True),
            # Why: before the baseboard answers, the source is unknown; the
            # driver's setting stays, because guessing either way invents a
            # reading (see state.system). Regression: a value, not None.
            (POWER_UNKNOWN, None),
        ],
    )
    def test_follows_the_power_source(self, power_source, expected):
        """Power saving is off on the charger, on on battery, untouched when unknown."""
        assert desired_power_save(power_source) is expected


@patch("universalchess.services.wifi_power_save.subprocess.run")
@pytest.mark.parametrize(("enabled", "verb_value"), [(True, "on"), (False, "off")])
def test_set_runs_the_helper_passwordless(mock_run, enabled, verb_value):
    """set_wifi_power_save calls the pinned helper's power-save verb through sudo -n.

    Why this test exists: the service user cannot change power management; the
    helper's sudoers grant is the only route, and ``-n`` makes a missing grant
    fail at once. Failure: a different argv (no -n, the wrong verb, or a
    swapped on/off), or True over a non-zero exit.
    """
    mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
    assert set_wifi_power_save(enabled) is True
    assert mock_run.call_args[0][0] == [
        "sudo",
        "-n",
        wifi_power_save.WIFI_ADMIN,
        "power-save",
        verb_value,
    ]

    mock_run.return_value = MagicMock(
        returncode=1, stdout="", stderr="sudo: a password is required"
    )
    assert set_wifi_power_save(enabled) is False


@patch("universalchess.services.wifi_power_save.subprocess.run", side_effect=OSError("no sudo"))
def test_set_reports_a_missing_helper_as_failure(_mock_run):
    """A subprocess error returns False instead of escaping into the battery poll.

    Why this test exists: the controller runs on the battery-poll thread; an
    exception there would be logged by the observer loop and the setting would
    never be retried. Failure: the OSError propagates.
    """
    assert set_wifi_power_save(False) is False


class _FakeRadio:
    """The radio's power management as the controller sees it."""

    def __init__(self, power_save: bool | None, *, apply_succeeds: bool = True):
        self.power_save = power_save
        self.apply_succeeds = apply_succeeds
        self.applied: list[bool] = []
        self.applied_event = threading.Event()

    def read(self) -> bool | None:
        return self.power_save

    def apply(self, enabled: bool) -> bool:
        self.applied.append(enabled)
        if self.apply_succeeds:
            self.power_save = enabled
        self.applied_event.set()
        return self.apply_succeeds


def _controller(state: SystemState, fake: _FakeRadio) -> WifiPowerSaveController:
    return WifiPowerSaveController(state, read_power_save=fake.read, apply_power_save=fake.apply)


class TestController:
    def test_plugging_in_turns_power_saving_off_and_unplugging_turns_it_on(self):
        """A charger change reported by the battery poll switches power saving at once.

        Why this test exists: the setting must follow the adaptor live, and the
        battery poll's change event is the only signal of it. Failure:
        ``applied`` is empty (the observer was not registered), or holds the
        wrong value for the source.
        """
        state = SystemState()
        fake = _FakeRadio(power_save=True)
        _controller(state, fake).attach()

        state.set_battery(BATTERY_LEVEL, True)
        assert fake.applied == [False]

        state.set_battery(BATTERY_LEVEL, False)
        assert fake.applied == [False, True]

    def test_a_setting_already_in_place_is_not_reapplied(self):
        """When the radio already matches, nothing runs.

        Why this test exists: the battery poll reports level changes too, and
        each would otherwise run sudo for nothing. Failure: ``applied`` is not
        empty.
        """
        state = SystemState()
        fake = _FakeRadio(power_save=False)
        _controller(state, fake).attach()

        state.set_battery(BATTERY_LEVEL, True)
        state.set_battery(BATTERY_LEVEL - 1, True)

        assert fake.applied == []

    def test_an_unknown_power_source_leaves_the_driver_setting(self):
        """Before the baseboard answers, power saving is not touched.

        Why this test exists: an unknown source is not "on the charger"; turning
        power saving off then would drain a board that is on battery. Failure:
        ``applied`` is not empty.
        """
        fake = _FakeRadio(power_save=True)
        _controller(SystemState(), fake).reconcile()

        assert fake.applied == []

    def test_an_unreadable_setting_is_applied_anyway(self):
        """With no reading, the wanted setting is applied.

        Why this test exists: an unreadable radio (iwconfig missing from PATH)
        must not leave power saving on while charging. Failure: ``applied`` is
        empty.
        """
        state = SystemState()
        state.set_battery(BATTERY_LEVEL, True)
        fake = _FakeRadio(power_save=None)
        _controller(state, fake).reconcile()

        assert fake.applied == [False]

    def test_the_periodic_check_restores_a_setting_the_driver_reset(self):
        """A driver that turns power saving back on is corrected by the next check.

        Why this test exists: the brcmfmac driver resets power management when
        the link comes back up, with no charger change to trigger the
        observer. Failure: ``applied`` stays empty, so power saving stays on
        while charging until the charger is replugged.
        """
        state = SystemState()
        state.set_battery(BATTERY_LEVEL, True)
        fake = _FakeRadio(power_save=True)
        controller = _controller(state, fake)

        controller.start(recheck_seconds=RECHECK_SECONDS)
        try:
            assert fake.applied_event.wait(WAIT_FOR_THREAD_SECONDS)
        finally:
            controller.stop()

        assert fake.applied[0] is False

    def test_a_failed_apply_is_retried_by_the_next_check(self):
        """A setting that did not apply is tried again.

        Why this test exists: sudo can fail transiently (the helper being
        replaced during an update). Failure: one attempt only.
        """
        state = SystemState()
        state.set_battery(BATTERY_LEVEL, True)
        fake = _FakeRadio(power_save=True, apply_succeeds=False)
        controller = _controller(state, fake)

        controller.reconcile()
        controller.reconcile()

        assert fake.applied == [False, False]
