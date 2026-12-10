# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Relay Manager for Shadow Target connections.

This module manages relay mode functionality, which connects to a "shadow target"
(typically a real Millennium board) and relays data between it and clients.
This is primarily used for development/debugging to compare emulator responses
against a real device.

The relay manager handles:
- Discovery and connection to shadow target devices
- Bidirectional data relay between shadow target and clients
- Response comparison for debugging emulator behavior

Usage:
    relay_manager = RelayManager(
        target_name="MILLENNIUM CHESS",
        on_data_from_target=handle_target_data,
        on_disconnected=handle_disconnect
    )
    relay_manager.connect()
    relay_manager.send_to_target(data)
"""

import contextlib
import threading
import time

import bluetooth

from universalchess.board.logging import log
from universalchess.managers.rfcomm import RfcommManager


class RelayManager:
    """Manages relay connections to shadow target devices.

    The relay manager connects to a real chess board (shadow target) and relays
    data between it and connected clients. This enables comparing emulator
    responses against a real device for debugging purposes.

    Attributes:
        target_name: Name of the shadow target device to connect to
        connected: Whether currently connected to shadow target
        on_data_from_target: Callback for data received from shadow target
        on_disconnected: Callback when shadow target disconnects

    """

    def __init__(
        self, target_name: str = "MILLENNIUM CHESS", on_data_from_target=None, on_disconnected=None
    ):
        """Initialize the RelayManager.

        Args:
            target_name: Name of the shadow target device to connect to
            on_data_from_target: Callback(data: bytes) for data from shadow target
            on_disconnected: Callback() when shadow target disconnects

        """
        self.target_name = target_name
        self.on_data_from_target = on_data_from_target
        self.on_disconnected = on_disconnected

        # Connection state
        self._socket = None
        self._connected = False
        self._running = False

        # Receiver thread
        self._receiver_thread = None
        self._receiver_started = False

    @property
    def connected(self) -> bool:
        """Check if connected to shadow target."""
        return self._connected

    def find_device(self) -> str | None:
        """Find the shadow target device by name.

        First checks known devices, then performs a discovery scan if not found.

        Returns:
            Device address if found, None otherwise

        Raises:
            OSError: If the discovery scan fails (PyBluez's BluetoothError is an OSError)

        """
        log.info("[RelayManager] Looking for %s device...", self.target_name)

        # First, try to find in known devices using RfcommManager
        controller = RfcommManager()
        addr = controller.find_device_by_name(self.target_name)
        if addr:
            log.info("[RelayManager] Found %s in known devices: %s", self.target_name, addr)
            return addr

        # If not found in known devices, do a discovery scan
        log.info("[RelayManager] Scanning for %s device...", self.target_name)
        devices = bluetooth.discover_devices(duration=8, lookup_names=True, flush_cache=True)

        for addr, name in devices:
            log.info("[RelayManager] Found device: %s (%s)", name, addr)
            if name and self.target_name.upper() in name.upper():
                log.info("[RelayManager] Found %s at address: %s", self.target_name, addr)
                return addr

        log.warning("[RelayManager] %s device not found in scan", self.target_name)
        return None

    def find_service(self, device_addr: str) -> int | None:
        """Find the RFCOMM service on the shadow target device.

        Args:
            device_addr: Bluetooth address of the device

        Returns:
            RFCOMM port number if found, None otherwise

        Raises:
            OSError: If the service query fails

        """
        log.info("[RelayManager] Discovering services on %s...", device_addr)

        services = bluetooth.find_service(address=device_addr)

        for service in services:
            log.info(
                "[RelayManager] Service: %s - Protocol: %s - Port: %s",
                service.get("name", "Unknown"),
                service.get("protocol", "Unknown"),
                service.get("port", "Unknown"),
            )

            if service.get("protocol") == "RFCOMM":
                port = service.get("port")
                if port is not None:
                    log.info("[RelayManager] Found RFCOMM service on port %s", port)
                    return port

        log.warning("[RelayManager] No RFCOMM service found on %s", device_addr)
        return None

    def connect(self) -> bool:
        """Connect to the shadow target device.

        Attempts to find the device and connect to its RFCOMM service.
        If no service is found, tries common RFCOMM ports.

        Returns:
            True if connection successful, False otherwise

        """
        try:
            device_addr = self.find_device()
            if not device_addr:
                log.error("[RelayManager] Could not find shadow target '%s'", self.target_name)
                return False

            port = self.find_service(device_addr)
            if port is None:
                return self._connect_on_common_port(device_addr)

            self._connect_on(device_addr, port)
            return True

        except OSError as e:
            log.error(  # noqa: TRY400 - target out of range or refusing; the message names why
                "[RelayManager] Error connecting to shadow target: %s", e
            )
            return False

    def _connect_on_common_port(self, device_addr: str) -> bool:
        """Connect on the first of the common RFCOMM ports that accepts.

        Returns:
            True if a port accepted, False if none did

        """
        log.info("[RelayManager] Trying common RFCOMM ports...")
        for common_port in [1, 2, 3, 4, 5]:
            log.info("[RelayManager] Attempting connection on port %s...", common_port)
            try:
                self._connect_on(device_addr, common_port)
            except OSError as e:
                log.debug("[RelayManager] Failed on port %s: %s", common_port, e)
            else:
                return True
        log.error("[RelayManager] Could not connect to %s on any common port", device_addr)
        return False

    def _connect_on(self, device_addr: str, port: int) -> None:
        """Connect to ``device_addr`` on ``port`` and start relaying its data.

        Raises:
            OSError: If the connection fails; the socket is closed first

        """
        sock = bluetooth.BluetoothSocket(bluetooth.RFCOMM)
        try:
            sock.connect((device_addr, port))
        except OSError:
            with contextlib.suppress(OSError):
                sock.close()
            raise
        self._socket = sock
        self._connected = True
        self._running = True
        log.info("[RelayManager] Connected to %s on port %s", device_addr, port)
        self._start_receiver()

    def _start_receiver(self) -> None:
        """Start the receiver thread to handle data from shadow target."""
        if not self._receiver_started:
            self._receiver_thread = threading.Thread(
                target=self._receiver_loop, daemon=True, name="RelayManager-Receiver"
            )
            self._receiver_thread.start()
            self._receiver_started = True

    def _receiver_loop(self) -> None:
        """Receive data from shadow target and invoke callback."""
        log.info("[RelayManager] Starting receiver thread")
        try:
            self._receive_until_disconnected()
        except Exception:
            # Thread entry point: a defect would otherwise leave the thread unlogged.
            log.exception("[RelayManager] Receiver thread error")
        finally:
            log.info("[RelayManager] Receiver thread stopped")
            self._connected = False
            if self.on_disconnected:
                try:
                    self.on_disconnected()
                except Exception:
                    # Callback boundary: the session has already ended.
                    log.exception("[RelayManager] Error in on_disconnected callback")

    def _receive_until_disconnected(self) -> None:
        """Deliver each block from the shadow target until its link closes or fails."""
        while self._running and self._connected:
            if self._socket is None:
                time.sleep(0.1)
                continue

            try:
                data = self._socket.recv(1024)
            except OSError as e:
                # PyBluez's BluetoothError is an OSError.
                if self._running:
                    log.warning("[RelayManager] Shadow target link failed: %s", e)
                self._connected = False
                return

            if len(data) == 0:
                log.info("[RelayManager] Shadow target disconnected (empty read)")
                self._connected = False
                return

            data_bytes = bytes(data)
            log.info("[RelayManager] Shadow target -> : %s", data_bytes.hex(" "))
            if self.on_data_from_target:
                try:
                    self.on_data_from_target(data_bytes)
                except Exception:
                    # Callback boundary: the next block is still delivered.
                    log.exception("[RelayManager] Error in on_data_from_target callback")

    def send_to_target(self, data: bytes) -> bool:
        """Send data to the shadow target.

        Args:
            data: Data bytes to send

        Returns:
            True if sent successfully, False if not connected or the link failed

        """
        if not self._connected or self._socket is None:
            log.warning("[RelayManager] Cannot send - not connected to shadow target")
            return False

        log.info("[RelayManager] -> Shadow target: %s", bytes(data).hex(" "))
        try:
            self._socket.send(data)
        except OSError as e:
            log.warning("[RelayManager] Shadow target link failed while sending: %s", e)
            self._connected = False
            return False
        return True

    def stop(self) -> None:
        """Stop the relay manager and close connection."""
        log.info("[RelayManager] Stopping...")
        self._running = False
        self._connected = False

        if self._socket:
            try:
                self._socket.close()
            except OSError as e:
                log.debug("[RelayManager] Error closing socket: %s", e)
            self._socket = None

        log.info("[RelayManager] Stopped")
