# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Bluetooth device-management and keyboard-pairing menu helpers.

The top-level Bluetooth menu (status readout, advertised names, enable toggle)
and the paired-device management flow (list -> detail -> connect/disconnect/forget
and the stale-pairing confirm) are data-driven from the shared catalog
(``bluetooth`` container and its ``bluetooth.devices.list`` / ``bluetooth.device.*``
sub-containers), filled by the board's ``bluetooth_status`` and
``bluetooth_paired_devices`` providers and driven by the connect/disconnect/forget
actions in main. This module keeps the pure ``paired_device_rows`` transform those
providers reuse, plus the one remaining imperative flow -- the continuous
keyboard-pairing scan with on-board passkey display -- invoked as the catalog's
Pair action.
"""

import time

from universalchess.epaper import SplashScreen
from universalchess.epaper.framework.render_wait import wait_for_render
from universalchess.i18n import t
from universalchess.menus.engine import MenuRow

_SPLASH_RENDER_TIMEOUT_SECONDS = 2.0


def _has_friendly_name(device: dict) -> bool:
    """Return True if a discovered device advertises a real, selectable name.

    Filters out the placeholders used for nameless devices: the literal
    "Unknown", the raw address, or the address with ':' replaced by '-'. A device
    often appears mid-discovery with an address-only name before BlueZ resolves
    the friendly name; this hides it until a real name arrives. A real keyboard
    advertises a proper name and therefore passes.
    """
    name = (device.get("name") or "").strip()
    address = (device.get("address") or "").strip()
    if not name or name == "Unknown":
        return False
    upper = name.upper()
    addr_upper = address.upper()
    return upper != addr_upper and upper != addr_upper.replace(":", "-")


def show_splash(board, message: str, hold_seconds: float = 0.0) -> None:
    """Show a full-screen status message, optionally holding it briefly.

    Forces a full e-paper refresh: ``add_widget`` schedules a partial refresh,
    which renders full-screen content at low contrast (the "faded/unreadable"
    look) when it draws over the menu that was underneath. A full refresh draws
    the message crisply. The brief flash is the correct trade for legibility on
    a transient status screen.
    """
    board.display_manager.clear_widgets(addStatusBar=False)
    board.display_manager.add_widget(
        SplashScreen(board.display_manager.update, message=message, leave_room_for_status_bar=False)
    )
    # The caller's next step does not depend on this refresh; the wait only
    # keeps the status readable before it moves on.
    wait_for_render(
        board.display_manager.update(full=True, immediate=True),
        _SPLASH_RENDER_TIMEOUT_SECONDS,
        "[Bluetooth] Splash",
    )
    if hold_seconds > 0:
        time.sleep(hold_seconds)


# Caps on rows shown in the device/keyboard lists; the two BT lists match so they
# scroll/paginate identically.
_PAIRED_DEVICE_LIST_LIMIT = 10
_KEYBOARD_LIST_LIMIT = 10
_DEVICE_LABEL_MAX_CHARS = 18


def paired_device_rows(devices: list[dict]) -> list[MenuRow]:
    """Build engine rows for the paired-device list (the provider's output).

    Pure transform from BlueZ paired devices to platform-neutral rows: one
    selectable row per device, keyed by ``address`` so the engine's
    ``bluetooth_device_select`` item action opens the right device, labelled with
    the (truncated) name. Returns a single non-selectable 'No devices' row when
    nothing is paired so the list never renders blank and can still be backed out
    of -- the placeholder the deleted imperative loop used to insert.

    Like ``wifi_network_rows`` this sets no e-paper chrome (``MenuRow`` is
    platform-neutral); the board renderer applies default entry chrome. Kept pure
    so row construction is unit-tested rather than buried in a board closure.
    """
    rows: list[MenuRow] = []
    for dev in devices[:_PAIRED_DEVICE_LIST_LIMIT]:
        name = str(dev.get("name") or dev.get("address") or "")
        rows.append(
            MenuRow(key=dev["address"], label=name[:_DEVICE_LABEL_MAX_CHARS], icon="bluetooth")
        )
    if not rows:
        rows.append(
            MenuRow(
                key="__none__", label=t("common.no_devices"), icon="bluetooth", selectable=False
            )
        )
    return rows


def bluez_not_responding_rows() -> list[MenuRow]:
    """Rows for the paired-device list when BlueZ did not answer the read.

    One non-selectable row saying so, keyed ``__none__`` like the empty list, so
    the list can still be backed out of. 'No devices' would claim nothing is
    paired when the pairings were never read.
    """
    return [
        MenuRow(
            key="__none__",
            label=t("bluetooth.not_responding"),
            icon="bluetooth",
            selectable=False,
        )
    ]


def keyboard_rows(named_devices: list[dict], scanning: bool) -> list[MenuRow]:
    """Build engine rows for the keyboard-discovery list (the provider's output).

    Pure transform from the live scan results to platform-neutral rows: one
    selectable row per discovered, named keyboard, keyed by ``address`` so the
    engine's ``bluetooth_pair_select`` item action pairs the right device. When
    none have been found yet, returns a single non-selectable placeholder --
    "Scanning..." (keyed ``__scanning__``) while discovery is still running, or
    "No devices" (keyed ``__none__``) once it has ended -- so the screen is never
    blank and the user can tell whether the board is still looking.

    Callers pass only devices that already advertise a friendly name (see
    :func:`_has_friendly_name`); nameless mid-discovery entries are filtered out
    upstream so a real keyboard is not buried among anonymous ones. Like the other
    list providers this sets no e-paper chrome; the board renderer applies default
    entry chrome.
    """
    rows: list[MenuRow] = []
    for dev in named_devices[:_KEYBOARD_LIST_LIMIT]:
        name = str(dev.get("name") or "")
        rows.append(
            MenuRow(key=dev["address"], label=name[:_DEVICE_LABEL_MAX_CHARS], icon="bluetooth")
        )
    if not rows:
        rows.append(
            MenuRow(
                key="__scanning__" if scanning else "__none__",
                label=t("common.scanning") if scanning else t("common.no_devices"),
                icon="bluetooth",
                selectable=False,
            )
        )
    return rows
