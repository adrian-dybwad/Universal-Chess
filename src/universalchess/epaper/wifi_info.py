# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""WiFi status information module.

Provides functions to query WiFi adapter status and format
WiFi information for display in menus.

Supports subscribing to WiFi status changes via callbacks.
"""

import os
import pathlib
import subprocess  # nosec B404  # trusted, fixed-arg network tool invocations below
import threading
from collections.abc import Callable

from universalchess.connectivity import radio as wifi_radio
from universalchess.connectivity.mdns import current_mdns_name, mdns_web_url
from universalchess.i18n import t
from universalchess.paths import WIFI_ADMIN

try:
    from universalchess.board.logging import log
except ImportError:
    import logging

    log = logging.getLogger(__name__)


_hook_notification_file = "/var/run/dgtcm-wifi-hook-notify"
MONITOR_POLL_SECONDS = 5.0
# How long unsubscribing waits for the monitor to finish a status read.
MONITOR_STOP_TIMEOUT_SECONDS = 3.0

# The WiFi adapter's MAC address. Absent on a board with no WiFi adapter.
WLAN_MAC_ADDRESS_PATH = pathlib.Path("/sys/class/net/wlan0/address")

# What running a network tool raises: OSError when it cannot be started,
# SubprocessError (TimeoutExpired) when it does not finish in time.
_TOOL_ERRORS = (OSError, subprocess.SubprocessError)


def get_wifi_status() -> dict:
    """Get current WiFi adapter status and connection information.

    Returns:
        Dictionary with keys:
        - enabled: bool, whether WiFi is enabled (not blocked by rfkill)
        - connected: bool, whether connected to a network
        - ssid: str, current network SSID (empty if not connected)
        - ip_address: str, IP address (empty if not connected)
        - netmask: str, subnet mask (empty if not available)
        - gateway: str, default gateway (empty if not available)
        - signal: int, signal strength percentage (0-100, 0 if not connected)
        - frequency: str, connection frequency (e.g., "2.4 GHz", empty if not connected)
        - mac_address: str, WiFi adapter MAC address
        - web_url: str, the web UI's ``http://<hostname>.local`` address, empty
          without an IP address: the URL cannot answer before then, so naming
          it would send the user to a page that does not load. The board's
          WiFi screen and the web Connectivity card both show this value.

    """
    status = {
        "enabled": False,
        "connected": False,
        "ssid": "",
        "ip_address": "",
        "netmask": "",
        "gateway": "",
        "signal": 0,
        "frequency": "",
        "mac_address": "",
        "web_url": "",
    }

    # Check rfkill / sysfs. ``rfkill`` lives in /sbin on Armbian and is not
    # on a login PATH; wireless-tools (iwgetid/iwconfig) is not installed.
    status["enabled"] = wifi_radio.wifi_enabled()

    # link_status prefers iw (the only option on Armbian) and falls back to
    # wireless-tools for signal and band on images where iw reports neither.
    link = wifi_radio.link_status()
    if link["connected"] and link["ssid"]:
        status["ssid"] = link["ssid"]
        status["connected"] = True
        if link["signal_dbm"] is not None:
            status["signal"] = wifi_radio.dbm_to_percent(link["signal_dbm"])
        status["frequency"] = link["frequency"]

    # Get IP address and netmask via ip command
    if status["connected"]:
        try:
            result = subprocess.run(
                ["ip", "-o", "-4", "addr", "show", "wlan0"],  # noqa: S607  # nosec B603 B607
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if result.returncode == 0:
                # Parse output like: "3: wlan0    inet 192.168.1.100/24 brd 192.168.1.255 scope global wlan0"
                parts = result.stdout.split()
                for i, part in enumerate(parts):
                    if part == "inet" and i + 1 < len(parts):
                        ip_cidr = parts[i + 1]
                        if "/" in ip_cidr:
                            ip, cidr = ip_cidr.split("/")
                            status["ip_address"] = ip
                            # Convert CIDR to netmask
                            cidr_int = int(cidr)
                            mask = (0xFFFFFFFF >> (32 - cidr_int)) << (32 - cidr_int)
                            status["netmask"] = (
                                f"{(mask >> 24) & 0xFF}.{(mask >> 16) & 0xFF}.{(mask >> 8) & 0xFF}.{mask & 0xFF}"
                            )
                        else:
                            status["ip_address"] = ip_cidr
                        break
        except (*_TOOL_ERRORS, ValueError) as e:
            # ValueError: an address whose prefix length is not a number.
            log.warning("[WiFi] Failed to get IP address: %s", e)

        # Fallback to hostname -I if ip command didn't work
        if not status["ip_address"]:
            try:
                result = subprocess.run(
                    ["hostname", "-I"],  # noqa: S607  # nosec B603 B607
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                ips = result.stdout.strip().split()
                if ips:
                    status["ip_address"] = ips[0]
            except _TOOL_ERRORS as e:
                log.debug("[WiFi] hostname -I IP fallback failed: %s", e)

        if status["ip_address"]:
            status["web_url"] = mdns_web_url(current_mdns_name())

    # Get gateway
    try:
        result = subprocess.run(
            ["ip", "route", "show", "default"],  # noqa: S607  # nosec B603 B607
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if result.returncode == 0:
            # Parse output like: "default via 192.168.1.1 dev wlan0"
            parts = result.stdout.split()
            for i, part in enumerate(parts):
                if part == "via" and i + 1 < len(parts):
                    status["gateway"] = parts[i + 1]
                    break
    except _TOOL_ERRORS as e:
        log.warning("[WiFi] Failed to get gateway: %s", e)

    try:
        status["mac_address"] = WLAN_MAC_ADDRESS_PATH.read_text().strip().upper()
    except FileNotFoundError:
        # No WiFi adapter; the status is polled every five seconds, so this stays at debug.
        log.debug("[WiFi] No adapter MAC address at %s", WLAN_MAC_ADDRESS_PATH)
    except OSError as e:
        log.warning("[WiFi] Failed to get MAC address: %s", e)

    return status


def format_status_label(status: dict) -> str:
    """Format WiFi status into a multi-line label for display.

    Shows SSID, IP address, the web UI's URL on the line under it, signal
    strength, and other connection details.

    Args:
        status: Dictionary from get_wifi_status()

    Returns:
        Multi-line string for display

    """
    lines = []

    if status["connected"]:
        # Connected - show network details
        lines.append(status["ssid"])

        if status["ip_address"]:
            lines.append(status["ip_address"])
            lines.append(status["web_url"])

        if status["signal"] > 0:
            lines.append(t("wifi.signal", percent=status["signal"]))

        if status["frequency"]:
            lines.append(status["frequency"])
    elif status["enabled"]:
        lines.append(t("common.not_connected"))
        lines.append(t("wifi.enabled"))
    else:
        lines.append(t("wifi.disabled"))

    return "\n".join(lines)


def _wifi_admin(action: str) -> bool:
    """Run the pinned ``uc-wifi-admin`` helper for a radio ``action``.

    Routes the toggle through the same passwordless helper the scan and connect
    paths use, so there is one privileged path and one NOPASSWD grant. Uses
    ``sudo -n`` so a missing grant fails fast and is logged rather than hanging on
    a password prompt, and checks the return code: the previous direct
    ``sudo rfkill`` passed no ``check`` and never read ``returncode``, so it
    returned True on any non-exception and a denied sudo was reported to the UI as
    a working switch.
    """
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603 B607
            ["sudo", "-n", WIFI_ADMIN, action],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if result.returncode != 0:
            err = (result.stderr or result.stdout or "").strip() or "unknown error"
            log.error("[WiFi] uc-wifi-admin %s failed: %s", action, err)
            return False
        log.info("[WiFi] Radio %sd via uc-wifi-admin", action)
        return True
    except _TOOL_ERRORS as e:
        log.error(  # noqa: TRY400 - sudo missing or the helper timed out; the message names which
            "[WiFi] Failed to %s: %s", action, e
        )
        return False


def enable_wifi() -> bool:
    """Enable the WiFi radio. Returns command success."""
    return _wifi_admin("enable")


def disable_wifi() -> bool:
    """Disable the WiFi radio. Returns command success."""
    return _wifi_admin("disable")


def _status_changed(old: dict | None, new: dict) -> bool:
    """Check if WiFi status has meaningfully changed.

    Compares key fields to determine if subscribers should be notified.
    Only checks connection-related fields, not signal strength (which
    fluctuates constantly and would cause excessive refreshes).

    Args:
        old: Previous status dict (may be None on first check)
        new: Current status dict

    Returns:
        True if status changed, False otherwise

    """
    if old is None:
        return True

    # Compare only connection-related fields (not signal strength which fluctuates)
    # Signal changes are cosmetic and don't need menu refreshes
    fields_to_check = ["enabled", "connected", "ssid", "ip_address"]
    for field in fields_to_check:
        if old.get(field) != new.get(field):
            return True
    return False


class _WifiMonitor:
    """Polls the WiFi status on a thread while anyone is subscribed.

    Each run of the thread has its own stop event. A shared event and running
    flag let a monitor whose stop had timed out (blocked in a status read) carry
    on beside the next one, once a new subscriber cleared the event and set the
    flag again.
    """

    def __init__(self) -> None:
        """Create a monitor with no subscribers and no thread."""
        self._lock = threading.Lock()
        self._subscribers: list[Callable[[dict], None]] = []
        self._stop: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._last_status: dict | None = None
        self._last_hook_mtime = 0.0

    @property
    def last_status(self) -> dict | None:
        """The status most recently notified, or None before the first."""
        return self._last_status

    def subscribe(self, callback: Callable[[dict], None]) -> None:
        """Add ``callback`` and start the thread if it is not running."""
        with self._lock:
            if callback not in self._subscribers:
                self._subscribers.append(callback)
                log.debug("[WiFi] Subscriber added, total: %d", len(self._subscribers))
            if self._stop is not None:
                return
            self._stop = threading.Event()
            self._thread = threading.Thread(
                target=self._run, args=(self._stop,), name="wifi-monitor", daemon=True
            )
            self._thread.start()
        log.debug("[WiFi] Monitor thread started")

    def unsubscribe(self, callback: Callable[[dict], None]) -> None:
        """Remove ``callback``; stop the thread when no subscriber remains.

        The join happens outside the lock, which the thread takes to read the
        subscriber list, and is skipped when the last subscriber leaves from
        inside its own callback, on the monitor thread itself.
        """
        with self._lock:
            try:
                self._subscribers.remove(callback)
                log.debug("[WiFi] Subscriber removed, remaining: %d", len(self._subscribers))
            except ValueError:
                # Unsubscribe for a callback that was never subscribed. Not fatal, but
                # worth a debug line since it usually means a caller lifecycle bug
                # (double-unsubscribe, or unsubscribing something never registered).
                log.debug("[WiFi] unsubscribe() for a callback that was not subscribed")
            if self._subscribers or self._stop is None:
                return
            stop, thread = self._stop, self._thread
            self._stop = None
            self._thread = None
        stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=MONITOR_STOP_TIMEOUT_SECONDS)
            if thread.is_alive():
                log.warning("[WiFi] Monitor thread did not stop within timeout")
        log.debug("[WiFi] Monitor thread stopped (no subscribers)")

    def _run(self, stop: threading.Event) -> None:
        """Poll until ``stop`` is set, notifying on a change or a dhcpcd hook."""
        log.debug("[WiFi] Monitor thread started")
        while not stop.is_set():
            try:
                hook_notified = self._hook_notified()
                current_status = get_wifi_status()
                if _status_changed(self._last_status, current_status) or hook_notified:
                    log.debug(
                        "[WiFi] Status changed: connected=%s, ssid=%s",
                        current_status["connected"],
                        current_status["ssid"],
                    )
                    self._last_status = current_status
                    self._notify(current_status)
            except Exception:
                # Thread loop boundary: a defect in one poll must not stop the monitor.
                log.exception("[WiFi] Monitor loop error")
            stop.wait(timeout=MONITOR_POLL_SECONDS)
        log.debug("[WiFi] Monitor thread stopped")

    def _hook_notified(self) -> bool:
        """Return whether the dhcpcd hook has touched its file since the last check."""
        if not os.path.exists(_hook_notification_file):
            return False
        try:
            current_mtime = os.path.getmtime(_hook_notification_file)
        except OSError as e:
            # Removed between the exists() check and the read.
            log.debug("[WiFi] Error checking hook notification: %s", e)
            return False
        if current_mtime <= self._last_hook_mtime:
            return False
        self._last_hook_mtime = current_mtime
        log.debug("[WiFi] dhcpcd hook notification detected")
        return True

    def _notify(self, status: dict) -> None:
        """Call every current subscriber with ``status``; drop any that raise.

        Iterates a copy taken under the lock, so a subscriber that unsubscribes
        in its callback (or one added meanwhile) cannot shift the list under
        the loop and cause the next subscriber to be skipped.
        """
        with self._lock:
            subscribers = list(self._subscribers)
        failed_subscribers = []
        for callback in subscribers:
            try:
                callback(status)
            except Exception:
                # Callback boundary: the other subscribers are still notified.
                log.exception("[WiFi] Subscriber callback failed")
                failed_subscribers.append(callback)
        if not failed_subscribers:
            return
        with self._lock:
            for callback in failed_subscribers:
                if callback in self._subscribers:
                    self._subscribers.remove(callback)


_monitor = _WifiMonitor()


def subscribe(callback: Callable[[dict], None]) -> None:
    """Subscribe to WiFi status change notifications.

    The callback will be called with the current status dict whenever
    WiFi status changes (connect, disconnect, enable, disable, signal change).

    Starts the monitor thread if not already running.

    Args:
        callback: Function to call with status dict when status changes

    """
    _monitor.subscribe(callback)


def unsubscribe(callback: Callable[[dict], None]) -> None:
    """Unsubscribe from WiFi status change notifications.

    Stops the monitor thread if no subscribers remain.

    Args:
        callback: Previously subscribed callback function

    """
    _monitor.unsubscribe(callback)


def get_last_status() -> dict | None:
    """Get the last cached WiFi status.

    Returns the most recent status from the monitor thread,
    or None if no status has been cached yet.

    Returns:
        Last status dict, or None if not available

    """
    return _monitor.last_status
