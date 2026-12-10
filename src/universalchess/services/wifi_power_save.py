# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Wi-Fi power saving that follows the power source.

With power management on, the radio dozes between packets and misses some of
them. On a Pi Zero 2 W measured that way, 5.4% of TCP segments were resends and
661 of them waited out a full retransmission timeout, so API calls the app
answers in milliseconds reached the browser after up to 13.8 s. Turning it off
brought resends to 2 in 6,696. The doze only pays for itself on battery, so the
setting is:

- off while the charger is connected,
- on while the board runs on battery,
- left as the driver set it while the power source is still unknown, because
  either choice then would invent a reading (see :mod:`universalchess.state.system`).

The setting is applied when the battery poll reports a change, and checked
again on a fixed interval because the brcmfmac driver turns power management
back on when the link comes back up, with no charger change to report it.

Caveat: the battery poll treats only charger states 1 and 2 as plugged in. If
the baseboard reports charge-complete as another state (suspected, and logged
by the poll to confirm), a fully charged board on mains turns power saving
back on.
"""

import subprocess  # nosec B404 - fixed argv to the pinned root helper, never shell=True
import threading
from collections.abc import Callable

try:
    from universalchess.board.logging import log
except ImportError:
    import logging

    log = logging.getLogger(__name__)

from universalchess.paths import WIFI_ADMIN
from universalchess.state.system import POWER_BATTERY, POWER_CHARGER, SystemState

RECHECK_SECONDS = 60
_HELPER_TIMEOUT_SECONDS = 5

_DESIRED_BY_SOURCE = {POWER_CHARGER: False, POWER_BATTERY: True}


def desired_power_save(power_source: int) -> bool | None:
    """Power saving wanted for ``power_source``; None means leave the driver's setting."""
    return _DESIRED_BY_SOURCE.get(power_source)


def set_wifi_power_save(enabled: bool) -> bool:
    """Set Wi-Fi power management through the root helper; True if it applied.

    ``sudo -n`` makes a missing grant fail at once instead of waiting on a
    password prompt. Failures are logged and reported as False, not raised,
    because the caller runs on the battery-poll thread and retries on its next
    check.
    """
    value = "on" if enabled else "off"
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603 B607 - fixed argv; sudo resolves from the service PATH, the helper path is pinned
            ["sudo", "-n", WIFI_ADMIN, "power-save", value],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=_HELPER_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("[WifiPowerSave] Could not run %s power-save %s: %s", WIFI_ADMIN, value, exc)
        return False
    if result.returncode != 0:
        log.warning(
            "[WifiPowerSave] power-save %s failed (exit %d): %s",
            value,
            result.returncode,
            result.stderr.strip(),
        )
        return False
    return True


class WifiPowerSaveController:
    """Keeps Wi-Fi power management matching the power source in ``state``.

    Reading and applying the setting are injected so the decision runs in tests
    without a radio or sudo.
    """

    def __init__(
        self,
        state: SystemState,
        *,
        read_power_save: Callable[[], bool | None],
        apply_power_save: Callable[[bool], bool],
    ):
        self._state = state
        self._read_power_save = read_power_save
        self._apply_power_save = apply_power_save
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def reconcile(self) -> None:
        """Apply the wanted setting if the radio does not already have it.

        An unreadable setting is applied anyway, so a missing reader cannot
        leave power saving on while charging. Serialised because the battery
        poll and the periodic check call this from different threads.
        """
        desired = desired_power_save(self._state.power_source)
        if desired is None:
            return
        with self._lock:
            if self._read_power_save() is desired:
                return
            if self._apply_power_save(desired):
                log.info("[WifiPowerSave] Wi-Fi power saving %s", "on" if desired else "off")

    def attach(self) -> None:
        """Reconcile whenever the battery poll reports a battery or charger change."""
        self._state.on_battery_change(self.reconcile)

    def start(self, recheck_seconds: float = RECHECK_SECONDS) -> None:
        """Attach to battery changes and recheck every ``recheck_seconds``."""
        if self._thread is not None:
            return
        self.attach()
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._recheck_loop,
            args=(recheck_seconds,),
            name="wifi-power-save",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop the periodic check and detach from battery changes."""
        self._state.remove_observer(self.reconcile)
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=_HELPER_TIMEOUT_SECONDS)
            self._thread = None

    def _recheck_loop(self, recheck_seconds: float) -> None:
        while not self._stop_event.wait(recheck_seconds):
            self.reconcile()
