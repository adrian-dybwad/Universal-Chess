# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""The long-lived handles main() builds once and keeps for the life of the process.

The menu manager, the connection manager, the Bluetooth servers and managers,
the relay to a shadow target, the Wi-Fi power-save controller and the GLib
mainloop are created in main() and read by callbacks on every thread. They were
module globals, each assigned under its own ``global`` statement and read bare
elsewhere, and "is a client connected, and which one" was answered inline from
two of them wherever a sender needed to know.

Unlike :class:`~universalchess.app.game_runtime.GameRuntime` these are not
released together: shutdown interleaves them with the game and the system
services in an order of its own, so they are read field by field there.
"""

from dataclasses import dataclass
from typing import Any


@dataclass
class AppServices:
    """Handles main() creates, all None until it does (and in tests and tools).

    Attributes:
        device_name: The Bluetooth device name from the command line.
        relay_mode: Whether messages go to a shadow target instead of the client.
        menu_manager: The MenuManager, once main() has configured it.
        connection_manager: Routes client data to the game or the pending queue.
        mainloop: The GLib mainloop BLE runs on.
        ble_manager: The BLE GATT server.
        rfcomm_server: The classic-Bluetooth RFCOMM server.
        bluez_pairing_manager: Pairs keyboards from the host side, created on
            first use.
        bt_keyboard_manager: Reads paired Bluetooth keyboards.
        relay_manager: The connection to the shadow target in relay mode.
        wifi_power_save: Follows the power source; None on a board without Wi-Fi.

    """

    device_name: str | None = None
    relay_mode: bool = False
    menu_manager: Any | None = None
    connection_manager: Any | None = None
    mainloop: Any | None = None
    ble_manager: Any | None = None
    rfcomm_server: Any | None = None
    bluez_pairing_manager: Any | None = None
    bt_keyboard_manager: Any | None = None
    relay_manager: Any | None = None
    wifi_power_save: Any | None = None

    @property
    def ble_connected(self) -> bool:
        """Whether a client is connected over BLE."""
        return self.ble_manager is not None and bool(self.ble_manager.connected)

    @property
    def rfcomm_connected(self) -> bool:
        """Whether a client is connected over RFCOMM."""
        return self.rfcomm_server is not None and bool(self.rfcomm_server.connected)

    @property
    def client_connected(self) -> bool:
        """Whether a client is connected over either transport."""
        return self.ble_connected or self.rfcomm_connected

    @property
    def client_label(self) -> str:
        """The connected client's name for the log: BLE's emulator, else ``rfcomm``.

        ``unknown`` when nothing is connected or BLE has not identified the client.
        """
        if self.ble_connected:
            return self.ble_manager.client_type or "unknown"
        if self.rfcomm_connected:
            return "rfcomm"
        return "unknown"
