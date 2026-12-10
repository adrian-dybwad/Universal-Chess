# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""RFCOMM Server Manager.

Manages Bluetooth RFCOMM server socket, client connections, and data routing.
Encapsulates socket lifecycle with clean start/stop semantics.
"""

import contextlib
import subprocess  # nosec B404 - only its exception types are used here
import threading
import time
from collections.abc import Callable
from typing import Protocol

from universalchess.board.logging import log
from universalchess.i18n import t


class _Closable(Protocol):
    def close(self) -> None: ...


def _close_socket(sock: _Closable, role: str) -> None:
    """Close a Bluetooth socket; a link that already failed may fail to close."""
    try:
        sock.close()
    except OSError as e:
        log.warning("[RfcommServer] Closing the %s socket failed: %s", role, e)
    else:
        log.info("[RfcommServer] %s socket closed", role.capitalize())


class RfcommServer:
    """RFCOMM Bluetooth server for classic Bluetooth connections.

    Handles:
    - Server socket creation and service advertisement
    - Client connection acceptance
    - Client data reading in background thread
    - Clean shutdown of sockets and threads

    Usage:
        server = RfcommServer(
            device_name="DGT PEGASUS",
            on_connected=lambda: print("Client connected"),
            on_disconnected=lambda: print("Client disconnected"),
            on_data_received=lambda data: print(f"Received: {data}"),
        )
        server.start()
        # ... later ...
        server.stop()
    """

    def __init__(
        self,
        device_name: str,
        on_connected: Callable[[], None],
        on_disconnected: Callable[[], None],
        on_data_received: Callable[[bytes], None],
        port: int | None = None,
        rfcomm_manager=None,
        adapter_alias: str | None = None,
    ):
        """Initialize the RFCOMM server.

        Args:
            device_name: Bluetooth SDP service name advertised for the SPP
                service (what Classic apps match on by name); kept distinct from
                the adapter's friendly Alias.
            on_connected: Callback when a client connects
            on_disconnected: Callback when a client disconnects
            on_data_received: Callback for received data bytes
            port: RFCOMM port number (None = auto-assign)
            rfcomm_manager: Optional RfcommManager for pairing support
            adapter_alias: Friendly adapter Alias to set for discoverability
                (the branded name a phone shows). When None, falls back to
                ``device_name`` so behaviour is unchanged for callers that do
                not brand the alias.

        """
        self._device_name = device_name
        self._adapter_alias = adapter_alias or device_name
        self._on_connected = on_connected
        self._on_disconnected = on_disconnected
        self._on_data_received = on_data_received
        self._port = port
        self._rfcomm_manager = rfcomm_manager

        self._server_sock = None
        self._client_sock = None
        self._client_connected = False
        self._running = False
        self._accept_thread: threading.Thread | None = None
        self._reader_thread: threading.Thread | None = None

        self._uuid = "94f39d29-7d6d-437d-973b-fba39e49d4ee"

    @property
    def connected(self) -> bool:
        """Return True if a client is currently connected."""
        return self._client_connected

    @property
    def client_socket(self):
        """Return the current client socket, or None."""
        return self._client_sock

    def start(self, startup_splash=None) -> bool:
        """Start the RFCOMM server in a background thread.

        Args:
            startup_splash: Optional splash screen for status updates

        Returns:
            True if started successfully

        """
        if self._running:
            log.warning("[RfcommServer] Already running")
            return True

        self._running = True

        def accept_loop():
            self._setup_and_accept(startup_splash)

        self._accept_thread = threading.Thread(target=accept_loop, daemon=True)
        self._accept_thread.start()
        log.info("[RfcommServer] Background thread started")
        return True

    def _setup_and_accept(self, startup_splash=None):
        """Initialize RFCOMM and accept connections.

        Runs in background thread. Handles:
        - Killing existing rfcomm processes
        - Setting up RfcommManager for pairing
        - Creating and binding server socket
        - Advertising service
        - Accept loop for incoming connections
        """
        try:
            import bluetooth
        except ImportError:
            log.error("[RfcommServer] bluetooth module not available")  # noqa: TRY400 - an image without PyBluez, not a defect
            return

        try:
            import psutil
        except ImportError:
            psutil = None

        if startup_splash:
            startup_splash.set_message(t("splash.rfcomm"))
        log.info("[RfcommServer] Starting initialization...")

        # Kill any existing rfcomm process holding the channel. The legacy
        # rfcomm.service this used to stop through sudo is disabled and stopped by
        # the package postinst, so there is nothing left for a runtime stop to do
        # -- and it was never authorized anyway, so on a board without a blanket
        # passwordless rule it only ever cost a failed sudo authentication and the
        # wait that went with it. A stray process is what actually holds the
        # channel, and that is what this sweep clears.
        if psutil:
            for p in psutil.process_iter(attrs=["pid", "name"]):
                if str(p.info["name"]) == "rfcomm":
                    # The process may have exited, or belong to another user.
                    with contextlib.suppress(psutil.Error):
                        p.kill()

        time.sleep(0.3)

        # Setup pairing manager if provided
        if self._rfcomm_manager is not None:
            try:
                self._rfcomm_manager.enable_bluetooth()
                # Set the adapter Alias (friendly name), not the SDP service name:
                # the alias is the branded name a phone shows, while the SDP service
                # keeps device_name so Classic apps still match the SPP service.
                self._rfcomm_manager.set_device_name(self._adapter_alias)
            except (subprocess.SubprocessError, OSError, ValueError) as e:
                # The manager has logged the failure. A phone already paired can
                # still connect, so the socket is set up regardless.
                log.warning("[RfcommServer] Serving without preparing the adapter: %s", e)
            self._rfcomm_manager.start_pairing_thread()
            time.sleep(0.5)

        # Create server socket
        log.info("[RfcommServer] Setting up server socket...")
        try:
            self._server_sock = bluetooth.BluetoothSocket(bluetooth.RFCOMM)
            bind_port = self._port or bluetooth.PORT_ANY
            self._server_sock.bind(("", bind_port))
            self._server_sock.settimeout(0.5)
            self._server_sock.listen(1)
            actual_port = self._server_sock.getsockname()[1]
        except OSError as e:
            # BluetoothError is an OSError: no adapter, or the channel is taken.
            log.error("[RfcommServer] Failed to create server socket: %s", e)  # noqa: TRY400 - Bluetooth unavailable, not a defect
            return

        # Advertise service
        try:
            bluetooth.advertise_service(
                self._server_sock,
                self._device_name,
                service_id=self._uuid,
                service_classes=[self._uuid, bluetooth.SERIAL_PORT_CLASS],
                profiles=[bluetooth.SERIAL_PORT_PROFILE],
            )
            log.info(
                f"[RfcommServer] Service '{self._device_name}' advertised on channel {actual_port}"
            )
        except OSError as e:
            log.error("[RfcommServer] Failed to advertise service: %s", e)  # noqa: TRY400 - SDP unavailable, not a defect

        log.info("[RfcommServer] Initialization complete, accepting connections...")

        # Accept loop
        while self._running:
            try:
                sock, client_info = self._server_sock.accept()
                self._client_sock = sock
                self._client_connected = True

                log.info("=" * 60)
                log.info("RFCOMM CLIENT CONNECTED")
                log.info("=" * 60)
                log.info(f"Client address: {client_info}")

                # Notify connection
                try:
                    self._on_connected()
                except Exception:
                    # Callback boundary: the client is still served.
                    log.exception("[RfcommServer] Error in on_connected callback")

                # Start reader thread
                self._reader_thread = threading.Thread(target=self._client_reader, daemon=True)
                self._reader_thread.start()

                # Wait for disconnect before accepting new connection
                while self._client_connected and self._running:
                    time.sleep(0.5)

            except bluetooth.BluetoothError:
                # The accept timeout, or the socket closed by stop().
                time.sleep(0.1)
            except Exception:
                # Thread boundary: a defect serving one client must not stop the
                # server accepting the next.
                if self._running:
                    log.exception("[RfcommServer] Error accepting connection")
                time.sleep(0.1)

    def _client_reader(self):
        """Read data from connected client.

        Runs in background thread while client is connected.
        """
        try:
            import bluetooth
        except ImportError:
            return

        log.info("[RfcommServer] Client reader thread started")
        try:
            while self._running and self._client_connected:
                try:
                    if self._client_sock is None:
                        time.sleep(0.1)
                        continue

                    data = self._client_sock.recv(1024)
                    if len(data) == 0:
                        log.info("[RfcommServer] Client disconnected (zero-length read)")
                        self._client_connected = False
                        break

                    # Forward to callback
                    try:
                        self._on_data_received(bytes(data))
                    except Exception:
                        # Callback boundary: the client's next data is still read.
                        log.exception("[RfcommServer] Error in on_data_received callback")

                except bluetooth.BluetoothError as e:
                    # The client went out of range or dropped the link.
                    if self._running:
                        log.warning("[RfcommServer] Client link failed: %s", e)
                    break
                except Exception:
                    # Thread boundary: a defect reading ends this client's session.
                    if self._running:
                        log.exception("[RfcommServer] Error reading")
                    break
        finally:
            log.info("[RfcommServer] Client reader thread stopped")
            self._client_connected = False

            # The session is over however the loop ended. stop() ends it at
            # shutdown, when the application is tearing down on its own.
            if self._running:
                try:
                    self._on_disconnected()
                except Exception:
                    # Callback boundary: the reader thread still ends cleanly.
                    log.exception("[RfcommServer] Error in on_disconnected callback")

    def send(self, data: bytes) -> bool:
        """Send data to connected client.

        Args:
            data: Bytes to send

        Returns:
            True if sent successfully, False otherwise

        """
        # Read once: stop() drops the socket to None.
        sock = self._client_sock
        if not self._client_connected or sock is None:
            return False

        try:
            sock.send(data)
        except OSError as e:
            # BluetoothError is an OSError: the link dropped mid-send.
            log.warning("[RfcommServer] Send failed: %s", e)
            return False
        return True

    def stop(self):
        """Stop the RFCOMM server and close all sockets."""
        log.info("[RfcommServer] Stopping...")
        self._running = False
        self._client_connected = False

        if self._client_sock is not None:
            _close_socket(self._client_sock, "client")
            self._client_sock = None

        if self._server_sock is not None:
            _close_socket(self._server_sock, "server")
            self._server_sock = None

        # Stop pairing manager
        if self._rfcomm_manager is not None:
            try:
                self._rfcomm_manager.stop_pairing_thread()
                log.info("[RfcommServer] Pairing manager stopped")
            except Exception:
                # Teardown boundary: the server is stopped either way.
                log.exception("[RfcommServer] Error stopping pairing manager")

        log.info("[RfcommServer] Stopped")
